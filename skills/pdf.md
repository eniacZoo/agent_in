# PDF（.pdf）

人读、人改。模型用 `read_file` 打开本文件，再用现有工具做完。不要调用不存在的 skill 工具。

## 何时加载

`.pdf` 抽文本、看扫描件、合并 / 拆页 / 旋转（以 vendor 的 pypdf 能力为限）。

## 读

1. 先 `read_file` 这个 PDF：会返回页数和前几页的文字摘要。
2. 要逐页处理时用 `python` 工具，pypdf 抽文字存进任务临时目录（如 `pages.json`），控制台只打印页数和每页字数。大文件先抽前几页确认结构。结论写进 `task_notes.md`。
3. **扫描件 / 没有文字的页**：pypdf 不能把页面渲染成图，但扫描件的每页通常就是一张嵌入图片，可以导出后 `view_image`：
   ```python
   import os
   from pypdf import PdfReader
   out = os.environ["TASK_TEMP"]            # 任务临时目录，python 工具里自带
   r = PdfReader("扫描件.pdf")
   for i in (0, 1):                          # 只导关键页
       for k, img in enumerate(r.pages[i].images):
           with open(os.path.join(out, f"p{i + 1}_{k}{os.path.splitext(img.name)[1] or '.png'}"), "wb") as f:
               f.write(img.data)
   ```
   不要假装抽到了字。

## 改

pypdf 能做的合并、拆页、旋转、加密解密：用 `python` 工具写一份脚本；报错就 `edit_file` 改脚本，再 `script=` 重跑。做不到（如编辑页面里的文字）就如实说明，不要装 pdfplumber / poppler。禁止 pip。

## 校验

读回产物：页数和可见文字能对上。收据 / 合同列出编号、日期、金额；缺的写「PDF 里没有」。

## 坑

- pypdf 抽出的文字常常一个词一行（`"AI\n \nRed"`）：先合并空白再判断结构，别当成排版换行。
- 不要一次把整本 PDF 的文字打进对话。
