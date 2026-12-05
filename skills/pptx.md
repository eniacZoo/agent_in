# PowerPoint（.pptx）

人读、人改。模型用 `read_file` 打开本文件，再用现有工具做完。不要调用不存在的 skill 工具。

## 何时加载

`.pptx` 读幻灯片、改要点、生成演示文稿。

## 读

1. 先 `read_file` 这个文件：会返回页数和每页的第一段文字（前 15 页）。
2. 需要细节时用 `python` 工具，vendor 的 python-pptx 抽每页标题、正文、备注，结论写进任务临时目录的 `task_notes.md`（页数、标题列表）。不要把每页全文打进对话。
3. 要看图：先用脚本把图片导出到任务临时目录，再 `view_image`。

## 改

用 `python` 工具写一份脚本改或生成；报错就 `edit_file` 改脚本，再 `script=` 重跑。不要把 pptx 当 zip 解 XML。产物到用户指定路径；过程文件放任务临时目录。禁止 pip。

- 生成新稿时优先套用户给的模板（`Presentation("模板.pptx")`），沿用版式，不要在空白页上手摆文本框。
- 中文字体同样要显式设置，否则可能显示成方框。

## 要 PDF 或预览图

本机装了 PowerPoint 时，用 `shell` 调 PowerShell 的 COM：

```powershell
$p = New-Object -ComObject PowerPoint.Application
try { $d = $p.Presentations.Open("D:\绝对路径\输入.pptx", $true, $false, $false)
      $d.SaveAs("D:\绝对路径\输出.pdf", 32)              # 32 = PDF
      $d.Export("D:\绝对路径\预览", "PNG"); $d.Close() } finally { $p.Quit() }
```

导出的 PNG 可以 `view_image` 自查版面。没有 PowerPoint 就如实说明。

## 校验

读回产物：页数、每页标题与要点能对上要求。原文件未改。

## 坑

桌面路径展开 `%USERPROFILE%\Desktop`。不要把中文逗号当成文件名的一部分。
