# agent_in

agent_in 是一个跑在你电脑上的命令行助手。你给它一个工作目录和一句任务，它会自己读文件、改文件、跑命令，直到把这件事做完，或停下来问你。

当前版本 **3.4**。它适合处理本机项目、表格、文档和你自己写的网页。模型通过 OpenAI 兼容接口调用，密钥只留在本机。

## 准备

- Python 3.14。仓库里的表格、文档和网页库是 Windows 上的 3.14 扩展，请用这个版本启动。
- 一个 OpenAI 兼容接口：地址、模型名、API Key。

在仓库根目录：

```text
copy agent_config.example.json agent_config.json
```

打开 `agent_config.json`，把 `YOUR_API_KEY` 换成你的密钥，`model` 换成你实际使用的模型名。`default` 这一档按 DeepSeek 准备。如果用的是 Qwen 或同类本地服务，照着 `local` 填，并保留 `"kind": "qwen"`，这样上下文预算才对。

这个文件不会进 git。

## 试用

先进入你要它干活的目录，或启动时用 `-w` 指过去。它读写的都是这个目录。

```text
python agent.py
python agent.py "列出当前目录里的文件，用三句话说明这个项目是做什么的"
python agent.py -w D:\work\demo "给 README 补一段安装说明"
python agent.py -V
```

不带任务就进入对话。直接输入要做的事，回车发送。退出用 `/quit`。

第一次可以试这几句：

1. `看看这个目录里有什么`
2. `读 README.md，告诉我还缺什么`
3. `在 temp 里写一个 hello.py 并运行它`

危险操作（删除、覆盖、写出工作目录）会先停下来等你确认。它不会自己执行 `pip install` 或 `npm install`，办公文件用的库已经在 `vendor/` 里。

## 对话里常用的命令

完整列表输入 `/help`。

| 命令 | 作用 |
|------|------|
| `/status` | 当前模型、上下文占用、安全开关 |
| `/model 名称 [low\|medium\|xhigh]` | 换模型，或只改思考强度 |
| `/provider 名称` | 换 `agent_config.json` 里的另一套接口 |
| `/new` | 新开一轮，不接着旧对话 |
| `/sessions` | 最近的会话 |
| `/resume 编号` | 接着某次会话 |
| `/continue` | 从被打断的地方往下做 |
| `/ls skills` | 列出技能 |
| `/clean list` | 看看能清掉的临时文件 |

思考强度默认是 `low`。日常任务用 `low` 或 `medium`。`xhigh` 会想得更久，也更占上下文。

启动时也可以指定：

```text
python agent.py -r "继续上次没做完的事"
python agent.py --provider local "用本地模型看一下这个目录"
python agent.py -i 截图.png "这张图里的界面有什么问题"
```

## 它能动哪些东西

文件和命令靠这些工具完成：读、写、改、搜索、列目录、执行 shell、执行 Python、看图、记待办、向你提问、后台任务，以及用系统 Edge 给网页截图。

技能是说明，不是新工具。对话里：

- `/read-skill 周报转docx` 看一份流程
- `/use read_xlsx 表.xlsx` 读表的前几行

表格、Word、PPT、PDF 和网页脚手架都走 `skills/` 里的流程，依赖放在 `vendor/`。看自己做的页面用工具 `preview_page`，它调用系统 Edge，不需要另外下载浏览器。

会话中生成的 Python 脚本留在当次任务目录里，下次还能用。`/clean now` 会连当前会话一起删。超过 7 天没再打开的临时目录，启动时会清掉。

## 许可

源码采用 [MIT](LICENSE)。`vendor/` 里的第三方包仍使用各自的上游许可证。

设计说明见 [docs/plan.md](docs/plan.md)，版本记录见 [docs/CHANGELOG.md](docs/CHANGELOG.md)。
