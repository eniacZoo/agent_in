# Changelog

## 4.1.1 — 2026-12-12

针对 Windows 10 内网 WPS 的 Excel 工作流更新。沿用 4.1.0 的命令与配置，基础功能不增加离线依赖。

- `read_file` 汇报公式数、缓存空或未知数、错误坐标和复杂对象风险。`/use read_xlsx` 同时显示公式与缓存，常见的 data_only=True 视图直接保存会在运行前提示。
- 新增 `excel/agent_xlsx.py`。按数据、公式和样式授权区域，校验临时文件后再另存，保护原件、批注、链接、数字格式、验证、隐藏工作表和 VBA 部件。遇复杂对象停止受控另存。
- 纯美化可保留原公式缓存。改数或改公式后请求打开时重算。可信普通 xlsx 可选择用本地 LibreOffice 计算副本，回填缓存并核对指定结果。默认不启动外部程序。
- 新增报表、台账、打印三种排版和按需阅读的公式、排版指南，附可在无模型环境下运行的月报样例和离线回归测试。
- 在 macOS 上通过样例重算、打印预览和自动化测试。Windows 10 / WPS 原生重算和分页待实机验收，见 [验收说明](excel/README.md)。

## 4.1.0 — 2026-12-06

新功能版本：规划模式和 MCP 客户端。

- 规划模式 `/plan [任务]`：只读摸底 → 追问（每次一两个、带推荐项，优先问数据口径和异常值、权限流程、风格参考、验收标准）→ `propose_plan` 提交方案，你选批准 / 提修改意见 / 先不做。批准后同一回合自动执行，写工具放开；方案存进 `approved_plan.md` 并固定在系统提示里，压缩上下文也不丢，结束前逐条核对验收标准。规划模式里写文件、改文件被禁用（任务临时目录除外），提示符前显示 `[规划]`；`/plan off` 退出，`/plan show` 看方案，`/new` 自动退出
- MCP 客户端（`mcp_client.py`，只用标准库）：本地进程（stdio）和 Streamable HTTP（JSON 或 SSE 返回、会话 id）两种连接方式；`agent_config.json` 的 `mcp.servers` 配置，`enabled` 的启动时自动连接，`/mcp`、`/mcp on|off 名称` 管理。工具名 `mcp__服务器__工具`，只有连上的服务器才发给模型；标了只读或匹配 `auto_approve` 的工具直接执行，其余每次都要确认（不分 SAFE_MODE、单次任务一律拒绝、写入审计日志），规划模式只给只读工具。参数里数组排到整数前面，绕开部分 Qwen 节点丢参的问题
- 模拟邮箱 MCP 服务器 `mcp_servers/mail_mock.py`：列出、读、搜索、起草、发送，银行办公场景的示例邮件，stdio 和 HTTP 两种方式都能跑；示例配置里加了 `mail` 条目
- 新 skill `skills/邮件.md`：未读汇总按待办分组、先起草给用户看、用户说发才发、不群发不替用户承诺
- 实测（Qwen4 35B）：规划模式下先问 3 个问题、提交方案、批准后写页面并用 preview_page 验收，62 秒 $0.003；接模拟邮箱汇总未读并起草回复、没有擅自发送，20 秒 $0.0007

## 4.0.3 — 2026-12-06

开发机装上 Python 3.14（和 vendor、内网一致）后，补测了以前在 3.11 上测不到的路径。

