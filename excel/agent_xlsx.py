"""离线工作簿检查和受控另存。Agent 的 python 工具可直接 import agent_xlsx。"""
from __future__ import annotations

import os
import posixpath
import sys
import tempfile
from collections import Counter
from copy import copy
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

_VENDOR = Path(__file__).resolve().parents[1] / "vendor"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

# Windows 版 numpy 的可选导入会在 macOS 上先调用 os.add_dll_directory。
# 仅在加载 openpyxl 时让它走纯 Python 路径，不修改第三方包。
_skip_numpy = (os.name != "nt" and "numpy" not in sys.modules
               and (_VENDOR / "numpy.libs").is_dir())
if _skip_numpy:
    sys.modules["numpy"] = None
try:
    import openpyxl as xl
finally:
    if _skip_numpy:
        sys.modules.pop("numpy", None)

from openpyxl.worksheet.cell_range import CellRange

if __package__:
    from . import cache_values
else:
    import cache_values

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_RISKS = {
    "xl/drawings/": "绘图或图形", "xl/charts/": "图表", "xl/media/": "媒体",
    "xl/slicer": "切片器", "xl/pivot": "透视表", "xl/externalLinks/": "外部工作簿",
    "xl/activeX/": "控件", "xl/embeddings/": "嵌入对象", "xl/threadedComments/": "多人批注",
    "xl/connections.xml": "数据连接", "xl/metadata.xml": "动态数组或扩展元数据",
    "_xmlsignatures/": "数字签名", "xl/cellimages": "单元格图片",
    "xl/vbaProjectSignature": "宏签名", "customXml/": "自定义 XML",
}


def _sheets(z):
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    book = ET.fromstring(z.read("xl/workbook.xml"))
    sheets = book.find(_NS + "sheets")
    if sheets is None:
        raise ValueError("工作簿命名空间不兼容，请用 WPS 另存为普通 xlsx")
    for sheet in sheets:
        path = posixpath.normpath(posixpath.join("xl", rels[sheet.get(_REL)])).lstrip("/")
        yield sheet.get("name"), path


def inspect_book(path, limit=4):
    """只读扫描实际写入的单元格，不按声明行列数展开，不执行宏或外链。"""
    report = {"sheets": {}, "risks": [], "macros": False}
    with ZipFile(path) as z:
        risks = {label for name in z.namelist() for prefix, label in _RISKS.items()
                 if name.startswith(prefix)}
        report["macros"] = "xl/vbaProject.bin" in z.namelist()
        # 普通批注也带 VML。无控件的批注由另存后的逐格比较保护。
        for name in z.namelist():
            if name.startswith("xl/drawings/") and name.endswith(".vml"):
                if any(e.get("ObjectType") != "Note" for e in ET.fromstring(z.read(name)).iter()
                       if e.tag.endswith("}ClientData")):
                    risks.add("VML 控件")
        if any(n.startswith("xl/comments") for n in z.namelist()) and all(
                n.endswith(".vml") for n in z.namelist() if n.startswith("xl/drawings/")):
            risks.discard("绘图或图形")
        for title, part in _sheets(z):
            stats = {"formulas": 0, "unknown": 0, "errors": 0, "examples": [], "issues": []}
            report["sheets"][title] = stats
            with z.open(part) as stream:
                for _, node in ET.iterparse(stream):
                    if node.tag == _NS + "extLst":
                        risks.add("工作表扩展")
                    if node.tag == _NS + "row":
                        node.clear()
                    if node.tag != _NS + "c":
                        continue
                    addr = node.get("r", "?")
                    f = node.find(_NS + "f")
                    val = node.findtext(_NS + "v")
                    if f is not None:
                        stats["formulas"] += 1
                        if f.get("t") in ("array", "dataTable"):
                            risks.add("数组公式或模拟运算表")
                        if val in (None, ""):
                            stats["unknown"] += 1
                        if len(stats["examples"]) < limit:
                            stats["examples"].append((addr, (f.text or "共享公式")[:90],
                                                      val[:40] if val else None))
                    if node.get("t") == "e" or (f is not None and _broken_ref(f.text)):
                        stats["errors"] += 1
                        if len(stats["issues"]) < limit:
                            stats["issues"].append((addr, val if node.get("t") == "e" else "#REF!"))
                    node.clear()
        report["risks"] = sorted(risks)
    return report


