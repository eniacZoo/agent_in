# Changelog

## 3.4 — 2026-11-29

Win10 控制台不再用相对上移重绘当前块，会话里的 python 脚本留到下次还在。

- 重绘记下光标位置再写回。块比窗口高，或锚点已经滚出视口时改为追加。折行留两列，中文 Ambiguous 按两列。约 50ms 刷一次。`STREAM_DIFF=0` 关闭差分
- Windows 控制台试用：延迟折行加上只写 LF 会让光标停在行尾，`/model` 从行中间接着画。这两处已撤掉，普通 print 仍回行首
- 同一调用、同一结果的停机次数从 3 提到 10
- `run/*.py` 在回合结束时保留。`/clean now` 才删当前会话的脚本。过期目录仍按 7 天整目录清掉
- 系统提示列出本会话最近的脚本名。上下文压缩和插件运行时本版不动
- 对外发布：各期计划合成 `docs/plan.md`。开发期测试、运行日志、会话、用量和统计不进入发布树。配置示例不含真实地址或密钥。源码许可为 MIT，见 `LICENSE`

## 3.3 — 2026-10-10

vendor 原生扩展换成 CPython 3.14，任务脚本不再中途删掉，页面验收改为固定工具。

- lxml、greenlet、numpy、pandas、Pillow、pydantic-core 换成同版本 `cp314-win_amd64`。`python` 工具和 shell 用启动本进程的解释器，不再查找 `py -3.11`
- 导入失败时只报告当前解释器，并写明不要搜索其他 python
- temp 里成功写下的 `.py` `.ps1` `.bat` `.cmd` 计入产出。笔记和 json 不计。Qwen 档硬上限仍是 200
- `python` 工具的脚本留到本轮结束、且没有未完成待办时，才由 `clean_task` 清理
- 新工具 `preview_page`：用系统 Edge 在 1440×900 和 390×844 截图。打不开就停，不要自己写 Playwright

## 3.2 — 2026-10-07

技能子进程不再按系统 GBK 解码，后台任务转入时会等一小段首包。

- 脚本技能收集字节，按 utf-8 → gb18030 → locale 解码；环境与 shell 对齐，带 `PYTHONIOENCODING=utf-8` 和 `TASK_TEMP`
- 自动转入后台且日志仍空时，最多再等约 1 秒。仍空则说明日志可能还没写入，并提示 `wait_sec`
- `job action=output` 未传 `wait_sec` 时仍立即返回
- `skills/网页验收.md`：Edge 启动失败或页面打不开，报告原因并停，不改 Playwright / vendor / asyncio

## 3.1 — 2026-10-03

上下文改为只追加，长任务按进展停，并补上离线建站所需的工具和依赖。

- 截断或 JSON 不完整的工具调用不执行；会话记录 `finish_reason` 与缓存命中
- 按 provider 分预算：Qwen 128K / 32K / 200 轮，DeepSeek 196K / 16K / 300 轮；压缩改为结构化摘要
- 新工具：`python`、`job`、`todo_write`、`ask_user`；`shell` 超时转后台；`edit_file` 默认唯一匹配；`write_file` 可 append
- 任务文件隔离在 `temp/tasks/<session_id>/`；`/continue` 交接后续做，`/clean` 清理过期临时文件
- vendor 增加 FastAPI 栈（cp311）和免构建的 Vue 3 / ECharts；技能覆盖拆分入库、数据管理系统脚手架、Edge 验收
- shell 拒绝结束本进程、父进程，或按名字结束全部 python
- 同批验收：3.11 解释器解析与 30 轮刹车（plan24）、产出以文件变化为准（plan25）、确认空回车再问（plan26）

## 3.0 — 2026-09-13

会话树与当前流式块差分渲染。

- 消息带 `id` / `parent`，session 记 `leaf_id`；模型只看到 root → 当前叶
- `/tree` 看树，`/fork [id]` 分叉；`/history` 只显示当前路径
- 旧线性 `sessions/*.json` 按数组串成单链，可直接打开
- thinking / ai 未完成块按行差分重绘（stdlib ANSI，不抢屏）
- 第一期已含：`/config` 与 `/provider` 同源、office2、连接失败一句文案

