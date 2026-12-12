# Excel 公式与校验

## 查值和写公式用两个视图

```python
import agent_xlsx as ax
wb = ax.open_edit("月报.xlsx")
cache = ax.xl.load_workbook("月报.xlsx", read_only=True, data_only=True)
print(wb["明细"]["F6"].value, cache["明细"]["F6"].value)
cache.close()
```

缓存是上次保存的结果，可能过期。空缓存也可能是公式返回空串。不得当成 0 或源数据缺失。已有排名优先核对原列。原件中的错误位置要先记录。可用 `ax.inspect_book(path, limit=6)` 看每页统计和有限样例。

## 正确引用

- 从用户指定的口径和原有公式出发，先写两三格。横向、纵向检查相对、混合和绝对引用。跨表名用单引号包裹，表名中的单引号写两次。
- 按相对位置复制普通公式，用 `from openpyxl.formula.translate import Translator` 和 `Translator(ws["F6"].value, origin="F6").translate_formula("F7")`。不要用字符串替换行号。扩表后的 SUM 终点、跨表引用和命名区域要单独复核，移动行列不会自动修复所有依赖。
- 先确认是否应计隐藏行、筛选行、小计、撤销记录和缺失项。合计不包含自身、不重复小计。比例用总分子除以总分母。分母为零按业务含义留空或标明原因，不能用 IFERROR 一律归零。
- WPS 版本不明时，新公式优先 SUMIFS、COUNTIFS、INDEX 和 MATCH 等常用函数。保留已有合法公式。新公式显式设显示格式，百分之十五存 0.15。可调整的比例放在单独的参数格并固定引用。

## 重算和对账

先用原始明细独立计算预期结果，不能从待验公式的输出反推。核对首、中、末、合计，以及零值和边界。修复前后分别记录出错坐标。公式没报错也要核对范围。

- 默认离线方式下，`save_checked` 请求打开时重算。改过数据后不复制旧缓存。只传 styles 的纯美化可沿用原缓存，仍需注明未重算。无引擎时如实说明需要在 WPS 中执行公式重算并保存，不能宣称数值已验证。
- 仅在已装 LibreOffice 且确认文件来源可信、没有外部数据调用时，普通 xlsx 可用下面的可选方式。宏、外部引用、特殊模板及 WPS 专用函数不要交给外部引擎。失败时修复公式或报告兼容性问题，不能抹去公式或错误。
- `expected` 按工作表名及单元格给少量关键预期值。缓存缺失、结果出错或不符时不会发布该文件。重算过的文件不再用 openpyxl 保存。

```python
# 例：原表 B2 与 C2 是明细，D2 为合计。15 和 20 来自已经核实的原始记录。
ws = wb["明细"]
ws["B2"] = 15
ws["D2"] = "=SUM(B2:C2)"
print(ax.save_checked(wb, "月报_复核.xlsx", values={"明细":"B2"},
                      formulas={"明细":"D2"}, recalc=True, expected={"明细":{"D2":35}}))
```

用户已在 WPS 重算并保存的文件可以直接用 `ax.check_results("月报_复核.xlsx", {"明细":{"D2":35}})` 验证，返回匹配数。仅验证指定位置的公式和保存值。