def _broken_ref(formula):
    # 不把 IF(A1="#REF!",...) 中的文字当成损坏引用。
    return bool(isinstance(formula, str) and any("#REF!" in part.upper() for part in formula.split('"')[::2]))


def summary(report, recalculated=False):
    lines = []
    if report["macros"]:
        lines.append("含 VBA，保持 xlsm 和 keep_vba，不运行宏。")
    if report["risks"]:
        lines.append("复杂对象风险：" + "、".join(report["risks"]) + "。禁止直接整表重存。")
    for name, s in report["sheets"].items():
        if s["formulas"] or s["errors"]:
            lines.append(f"{name}：公式 {s['formulas']}，缓存空或未知 {s['unknown']}，"
                         f"可见错误 {s['errors']}。" +
                         ("LibreOffice 已重算，仍需业务对账。" if recalculated else "缓存可能过期，未重算。"))
            lines.extend(f"  {a} ={f}  缓存 {v if v is not None else '待核实'}"
                         for a, f, v in s["examples"])
            lines.extend(f"  {a} 错误 {v}" for a, v in s["issues"])
    return "\n".join(lines)


def open_edit(path):
    """用保留公式、富文本和 VBA 的模式加载；不执行任何宏。"""
    p = Path(path)
    wb = xl.load_workbook(p, data_only=False, rich_text=True, keep_links=True,
                          keep_vba=p.suffix.lower() == ".xlsm")
    wb._agent_source = p.resolve()
    return wb


def _ranges(spec):
    result = {}
    for sheet, refs in (spec or {}).items():
        if isinstance(refs, str):
            refs = [refs]
        result[sheet] = [CellRange(r) for r in refs]
    return result


def _allowed(spec, sheet, cell):
    return any(r.min_row <= cell.row <= r.max_row and r.min_col <= cell.column <= r.max_col
               for r in spec.get(sheet, ()))


def _notes(c):
    link, note = c.hyperlink, c.comment
    return ((note.author, note.text) if note else None,
            (link.target, link.location, link.tooltip, link.display) if link else None)


def _check_edit(before, after, values, formulas, styles):
    if before.defined_names != after.defined_names:
        raise ValueError("工作簿名称定义发生变化")
    if before.sheetnames != after.sheetnames:
        raise ValueError("原有工作表名称或顺序发生变化")
    counts = Counter()
    for old in before.worksheets:
        name = old.title
        new = after[name]
        if old.defined_names != new.defined_names:
            raise ValueError(f"{name} 的工作表名称定义发生变化")
        if (old.sheet_state != new.sheet_state or old.merged_cells != new.merged_cells
                or old.data_validations != new.data_validations or old.protection != new.protection):
            raise ValueError(f"{name} 的可见性、合并区域、数据验证或保护发生变化")
        # 稀疏遍历，避免一行套过格式就展开到 XFD。
        for key in old._cells.keys() | new._cells.keys():
            a, b = old.cell(*key), new.cell(*key)
            where = f"{name}!{a.coordinate}"
            if _notes(a) != _notes(b) or (a.protection.locked, a.protection.hidden) != (
                    b.protection.locked, b.protection.hidden):
                raise ValueError(f"{where} 批注、链接或保护发生变化")
            if a.number_format != b.number_format and a.value is not None:
                raise ValueError(f"{where} 已有数字格式变化，请保留原格式")
            if (a._style or ()) != (b._style or ()) and any(
                    getattr(a, attr) != copy(getattr(b, attr))
                    for attr in ("font", "fill", "border", "alignment", "number_format", "quotePrefix")):
                if not _allowed(styles, name, a):
                    raise ValueError(f"{where} 样式变化超出授权区域")
                counts["styles"] += 1
            if (a.data_type, a.value) == (b.data_type, b.value):
                continue
            if a.value is None and b.value is None:
                continue
            if old.protection.sheet and a.protection.locked:
                raise ValueError(f"{where} 是受保护工作表中的锁定格")
            if a.data_type == "f" or b.data_type == "f":
                if not _allowed(formulas, name, a) or b.data_type != "f":
                    raise ValueError(f"{where} 公式被改写、删除或固化")
                counts["formulas"] += 1
            elif not _allowed(values, name, a):
                raise ValueError(f"{where} 数据变化超出授权区域")
            else:
                counts["values"] += 1
    return dict(counts)