- read_file 读 pptx：以前每页只给标题，正文和表格全丢；现在给出标题、正文和表格前几行，最多 30 页
- vendor 移除 playwright、greenlet、pyee（约 108MB，vendor 从约 250MB 降到约 160MB）。preview_page 和 web_fetch render=true 早已改用标准库驱动 Edge，不再需要它们
- 在 3.14 下验证通过：读 docx / pptx、python 工具里的 pandas、建站模板的 FastAPI 后端加前端全流程
- 「列循环须有上界」只在脚本引用的 xlsx 里真有列数虚高（max_column > 300，多是整行刷了格式）的 sheet 时才拦，并报出是哪张表、多少列；列数正常的表照常运行。以前不看表一律拦截，Qwen4 35B 三个任务里有两个被误拦
- write_file 写 .ps1 时带 UTF-8 BOM（追加不重复加）：Windows PowerShell 5.1 把无 BOM 的脚本按 GBK 读，中文全乱
- install.ps1 生成的 agent_tide（.cmd 和 PowerShell 函数）先读注册表里的用户变量 AGENT_IN_PYTHON / AGENT_IN_HOME，读不到再用窗口里继承的值：重跑 install.ps1 换了 Python 后，已经开着的终端不用重开也生效。已安装过的机器打完补丁后重跑一次 install.ps1
- update.py：补丁删文件后，顺手删掉因此变空的目录（只剩 __pycache__ 也算空）。注意打 4.0.3 时运行的还是旧版 update.py，vendor 里 playwright 等目录会留下空壳，不影响使用，下一次打补丁起会清理

## 4.0.2 — 2026-12-05

只改工具和技能，不加系统提示规则。来自 4.0.1 上 Qwen 27B 再跑一遍「设备分层管理系统」时卡住的三处：页面验收时 actions 一直传不过去、服务端口乱、ECharts 报错调了 140 多轮。

- preview_page 去掉 wait_ms 参数：OpenRouter 上的 Qwen（wafer）把「整数参数后面跟数组参数」解析坏，模型先写 wait_ms 再写 actions 时 actions 整个丢失（实测 6 次全丢，去掉 wait_ms 后全对）。等待改用 actions 里的 {"wait": 毫秒}；旧调用传 wait_ms 照样认
- 页面操作意图提醒：模型这一轮打算 eval / 点击 / 拖拽，工具却没收到 actions 时，在结果里说明原因和正确写法；同一页面连续多次只截图时也提醒一次。只在这两种情况出现
- preview_page 结果附上表单当前值（输入框、下拉、勾选框）。可见文字里本来看不到输入框的值，模型曾因此以为参数页是空的
- job 工具新增 action=port：查谁在监听某个端口，kill=true 时连子进程一起结束（不动 1024 以下端口和系统进程）。重启服务前先清端口，旧进程不会继续占着端口回旧结果
- 建站模板加标准库后端 backend/server.py：接口和 FastAPI 版一样，前端不用改；vendor 与 Python 版本不匹配时用它。内置按列名生成 SQL 占位符、关掉 Windows 端口复用、中文路径解码、静态文件防目录穿越、错误统一回 JSON。start.bat 自动选后端、按 AGENT_IN_PYTHON → py → python 找解释器、端口被占先提示
- 模板前端的 ECharts 实例改用 markRaw（放进 Vue 响应式数据会报错，这正是那 140 多轮的根因）；数据管理系统 skill 加「已知的坑」一节
- read_file 读 xlsx 时标出高频值：数值列里某个值占比异常高（如 日均=1000 ×211、天数=1 ×244）或出现「-」「#DIV/0!」这类占位符，提示汇总前先核实；编号、日期列不算。结构摘要上限从 8000 字提到 10000 字
- web_fetch 的 save_as 覆盖已有文件前也先备份（4.0.1 只给 write_file 加了备份）
- 无头浏览器的临时目录：启动时清掉一小时前没删干净的

## 4.0.1 — 2026-12-05

修复用 Qwen 27B 和 DeepSeek 4.1 flash 各跑一遍「设备分层管理系统」时暴露的问题：误覆盖、压缩后丢需求、PowerShell 把文件写成乱码、浏览器验收在本机用不了等。

