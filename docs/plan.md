# agent_in 设计说明

当前产品版本 **3.4**。本文合并各期设计，只保留仍对使用者有用的决定。实现以源码为准。

## 产品

跨平台命令行 Agent。核心只用 Python 标准库，通过 OpenAI 兼容接口对话，并在本机调用固定工具。

12 个工具：`read_file`、`write_file`、`edit_file`、`shell`、`python`、`preview_page`、`job`、`todo_write`、`ask_user`、`view_image`、`glob`、`grep`。

技能是文件，不是新的 function。流程写在 `skills/*.md`，由人 `/read-skill` 或模型 `read_file`。脚本技能放在 `skills/<name>/`，由人 `/use`。不要把 `skill_*` 注册进工具表。

## 原则

- 工具表保持固定。新能力优先写成技能或改进现有工具。
- 密钥只放本机 `agent_config.json` 或环境变量，不进版本库。
- 危险 shell、写出工作目录、覆盖写入，先审批再执行。
- 办公文档（xlsx、docx、pptx、pdf）和网页，走 `vendor/` 里的离线包，禁止 `pip` / `conda` / `npm install`。
- 不做插件市场、MCP、钩子或子代理。这些会绕过现有的工具守卫和审批。
- 本仓库源码使用 MIT 许可。`vendor/` 里的第三方包沿用各自的上游许可证。

## 配置

复制 `agent_config.example.json` 为 `agent_config.json`，填入自己的地址、模型和密钥。

优先级：命令行 > `agent_config.json` > 环境变量 > 内置默认。

内置默认只有一个 DeepSeek 兼容入口，密钥为空。其余 provider 由使用者自己添加。`/model` 和 `/provider` 列出的是配置里实际有的名字。

预算分两档：

| 档 | 何时使用 | 窗口 | 单次输出 | 工具轮次 | 压缩比例 | 回传思考 |
|----|----------|------|----------|----------|----------|----------|
| Qwen | provider 名以 `office` 开头，或 `kind` 为 `qwen` | 128K | 32K | 200 | 0.70 | 是 |
| DeepSeek | 其余 | 196K | 16K | 300 | 0.75 | 否 |

思考强度是请求参数 `low` / `medium` / `xhigh`，用 `/model <provider> <强度>` 切换。系统提示词压不住服务端已经给出的思考预算。

带 `request` 字段的 provider 会把该对象并进请求体，用来适配不同网关的推理开关。名字以 `office` 开头、且没有 `request` 的 provider，则发送 `enable_thinking` 与 `reasoning_effort`。

## 上下文

未到阈值只追加，不每轮滑动截断。估算占用达到「输入预算 × 压缩比例」时，才做一次结构化摘要。压缩时大约保留最近 24K token 的原文。摘要失败则退回用户原话节选和最近的工具调用简述。

下一次压缩会并入上一份摘要。估算按字符粗算，英文代码会估高。

Qwen 档把本轮思考链留在最近原文里，所以一次很长的思考会占后续轮次。需要短思考时，把强度调到 `low` 或 `medium`。

## 终端

Windows 控制台用绝对光标重绘当前未完成的思考或回复块。块比窗口高，或锚点已经滚出视口时，改为追加，不再向上翻行。折行留两列余量。中文 Ambiguous 宽度在 Windows 上按两列算。大约 50ms 刷一次。`STREAM_DIFF=0` 关闭差分，退回普通输出。

只打开 VT 处理。不要延迟换行，也不要把标准输出收成只写 LF。在 Windows 传统控制台上，那两处会让光标停在行尾，下一次普通 `print` 从行中间接着画。

## 会话产物

`python` 工具写下的脚本留在本会话的 `temp/tasks/<id>/run/`。回合结束不删。`/clean now` 删除当前会话（含这些脚本）。其他任务目录超过 7 天未活动则整目录清理，当前会话除外。

系统提示只列出本会话最近约 20 个脚本名，不把文件正文塞进提示。

## 停机

同一工具、同一参数、同一结果连续出现 10 次，停止并提示从这里继续。连续工具错误仍是 5 次停止。这两条不是同一个限制。

## 安全

- `SAFE_MODE` 默认开。
- 规则在 `rules/dangerous_shell.json` 与 `rules/sensitive_paths.json`。
- 审计写在 `logs/audit_*.jsonl`。日志、会话、用量、记忆都是本机运行数据，不进版本库。
- 技能首次执行前做静态扫描，并要求确认。

## 页面验收

自己做的页面用 `preview_page`。它调用系统 Edge，在 1440×900 和 390×844 截图。打不开就停。`vendor/` 里的 Playwright 不含浏览器。

## 版本脉络

- 1：从独立的 OpenAI 兼容客户端拆出 Agent 循环和四个文件工具。
- 2–6：技能、记忆、日志、多 provider、重试、能力探测、审批与审计。
- 7–9：默认安全；入口拆成 `agent.py` / `loop.py` / `commands.py`；技能保持为文件。
- 10–12：工具状态可见；图片任务不因系统编码中断；shell 使用 `vendor/`，并补上办公文档流程。
- 2.0：上述能力合到同一产品版本。
- 3.0：会话树（`/tree`、`/fork`）和流式块差分渲染。
- 3.1：上下文改为追加后按阈值压缩；补上 `python`、`job`、`todo_write`、`ask_user`。
- 3.2：技能子进程按 utf-8 → gb18030 → locale 解码。
- 3.3：`vendor` 原生扩展换为 CPython 3.14；`preview_page` 固定走系统 Edge。
- 3.4：Windows 重绘改为绝对光标；会话脚本跨回合保留；同一结果的停机次数为 10。

更细的行为变化见 `docs/CHANGELOG.md`。目录见 `docs/目录结构.md`。
