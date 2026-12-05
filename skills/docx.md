# Word（.docx）

人读、人改。模型用 `read_file` 打开本文件，再用现有工具做完。不要调用不存在的 skill 工具。

## 何时加载

`.docx` 读取、改段落/表格、生成 Word。周报任务先读本文件，再读 `skills/周报转docx.md`。

## 读

1. 先 `read_file` 这个文档：会返回段落数和前 40 段文字（不含表格）。
2. 需要细节时用 `python` 工具，vendor 的 python-docx 抽段落和表格，结论写进任务临时目录的 `task_notes.md`（标题层级、段数、表数）。不要把全文打进对话。
3. `.doc` 老格式打不开：请用户另存为 `.docx`。

## 改

用 `python` 工具写一份脚本改指定段落或生成文档；报错就 `edit_file` 改脚本，再 `script=` 重跑。产物写到用户指定路径，不要覆盖原文件。禁止 pip，不要解 XML。

- 中文字体必须同时设东亚字体，否则显示成方框：
  ```python
  from docx.oxml.ns import qn
  st = doc.styles["Normal"]; st.font.name = "微软雅黑"
  st.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
  ```
- 标题用内置样式（`Heading 1`、`Heading 2`），目录和导航窗格才认得。

## 要 PDF

本机装了 Word 时，用 `shell` 调 PowerShell 的 COM 另存（vendor 里没有 pywin32，不要 `import win32com`）：

```powershell
$w = New-Object -ComObject Word.Application; $w.Visible = $false
try { $d = $w.Documents.Open("D:\绝对路径\输入.docx"); $d.SaveAs([ref]"D:\绝对路径\输出.pdf", [ref]17); $d.Close() } finally { $w.Quit() }
```

没有 Word 就如实说明，只交付 `.docx`。

## 校验

读回产物：标题层级在、用户要的段落在、没有空白套话。原始文件未删、未改。

## 坑

Windows 控制台可能是 GBK：读盘已按 utf-8 → gb18030 兜底，不要再手动转码。
