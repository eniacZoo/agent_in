# agent_in

agent_in 是一个命令行 Agent，版本 3.4。在指定工作目录中接收任务，通过 OpenAI 兼容接口调用模型，并由模型自行读取文件、修改文件和执行命令，直至任务完成或需要用户确认。

## 功能

内置 12 个工具：

`read_file`、`write_file`、`edit_file`、`shell`、`python`、`preview_page`、`job`、`todo_write`、`ask_user`、`view_image`、`glob`、`grep`。

- 交互对话，或用一条命令执行单次任务
- 危险操作在执行前请求确认，包括删除、覆盖写入，以及写出工作目录
- 会话可保存并恢复
- 支持表格、Word、演示文稿、PDF 和本地网页相关任务
- 技能以文件形式提供，不额外注册工具

## 环境

- Python 3.14
- 一个 OpenAI 兼容接口（地址、模型名、API Key）

`vendor/` 中的原生扩展为 Windows 上的 CPython 3.14。使用其他版本时，基础对话可以运行，读取或生成办公文档时会导入失败。

## 配置

在仓库根目录复制示例配置：

```text
copy agent_config.example.json agent_config.json
```

编辑 `agent_config.json`：

- 将 `YOUR_API_KEY` 替换为实际密钥
- 将 `model` 替换为实际模型名
- `default` 按 DeepSeek 填写
- 使用 Qwen 或同类本地服务时，按示例中的 `local` 填写，并保留 `"kind": "qwen"`，以便使用对应的上下文预算

`agent_config.json` 仅保存在本机，不会进入版本库。

## 使用

在目标目录中启动。未指定目录时，工作目录为当前目录。

```text
python agent.py
python agent.py "列出当前目录中的文件，并说明项目用途"
python agent.py -w D:\work\demo "根据代码为 README 补充安装说明"
python agent.py -V
```

不提供任务文本时进入交互模式。输入任务后回车发送，`/quit` 退出。

继续上一次会话：

```text
python agent.py -r "继续未完成的任务"
```

指定接口、附带图片：

```text
python agent.py --provider local "查看当前目录结构"
python agent.py -i screenshot.png "说明这张界面截图中的问题"
```

## 交互命令

会话中输入 `/help` 可查看全部命令。常用命令如下。

| 命令 | 说明 |
|------|------|
| `/status` | 查看当前模型、上下文占用和安全开关 |
| `/model 名称 [low\|medium\|xhigh]` | 切换模型或思考强度 |
| `/provider 名称` | 切换配置中的接口 |
| `/new` | 开始新会话 |
| `/sessions` | 列出最近会话 |
| `/resume 编号` | 恢复指定会话 |
| `/continue` | 从中断处继续任务 |
| `/ls skills` | 列出技能 |
| `/read-skill 名称` | 显示技能流程 |
| `/use 名称 [参数]` | 执行脚本技能 |
| `/clean list` | 列出可清理的临时文件 |
| `/clean now` | 清理当前会话的临时文件，包括已生成的脚本 |
| `/quit` | 退出 |

思考强度默认为 `low`。`medium` 适用于一般任务。`xhigh` 会显著增加思考长度和上下文占用。

## 技能与离线库

技能位于 `skills/`。Markdown 流程由 `/read-skill` 显示，也可由模型读取。脚本技能通过 `/use` 执行，例如：

```text
/read-skill 周报转docx
/use read_xlsx 表.xlsx
```

办公文档和网页开发使用的库已置于 `vendor/`，运行时会加入 `PYTHONPATH`。程序会拒绝 `pip install`、`conda install` 和 `npm install`。

`preview_page` 使用系统已安装的 Edge 对页面截图，分辨率为 1440×900 和 390×844。`vendor/` 中的 Playwright 不包含浏览器。

## 会话与临时文件

Python 工具生成的脚本保存在当前会话目录中，会话结束后仍然保留，可在后续回合继续使用。`/clean now` 会删除当前会话的临时文件。超过 7 天未使用的任务目录在下次启动时清理，当前会话除外。

## 许可

本仓库源码采用 [MIT License](LICENSE)。`vendor/` 中的第三方包保留各自的上游许可证。

设计说明见 [docs/plan.md](docs/plan.md)，版本记录见 [docs/CHANGELOG.md](docs/CHANGELOG.md)。
