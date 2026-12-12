"""纯离线回归。可选的 LibreOffice 用例仅处理本测试生成的文件。"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch

import tools
from excel import agent_xlsx as ax
from skills.read_xlsx.main import read_xlsx
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation


class ExcelTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "十二月 进度.xlsx"
        self.out = self.root / "交付.xlsx"
        w = ax.xl.Workbook()
        s = w.active
        s.title = "台账"
        s.append(["机构", "目标", "完成", "进度"])
        s.append(["001", 20, 10, '=IF(B2=0,"未设置",C2/B2)'])
        s["D2"].number_format = "0.0%"
        s["A2"].comment = Comment("保留编号", "同事")
        s["A2"].hyperlink = "#台账!B2"
        s["C2"].font = ax.xl.styles.Font(color="FFFF0000")
        s["C2"].fill = ax.xl.styles.PatternFill("solid", fgColor="FFFFDDDD")
        dv = DataValidation(type="whole", operator="greaterThanOrEqual", formula1=0)
        s.add_data_validation(dv)
        dv.add("B2")
        s.merge_cells("A5:D5")
        w.create_sheet("底稿").sheet_state = "hidden"
        w.save(self.src)
        self.w = ax.open_edit(self.src)
        self.s = self.w.active

    def test_edit(self):
        original = self.src.read_bytes()
        self.s["C2"] = 15
        result = ax.save_checked(self.w, self.out, values={"台账": "C2"})
        self.assertEqual(result["changes"], {"values": 1})
        self.assertEqual(original, self.src.read_bytes())
        self.assertIn("未重算", result["check"])
        saved = ax.open_edit(self.out).active
        self.assertEqual(saved["D2"].value, self.s["D2"].value)
        self.assertEqual(saved["A2"].comment.text, "保留编号")
        self.assertEqual(saved["A2"].hyperlink.target, "#台账!B2")
        self.assertTrue(saved.parent.calculation.fullCalcOnLoad)

    def test_scope(self):
        for addr, new, msg in [("B2", 0, "数据变化"), ("D2", 0.5, "公式"),
                               ("D2", "=C2/B2", "公式"), ("D2", None, "公式")]:
            with self.subTest(addr=addr, value=new), self.assertRaisesRegex(ValueError, msg):
                w = ax.open_edit(self.src)
                w.active[addr] = new
                ax.save_checked(w, self.out, values={"台账": "C2:D2"})
            self.assertFalse(self.out.exists())

    def test_formula_edit(self):
        self.s["D2"] = "=C2/$B$2"
        ax.save_checked(self.w, self.out, formulas={"台账": ["D2"]})
        self.assertEqual(ax.open_edit(self.out).active["D2"].value, "=C2/$B$2")

    def test_broken_reference(self):
        self.s["D2"] = "=SUM(#REF!)"
        with self.assertRaisesRegex(ValueError, "断裂引用"):
            ax.save_checked(self.w, self.out, formulas={"台账": "D2"})
        self.assertFalse(self.out.exists())

    def test_comment(self):
        self.s["A2"].comment = None
        with self.assertRaisesRegex(ValueError, "批注"):
            ax.save_checked(self.w, self.out, styles={"台账": "A1:D2"})

    def test_protect_source(self):
        with self.assertRaises(FileExistsError):
            ax.save_checked(self.w, self.src)
        with self.assertRaisesRegex(ValueError, "缓存视图"):
            ax.save_checked(ax.xl.load_workbook(self.src, data_only=True), self.out)

    def test_summary(self):
        self.assertIn("缓存空或未知 1", tools._summarize_xlsx(self.src))
        self.assertIn("缓存:空或未知", read_xlsx(self.src))
        with self.assertRaisesRegex(ValueError, "缓存"):
            ax.check_results(self.src, {"台账": {"D2": 0.5}})

    def test_styles(self):
        for theme in ("打印", "台账", "报表"):
            w = ax.open_edit(self.src)
            s = w.active
            ax.style_table(s, "A1:D2", inputs=["B"], layout=True, theme=theme)
            target = self.root / (theme + ".xlsx")
            ax.save_checked(w, target, styles={"台账": "A1:D2"})
            ws = ax.open_edit(target).active
            self.assertEqual(ws["A2"].value, "001")
            self.assertEqual(ws["C2"].font.color.rgb, "FFFF0000")
            self.assertEqual(ws["C2"].fill.fgColor.rgb, "FFFFDDDD")
            self.assertEqual(ws["D2"].number_format, "0.0%")
            self.assertEqual(ws["B2"].fill.fgColor.rgb, "FFFFF1CD")
            self.assertEqual(ws.print_title_rows, "$1:$1")
            self.assertFalse(ws.sheet_view.showGridLines)
            self.assertEqual(ws.auto_filter.ref, "A1:D2" if theme == "台账" else None)

    def test_merged_and_hidden(self):
        with self.assertRaisesRegex(ValueError, "合并"):
            ax.style_table(self.s, "A1:D5")
        self.w["底稿"].sheet_state = "visible"
        with self.assertRaisesRegex(ValueError, "可见性"):
            ax.save_checked(self.w, self.out)

    def test_complex(self):
        with ZipFile(self.src, "a") as z:
            z.writestr("xl/slicers/slicer1.xml", "<slicer/>")
        with self.assertRaisesRegex(ValueError, "切片器"):
            ax.save_checked(self.w, self.out)

    def test_script_guard(self):
        code = "wb = xl.load_workbook('t.xlsx', data_only=True)\n"
        self.assertIn("丢公式", tools._xlsx_script_error(code + "wb.save('a.xlsx')"))
        self.assertIsNone(tools._xlsx_script_error(code + "wb2 = xl.load_workbook('t.xlsx')\nwb2.save('a.xlsx')"))
        self.assertIsNone(tools._xlsx_script_error(code + "wb.close()"))

    def test_agent_import(self):
        with patch.object(tools, "task_temp", return_value=str(self.root)):
            subprocess.run([sys.executable, "-B", "-c", "import agent_xlsx as ax; ax.open_edit('十二月 进度.xlsx')"],
                           env=tools._shell_env(), cwd=self.root, check=True)

    def test_keep_cache_only_for_style(self):
        import xlsxwriter
        src = self.root / "缓存.xlsx"
        with xlsxwriter.Workbook(str(src)) as book:
            sheet = book.add_worksheet("目标")
            sheet.write_row("A1", ["数量", "单价", "金额"])
            sheet.write_row("A2", [3, 4])
            sheet.write_formula("C2", "=A2*B2", None, 12)
        w = ax.open_edit(src)
        ax.style_table(w.active, "A1:C2")
        result = ax.save_checked(w, self.out, styles={"目标": "A1:C2"})
        self.assertIn("未重算", result["check"])
        self.assertEqual(ax.check_results(self.out, {"目标": {"C2": 12}}), 1)
        w = ax.open_edit(self.out)
        w.active["A2"] = 5
        out = self.root / "已改数.xlsx"
        ax.save_checked(w, out, values={"目标": "A2"})
        self.assertIn("缓存:空或未知", read_xlsx(out))

    def test_input_cannot_replace_formula_or_number_format(self):
        self.s["D2"].number_format = "0"
        with self.assertRaisesRegex(ValueError, "数字格式"):
            ax.save_checked(self.w, self.out, styles={"台账":"A1:D2"})

    def test_preserve_macro_part(self):
        import xlsxwriter
        src = self.root / "宏.xlsm"
        out = self.root / "宏_调整.xlsm"
        # 测试包内 VBA 部件的字节保留，不包含可执行代码。
        stub = self.root / "vbaProject.bin"
        stub.write_bytes(b"Non-executable fixture")
        with xlsxwriter.Workbook(str(src)) as book:
            book.add_vba_project(str(stub))
            book.add_worksheet("明细").write("A1", 1)
        wb = ax.open_edit(src)
        self.addCleanup(wb.vba_archive.close)
        wb.active["A1"] = 2
        ax.save_checked(wb, out, values={"明细": "A1"})
        with ZipFile(out) as z:
            self.assertEqual(z.read("xl/vbaProject.bin"), stub.read_bytes())

    def test_demo(self):
        out = self.root / "WPS 样例.xlsx"
        subprocess.run([sys.executable, "-B", "excel/demo.py", str(out)], capture_output=True, check=True)
        w = ax.open_edit(out)
        self.assertEqual(w.sheetnames, ["报表", "台账", "打印"])
        for sheet in w:
            self.assertEqual(sheet["B5"].value, "编号")
            self.assertEqual(sheet["D18"].value, "=SUM(D6:D17)")
            self.assertEqual(sum(sheet[f"D{n}"].value for n in range(6,18)), 1136)
            self.assertEqual(sum(sheet[f"E{n}"].value for n in range(6,18)), 1072)
            self.assertEqual(sheet.freeze_panes, "C6")
            self.assertEqual(sheet.print_title_rows, "$5:$5")

    def test_engine_unavailable(self):
        with patch("shutil.which", return_value=None), self.assertRaises(FileNotFoundError):
            ax.save_checked(ax.xl.Workbook(), self.out, recalc=True)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(shutil.which("soffice") or shutil.which("soffice.com"), "可选 LibreOffice 未安装")
    def test_recalculate(self):
        w = ax.xl.Workbook()
        w.active.title = "进度"
        w.active.append([15, 20, "=SUM(A1:B1)", '=IF(A1>0,"甲&乙","")', "=A1/B1"])
        w.active["E1"].number_format = "0.0%"
        expected = {"进度": {"C1": 35, "D1": "甲&乙", "E1": 0.75}}
        result = ax.save_checked(w, self.out, recalc=True, expected=expected)
        self.assertEqual(result["checked"], 3)
        self.assertEqual(ax.open_edit(self.out).active["C1"].value, "=SUM(A1:B1)")
        self.assertIn("缓存:35", read_xlsx(self.out))
        with self.assertRaisesRegex(ValueError, "对账不符"):
            ax.check_results(self.out, {"进度": {"C1": 30}})
        w.active["B1"] = 0
        failed = self.root / "分母为零.xlsx"
        with self.assertRaisesRegex(ValueError, "重算出错"):
            ax.save_checked(w, failed, recalc=True)
        self.assertFalse(failed.exists())