def check_results(path, expected):
    """核对重算后保存的关键公式及其缓存。expected 来自独立计算的业务结果。"""
    import math
    formulas = xl.load_workbook(path, read_only=True, data_only=False)
    cached = xl.load_workbook(path, read_only=True, data_only=True)
    checked = 0
    try:
        for name, cells in expected.items():
            for addr, want in cells.items():
                actual = cached[name][addr]
                value = actual.value
                if formulas[name][addr].data_type != "f" or actual.data_type == "e" or value is None:
                    raise ValueError(f"{name}!{addr} 缺少有效公式或缓存")
                if type(value) in (int, float) and type(want) in (int, float):
                    match = math.isclose(value, want, rel_tol=0, abs_tol=1e-8)
                else:
                    match = type(value) is type(want) and value == want
                if not match:
                    raise ValueError(f"{name}!{addr} 对账不符，预期 {want!r}，读到 {value!r}")
                checked += 1
    finally:
        formulas.close()
        cached.close()
    return checked


def save_checked(wb, output, *, source=None, values=None, formulas=None, styles=None,
                 recalc=False, expected=None):
    """回读校验，再发布新文件。open_edit 自动关联原件，按类指定可变区域。"""
    dest = Path(output)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"请改用未占用的输出文件名：{dest}")
    if wb.data_only or wb.read_only:
        raise ValueError("不可保存缓存视图，请用 open_edit 加载原件")
    if dest.suffix.lower() not in (".xlsx", ".xlsm"):
        raise ValueError("仅支持 .xlsx / .xlsm")
    origin = getattr(wb, "_agent_source", None)
    if origin is not None:
        if source is not None and Path(source).resolve() != origin:
            raise ValueError("原表与加载路径不一致")
        source = origin
    base = None
    if source is not None:
        if Path(source).suffix.lower() != dest.suffix.lower():
            raise ValueError("请保持原文件扩展名")
        base = inspect_book(source)
        if base["risks"]:
            raise ValueError("复杂模板请用 WPS 原生编辑，或独立生成结果表：" + "、".join(base["risks"]))
    if wb.calculation is None:
        wb.calculation = xl.workbook.properties.CalcProperties()
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    with tempfile.TemporaryDirectory(dir=dest.parent) as d:
        tmp = Path(d) / dest.name
        wb.save(tmp)
        report = inspect_book(tmp)
        # 校验视图不再保存，VBA 按原始字节单独比较，无需复制到内存。
        after = xl.load_workbook(tmp, rich_text=True)
        before = None
        try:
            if base:
                if base["macros"]:
                    with ZipFile(source) as x, ZipFile(tmp) as y:
                        if not report["macros"] or x.read("xl/vbaProject.bin") != y.read("xl/vbaProject.bin"):
                            raise ValueError("VBA 工程丢失或改变")
                before = xl.load_workbook(source, rich_text=True)
                report["changes"] = _check_edit(before, after, _ranges(values),
                                                _ranges(formulas), _ranges(styles))
            for sheet in after.worksheets:
                for cell in sheet._cells.values():
                    if cell.data_type == "e" or (cell.data_type == "f" and _broken_ref(cell.value)):
                        if base and before[sheet.title][cell.coordinate].value == cell.value:
                            continue
                        raise ValueError(f"{sheet.title}!{cell.coordinate} 有新增错误或断裂引用")
        finally:
            after.close()
            if before is not None:
                before.close()
        changes = report.get("changes")
        if recalc:
            cache_values.fill(tmp, report, _sheets)
            report = inspect_book(tmp)
        elif (base and styles and not values and not formulas
              and any(s["formulas"] for s in report["sheets"].values())):
            cache_values.transfer(tmp, source, report, _sheets, retain=True)
            report = inspect_book(tmp)
        checked = check_results(tmp, expected) if expected else 0
        # 同卷硬链接提供不覆盖的原子发布。Windows 的 rename 本身拒绝覆盖。
        if os.name == "nt":
            os.rename(tmp, dest)
        else:
            os.link(tmp, dest)
    return {"output": str(dest), "changes": changes,
            "checked": checked, "check": summary(report, recalc) or "无公式或显式错误",
            "original": summary(base) if base else None}


