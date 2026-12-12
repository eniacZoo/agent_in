"""生成一份可在 WPS 中手动验收的虚构月报，不需要模型和网络。"""
import argparse
from pathlib import Path
import agent_xlsx as ax
from openpyxl.styles import Font, Alignment, Border, Side


def demo(path, recalc=False):
    wb = ax.xl.Workbook()
    wb.remove(wb.active)
    items = [
        ("滨江", 120, 105, "部分资料待补齐"), ("西湖", 95, 95, "已核对"),
        ("山南", 140, 121, "周五复核剩余项目"), ("东港", 75, 72, "待复核"),
        ("北城", 90, 90, "已核对"), ("新桥", 110, 101, "已通知负责人"),
        ("高新", 84, 80, "核对中"), ("南苑", 68, 65, "待复核"),
        ("中山", 126, 123, "资料待补齐"), ("新城", 77, 77, "已核对"),
        ("长堤", 52, 48, "周四补录"), ("临海", 99, 95, "待复核"),
    ]
    expected = {}
    for theme, color in [("报表", "233B50"), ("台账", "21554E"), ("打印", "17232C")]:
        ws = wb.create_sheet(theme)
        ws.sheet_properties.tabColor = "FF" + color
        ws.column_dimensions["A"].width = 2
        ws["B2"] = "各机构月度任务进度"
        ws["B2"].font = Font(name="微软雅黑", size=14, bold=True, color="FF" + color)
        ws.row_dimensions[2].height = 30
        for cell in ws["B2:H2"][0]:
            cell.border = Border(bottom=Side(style="thin", color="FF" + color))
        ws["B3"] = "2026 年 12 月    示例数据" + ("    浅黄色为填报区" if theme == "台账" else "")
        ws["B3"].font = Font(name="微软雅黑", size=10, color="FF516474")
        ws.row_dimensions[3].height = 20
        ws.row_dimensions[4].height = 6
        ws.append([])  # 留空第 4 行，表头从第 5 行开始。
        for addr in ("B2", "B3"):
            ws[addr].alignment = Alignment(vertical="center")
        ws.append([None, "编号", "机构", "目标（件）", "完成（件）", "剩余（件）", "完成率", "备注"])
        for r, (branch, target, done, note) in enumerate(items, 6):
            ws.append([None, f"{r-5:03}", branch, target, done,
                       f"=D{r}-E{r}", f'=IF(D{r}=0,"—",E{r}/D{r})', note])
        ws.append([None, None, "合计", "=SUM(D6:D17)", "=SUM(E6:E17)", "=D18-E18",
                   '=IF(D18=0,"—",E18/D18)'])
        for r in range(6, 19):
            for col in "DEF":
                ws[f"{col}{r}"].number_format = "#,##0"
            ws[f"G{r}"].number_format = "0.0%"
        ax.style_table(ws, "B5:H18", theme=theme, totals=[18], layout=True,
                       inputs=["D", "E"] if theme == "台账" else [])
        target = sum(row[1] for row in items)
        done = sum(row[2] for row in items)
        expected[theme] = {"D18": target, "E18": done, "F18": target - done, "G18": done / target}
    return ax.save_checked(wb, path, recalc=recalc, expected=expected if recalc else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=Path("WPS样例.xlsx"))
    parser.add_argument("--recalc", action="store_true", help="使用已安装的 LibreOffice 验算")
    args = parser.parse_args()
    print(demo(args.output, args.recalc))