- write_file：本回合刚写过的文件被整个替换、开头又对不上时先拦下（多半是分段写忘了 mode="append"），确实要替换须显式 mode="overwrite"；覆盖前自动备份到任务临时目录，结果写明「原 N 行 → 现 M 行」，内容少了一半以上会提醒。工作目录内覆盖不再逐次确认，长任务不再停在确认框上等人
- 写入后语法检查：write_file / edit_file 写完 .py、.json 自动检查，装了 node 时 .js 也查（浏览器 ES module 按 module 查），文件被截断能当场发现
- preview_page 改用标准库 + 系统 Edge 的 DevTools 协议，不再依赖 Playwright / greenlet，任何 Python 版本都能用；新增 drag（HTML5 拖放和鼠标拖动库都行）、eval（读页面状态）、hover 步骤；页面弹出的 alert / confirm / prompt 自动处理并报告（prompt 可用 "prompt" 指定填写内容）
- web_fetch render=true 改走同一个引擎：新版 Edge 的 msedge.exe 只是启动器，--dump-dom 拿不到输出，现在只作兜底
- 启动自检：检测 vendor 编译版本与当前 Python 是否一致、有没有 Edge 和 node，写进系统提示，并在启动时提醒。模型不用再花十几轮排查 Python 环境、找别的解释器或自己写浏览器脚本
- 压缩：除了最近一次的要求，还一直钉住用户最初的任务原文；「继续」「/continue」这类消息不再顶掉原来的要求，追问之后参数、阈值、规则也不会从摘要里消失。摘要开头写明是程序生成的、不是用户新消息（Qwen 曾把它当成用户重发、从头再规划）；摘要要求逐条保留用户给的参数与规则
- 思考回传按档截断：切点几轮才挪一次，不再每轮都让请求前缀变化、缓存从那里全部失效
- 回合结束只清后台任务日志，模型自己写的验收脚本、截图、备份留到会话结束，追问时不用重写
- shell：PowerShell 每条命令先切到 UTF-8（Get-Content | Set-Content 不再把中文写成乱码，管道里 python 的中文输出也不乱）；在 PowerShell 里用 heredoc（<<EOF）直接提示改用 python 工具；子进程有 AGENT_HOME 环境变量
- grep：path 可以是单个文件（以前必定返回 no matches）；不给 glob 时搜全部文本文件（以前默认不搜 .js / .html / .css）；从工作目录根往下搜时跳过 temp/
- skills 路径：系统提示写明程序目录；read_file 写 skills/xxx.md 在工作目录找不到时回退到程序目录（/dir 切换目录后不再找不到 skill）
- 安全规则误报：删除单个文件的 Remove-Item -Force 不再当递归删除拦截；PowerShell 的 "$($_.LineNumber)" 这类取属性的子表达式不再当命令替换
- 去掉模型漏进正文的工具调用标记（Qwen 偶尔在正文末尾吐出 <parameter name=...>）

## 4.0.0「潮汐」— 2026-12-05

大版本，也是稳定版本。上下文像潮水，随任务涨起，到线就退：Qwen xhigh 长任务不再撑爆上下文，超限能自己恢复；终端改成「工具一行、结果一行」，思考折叠，回复渲染 Markdown；之后的修复以 4.0.x 增量补丁发布。