def style_table(ws, area, *, theme="报表", totals=(), inputs=(), layout=False):
    """表头为区域首行。默认不动工作表布局、数字格式和正文已有的业务标色。"""
    from math import ceil
    from unicodedata import east_asian_width
    from openpyxl.styles import Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.properties import PageSetupProperties

    # 表头、表头文字、合计底色、隔行底色、分隔线。
    palettes = {
        "报表": ("233B50", "FFFFFF", "DCEAF1", "F3F7FA", "336B87"),
        "台账": ("21554E", "FFFFFF", "D7ECE6", "F1F8F5", "377D70"),
        "打印": ("E4E7EB", "17232C", "F0F1F2", "FFFFFF", "354453"),
    }
    head, ink, subtotal, stripe, rule = palettes[theme]
    region = CellRange(area)
    left, top, right, bottom = region.bounds
    total_rows = set(totals)
    input_cols = set(inputs)
    if not all(top < r <= bottom for r in total_rows):
        raise ValueError("合计行必须在表头下方、表格范围内")
    if any(not region.isdisjoint(m) for m in ws.merged_cells.ranges):
        raise ValueError("请把合并标题排除在矩形明细区之外")
    if ws.protection.sheet:
        raise ValueError("请保留受保护的工作表")
    widths = {}
    for col in range(left, right + 1):
        key = get_column_letter(col)
        widths[key] = 10
    if input_cols - widths.keys():
        raise ValueError("输入列必须是区域内的列字母")

    def measure(text):
        return sum(2 if east_asian_width(ch) in "FW" else 1 for ch in text)

    def display(c):
        if c.data_type == "f":
            return "0" * 15
        if c.is_date:
            return str(c.value)[:19]
        if isinstance(c.value, (float, int)):
            return f"{c.value:,.2f}"
        return "" if c.value is None else str(c.value)

    if layout:
        for row in ws.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right):
            for c in row:
                w = max(map(measure, display(c).split("\n")))
                padding = 7 if c.row == top else 5
                widths[c.column_letter] = max(widths[c.column_letter], min(42, w + padding))
        for key, width in widths.items():
            ws.column_dimensions[key].width = width
        ws.sheet_view.showGridLines = False
        if not ws.freeze_panes and bottom - top >= 12:
            ws.freeze_panes = ws.cell(top + 1, left + (right - left >= 5)).coordinate
        last = min(total_rows, default=bottom + 1) - 1
        if theme == "台账" and last > top and not ws.auto_filter.ref and not ws.tables:
            ws.auto_filter.ref = f"{get_column_letter(left)}{top}:{get_column_letter(right)}{last}"
        ws.print_title_rows = f"{top}:{top}"
        ws.print_options.horizontalCentered = True
        if ws.sheet_properties.pageSetUpPr is None:
            ws.sheet_properties.pageSetUpPr = PageSetupProperties()
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.orientation = "landscape" if sum(widths.values()) > 95 else "portrait"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0

    fills = {rgb: PatternFill("solid", fgColor="FF" + rgb)
             for rgb in (head, subtotal, stripe, "FFF1CD")}
    for row in ws.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right):
        n = row[0].row
        header, total = n == top, n in total_rows
        lines = 1
        for c in row:
            key = c.column_letter
            numeric = c.data_type == "f" or isinstance(c.value, (int, float))
            if header:
                c.font = Font(name="微软雅黑", size=10, bold=True, color="FF" + ink)
                c.fill = fills[head]
            else:
                f = copy(c.font)
                if c._style is None or not c._style.fontId:
                    f.name, f.sz, f.color, f.scheme = "微软雅黑", 10, "FF203342", None
                if total:
                    f.bold = True
                c.font = f
                if not c.fill.patternType:
                    if total:
                        c.fill = fills[subtotal]
                    elif key in input_cols and c.data_type != "f":
                        c.fill = fills["FFF1CD"]
                    elif (n - top) % 2 == 0 and theme != "打印":
                        c.fill = fills[stripe]
            if header or total or theme == "打印":
                border = copy(c.border)
                if total:
                    border.top = Side(style="thin", color="FF" + rule)
                else:
                    border.bottom = Side(style="thin", color="FF" + (rule if header else "CDD2D7"))
                c.border = border
            align = copy(c.alignment)
            align.vertical = "center"
            align.horizontal = "center" if header or c.is_date else ("right" if numeric else "left")
            align.indent = 0 if align.horizontal == "center" else 1
            if header or (not numeric and not c.is_date):
                align.wrap_text = True
                lines = max(lines, sum(max(1, ceil(measure(x) / (widths[key] - 4)))
                                       for x in display(c).split("\n")))
            c.alignment = align
        if layout:
            ws.row_dimensions[n].height = min(409, max(23 if header else 19, lines * 16 + 4))
