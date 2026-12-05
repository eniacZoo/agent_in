# agent_in

我把要改的目录丢给终端里的这个助手。它自己去读文件、改文件、跑命令。版本 3.4。模型不挑，只要是 OpenAI 那套接口。

## 跑起来

Windows 上用 Python 3.14。Excel、Word 那些库是按这个版本塞进 `vendor/` 的，版本不对，聊两句还行，一读表就报错。

```text
copy agent_config.example.json agent_config.json
```

打开它，填上地址、模型名和 Key。`default` 按 DeepSeek 写的。本地 Qwen 照着里面的 `local` 填，`"kind": "qwen"` 留着，不然上下文预算会算错。这个文件留在你自己电脑上。

进到要干活的目录：

```text
python agent.py
```

出来就可以说话。我习惯第一句先按住它：「这个目录是干什么的，先别改文件。」它说得对，再让它动手。

一句话做完就走也行：

```text
python agent.py "把 notes 里没写完的条目列出来"
python agent.py -w D:\work\demo "看一下 README，缺什么补什么"
```

`/quit` 退出。昨天没说完，`python agent.py -r` 接着上次。

## 用两次就碰到的事

它只动你启动时所在的目录。要换地方，加上 `-w`。

删文件、覆盖、往这个目录外面写，它会停下来等你确认。看清楚再回，别手滑。

别让它装包。库已经在 `vendor/` 里，`pip` 和 `npm` 会被拦住。

觉得它想太久，对话里打 `/model 你的模型 low`。默认就是 low。`xhigh` 会把思考拉得很长，改个文档用不上。

表格、周报、网页不是另开的菜单，步骤写在 `skills/` 里。`/ls skills` 能看见。`/read-skill 周报转docx` 把流程调出来。读一张表可以用 `/use read_xlsx 表.xlsx`。自己做的页面让它走 `preview_page`，截图用的是系统里的 Edge。

它这次写的 Python 脚本会留着，下次还能接着改。不想留了就 `/clean now`。一周没再打开的临时目录，下次启动时清掉。

别的命令 `/help`。想看现在用的哪个模型、上下文还剩多少，`/status`。

源码是 [MIT](LICENSE)。`vendor/` 里的包仍用它们原来的许可证。取舍写在 [docs/plan.md](docs/plan.md)。