## 2.0 — 2026-09-09

第 13 次增量之后的首个功能完整版本。

各期明细见下方「2.0 之前」。

- 5 个核心工具：`read_file` / `write_file` / `edit_file` / `shell` / `view_image`（后续增量补上 `glob` / `grep`）
- SAFE_MODE、危险命令审批、`temp/` 可删沙箱
- 办公流程 md（pptx/xlsx/docx/pdf/网页）+ vendor 离线包
- 会话、记忆、能力探测、provider 切换
- 密钥只放本机 `agent_config.json`，不进版本库

## 2.0 之前

这些期次没有单独的产品版本号，都在 2026-09-09 的 2.0 快照之前。

### 第 12 期

shell 能直接用 vendor 里的办公库，并补上读文件的流程。

- shell 把 `vendor/` 放进 `PYTHONPATH`
- SAFE_MODE 阻断 pip / conda / npm install
- 新增读 pptx、xlsx、docx、pdf 的流程 md。系统提示只索引文件名

### 第 11 期

修图片任务空转：shell 不再按系统编码崩掉，大图会先缩小。

- shell 按字节解码，顺序是 utf-8 → gb18030
- `view_image` 超限时用 Pillow 缩小
- 工具行把以 `Error:` 开头的结果标成失败
- 打满轮次的警告打到终端

### 第 10 期

终端里能看见工具做了什么、审批结果，以及当前上下文占用。

- 工具行固定显示名称、目标和审批结果
- `/status` 含 SAFE_MODE、工作目录、轮次和上下文占用
- banner 用真实上下文上限

### 第 9 期

技能是文件，不是新工具。

- 流程写成 `skills/*.md`。人用 `/read-skill`，模型用 `read_file`
- 脚本 skill 放 `skills/<name>/`，依赖放 `vendor/`，人用 `/use`
- 模型工具表仍是 5 个，不注册 `skill_*`

### 第 8 期

入口拆开，斜杠命令行为不变。

- `agent.py` 管启动，`loop.py` 管循环，`commands.py` 管斜杠命令

### 第 7 期

收紧核心：默认安全，模型只看见 5 个工具。

- SAFE_MODE 默认开，补上 Windows 危险命令和敏感路径
- 覆盖写入和多处替换需确认，去掉假的 `Created.`
- 模型只看见 5 个基础工具
- Ctrl-C 中止本轮，会话保留
- 记忆和技能只走斜杠命令

### 第 6 期

危险操作要审批，并留下审计。

- shell 逃逸检测；文件写出工作目录时真阻断
- skill 执行前做静态扫描，首次加载需确认
- 审批分放行、确认、强确认、阻断
- 审计写入 `logs/audit_YYYY-MM.jsonl`。密钥仍是明文

### 第 5 期

调用失败会重试，启动时探测模型能做什么。

- 可重试错误自动退避
- 按模型限流
- 启动探测 tool call、视觉和上下文上限，结果缓存。探测失败则降级

### 第 4 期

配置、会话和上下文可以跨进程留住。

- `agent_config.json`，优先级是命令行、配置文件、环境变量
- `sessions/` 与 `/resume`
- 多 provider 切换
- 上下文接近上限时摘要，或截断工具结果
- 会话级 token 汇总

### 第 3 期

能看见思考和写代码的过程，也能看图。

- 思考与写代码过程流式回显
- `view_image` 与 `--image`，图片送进模型

### 第 2 期

技能、记忆和运行日志可以留下来。

- `skills/`，命令有 `/ls skills`、`/use`、`/del`
- `memory/MEMORY.md` 跨会话保留
- 连接、上下文和工具调用写入日志

### 第 1 期

从 `chat_3.8.py` 拆出的命令行 Agent。

- OpenAI 兼容的流式对话
- 工具为 `read_file`、`write_file`、`edit_file`、`shell`
- 危险命令执行前确认
- 只依赖 Python 标准库

2026-09-10 整理：设计文档与本 Changelog 归入 `docs/`。`README.md` 留在根目录。对外发布时去掉了开发期验收脚本。