- 版本号统一放在 `version.py`，带代号；横幅与 `-V` 显示「4.0.0「潮汐」」
- 增量更新：`update.py` 应用补丁包（只装改动到的文件 + 清单）。核对版本与校验值，本地改过的文件不默默覆盖，先备份、失败自动回滚，`--rollback` 撤销；永不触碰配置与会话等本机数据
- 压缩：单个长任务（一条用户消息 + 上百轮工具调用）也能压。用户当前请求原文固定在摘要后，不再为了保留它而保留它之后的全部内容。二次压缩沿用上一份的原话
- 摘要：放得下时在原窗口末尾追加压缩指令（前缀相同，缓存命中，摘要模型看得到全文）；放不下时退回节选；都不行用程序兜底
- 估算：以上一次接口返回的真实 prompt_tokens 为锚点，只粗估之后新增的消息；粗估再按真实值校准。Qwen 把数字逐位切分，数字表格以前会低估一倍多
- 思考回传：当前回合按字符预算（Qwen 档默认 12000，`keep_reasoning_chars`）从新到旧回传，最新一条超预算只回传首尾节选。以前整回合全回传，xhigh 四五轮就超限。估算也计入回传的思考
- 超限：接口报上下文超长时压缩后重试本轮，并从报错里学到真实上限（OpenRouter、vLLM、DeepSeek 写法都认）。压缩后仍放不下才停，并说明原因
- 思考写满单次输出上限还没结果时，本回合自动降一档（xhigh → medium → low）重试，不再续写到空回复结束。空回复提醒模型一次
- 错误分类：鉴权 401/403、模型不存在 404、限流 429、请求被拒 400、服务端 5xx、超限各给各的提示，不再一律「无法连接模型」。OpenRouter 流中错误事件也能识别
- 流卡住：首包之后超过 180 秒没有任何字节判定卡住（`STREAM_STALL_SEC`），流中断时重试本轮一次。TLS 握手 / EOF 中断改为可重试
- read_file 缓存按 mtime 与大小校验，文件改过就重读。以前改完再读会拿到改之前的内容
- 终端：检测到 Windows Terminal / VS Code 时用 Unicode 符号和 diff 背景色，conhost 仍用 ASCII（`AGENT_UI=fancy|plain` 可强制）。工具调用「● 名称 参数 / ⎿ 结果」两行；edit_file 显示带行号的真实 diff；等待模型、思考中、生成工具参数时当前行是实时状态（耗时、字数、轮次）
- 思考默认折叠成一行（`THINK_VIEW` 或 `/think fold|stream|off`）；回复按行渲染 Markdown，表格按显示宽度对齐。不再做光标回退重绘
- 回合结束一行显示轮次、耗时、上下文峰值、输入（缓存命中）、输出和花费（接口带 cost 时）
- 日志的 WARN/ERROR 默认只写文件，不再在终端重复（`LOG_TERMINAL=error|all` 可打开）
- 节选摘要带上模型思考的末尾（结论常常只写在思考里）；输出不是终端时不画转圈
- `context.py` 删去不再调用的旧滑窗 / 截断代码
- 发布树整理：README 重写；CHANGELOG 移到根目录；开发期设计文档、测试与发布脚本不再放进仓库；示例配置加上 OpenRouter

### 4.0.0 发布后补充（版本号不变）

- `/dir [路径|-]`（别名 `/cd`）：会话中切换工作目录，支持相对路径、`~`、`%VAR%`、拖进来的带引号路径，`/dir -` 切回上一个。切换后提示模型旧的相对路径属于旧目录；脚本技能也跟着新目录跑
- `install.ps1`（可选）：设置 `AGENT_IN_HOME` / `AGENT_IN_PYTHON`，生成 `bin\agent_tide.cmd` 并加进用户 PATH；执行策略允许时再往 PowerShell 配置文件加同名函数。不需要管理员，`-Uninstall` 撤销
- 新工具 `web_fetch`：读网页正文（编码、gzip、跳转、系统代理），长页存全文供分段读；`render=true` 用系统 Edge 执行脚本；文件自动下载；`save_as` 走写文件审批；同一网站连续连不上就跳过
- 新工具 `web_search`：配置了 Brave / Tavily / SearXNG 就用 API；否则 Bing 网页兜底并按相关性过滤，结果不相关如实报告
- `preview_page`：可直接打开本地 html；等网络空闲和图表画完（`wait_ms`）；`actions` 按步骤点击、填写、选择、等待；返回可见文字、失败的网络请求和每一步的结果
- `python` 工具加 `script=`：改完会话里的脚本直接重跑，不用重贴整段代码
- 技能整理：去掉过时的「5 个工具」说法；脚本统一走 python 工具、笔记统一写任务临时目录；翻译和 Word / PPT 转 PDF 改用 PowerShell 调 Office（vendor 里没有 pywin32）；PDF 扫描件改为导出页内嵌图片；网页、网页验收按新工具重写；五个「读*.md」旧名文件合并删除，旧名照样能用
- 建站脚手架 `start.bat`：中文提示不再乱码；按 `AGENT_IN_HOME`、`AGENT_IN_PYTHON` 找 vendor 和解释器
- 修正：`/dir` 用法提示里的 f-string 在 Python 3.11 上是语法错误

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
