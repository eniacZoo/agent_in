"""在独立 LibreOffice 配置中计算副本，仅向 openpyxl 新生成的工作表写回结果。"""
import os
import re
import shutil
import subprocess
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
# 只处理 openpyxl 3.1 的普通公式序列。其它写法一律不猜测。
_SLOT = re.compile(rb'(<c r="([A-Z]+[0-9]+)"[^>]*)(><f>[^<]*</f>)<v(?:\s*/>|></v>)</c>')


def _computed(z, part, name, retain):
    values = {}
    with z.open(part) as stream:
        for _, cell in ET.iterparse(stream):
            if cell.tag == _NS + "row":
                cell.clear()
            if cell.tag != _NS + "c":
                continue
            if cell.find(_NS + "f") is not None:
                addr, kind = cell.get("r"), cell.get("t", "n")
                val = cell.findtext(_NS + "v")
                if retain:
                    if kind in ("n", "b", "str", "e") and val is not None and (val or kind == "str"):
                        values[addr] = (kind, val)
                    cell.clear()
                    continue
                if kind == "e":
                    raise ValueError(f"{name}!{addr} 重算出错 {val}")
                if kind not in ("n", "b", "str") or val is None or (not val and kind != "str"):
                    raise ValueError(f"{name}!{addr} 无法确认结果，请改用 WPS 复核")
                values[addr] = (kind, val)
            cell.clear()
    return values


def fill(path, report, sheets, timeout=90):
    if path.suffix.lower() != ".xlsx" or report["risks"] or report["macros"]:
        raise ValueError("仅可对可信、无复杂对象和外链的普通 xlsx 启用离线重算")
    exe = shutil.which("soffice.com") or shutil.which("soffice")
    if not exe:
        raise FileNotFoundError("未找到 soffice。可不启用 recalc，改用 WPS 重算后另存。")
    root = path.parent.resolve()
    out = root / "computed"
    out.mkdir()
    subprocess.run([exe, "-env:UserInstallation=" + (root / "profile").as_uri(),
                    "--headless", "--norestore", "--convert-to", "xlsx", "--outdir",
                    str(out), str(path.resolve())], check=True, capture_output=True, timeout=timeout)
    result = out / (path.stem + ".xlsx")
    if not result.is_file():
        raise ValueError("重算引擎没有生成副本")
    transfer(path, result, report, sheets)


def transfer(path, result, report, sheets, retain=False):
    """retain 仅限纯样式更改，复制来源中已有的缓存，不将其当成新计算结果。"""
    patched = path.with_suffix(".tmp")
    with ZipFile(path) as original, ZipFile(result) as calc, ZipFile(patched, "w") as target:
        names = {part: name for name, part in sheets(original)}
        calculated = dict(sheets(calc))
        if set(names.values()) != set(calculated):
            raise ValueError("重算后工作表名称不一致")
        for info in original.infolist():
            data = original.read(info)
            if info.filename in names:
                name = names[info.filename]
                values = _computed(calc, calculated[name], name, retain)

                def insert(m):
                    addr = m[2].decode("ascii")
                    if retain and addr not in values:
                        return m[0]
                    if addr not in values or b' t="' in m[1]:
                        raise ValueError(f"{name}!{addr} 重算结果与原公式不匹配")
                    kind, value = values.pop(addr)
                    return (m[1] + f' t="{kind}"'.encode() + m[3] +
                            b"<v>" + escape(value).encode("utf-8") + b"</v></c>")

                data, count = _SLOT.subn(insert, data)
                if values or count != report["sheets"][name]["formulas"]:
                    raise ValueError(f"{name} 公式地址或数量不符，未回填")
            target.writestr(info, data)
    os.replace(patched, path)
