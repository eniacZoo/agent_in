# agent_in

离线优先的命令行 Agent。当前版本 **4.1.1「潮汐」**。

agent_in 在你指定的工作目录里接任务，通过 OpenAI 兼容接口调用大模型，由模型自己读写文件、执行命令、用 Python 处理表格和文档、上网查资料、打开自己做的网页点一遍验收，一直做到任务完成，或者停下来请你拍板。

- 核心只用 Python 标准库；办公文档和建站要用的第三方包已经放在 `vendor/`，内网离线也能用
- 适合两类工作：日常办公（Excel 拆分汇总、Word 周报、PPT、PDF 翻译）和轻量的代码编写（小工具、数据脚本、本地网页）
- 接 DeepSeek、OpenRouter、本地 vLLM / Qwen 等任何 OpenAI 兼容接口

---

## 4.1.1  在 WPS 中处理月报和台账

重点改进旧表的单元格保护、公式复核和中文排版。沿用 4.1.0 的[规划模式](#规划模式plan)和 [MCP 客户端](#mcp接外部工具)。适用于 Windows 10 / 11，基础流程不需要新增 pip 包、联网、Excel COM 或开启宏。

可以直接给 Agent 这样的任务：

- “把十二月月报中滨江的完成数改成 108，保持原有公式、批注和格式。另存一份，核对合计。”
- “按台账样式美化 B5:H18，D 和 E 是填报列，第 18 行是合计。保留原有红字和所有数据。”
- “用黑白打印版整理这份明细，重复表头。核对总目标、总完成数和加权完成率。”

**先试样例**。在项目根目录打开 PowerShell，不用配置模型就能生成包含报表、台账、打印三个工作表的虚构月报。输出文件已存在时换一个文件名。

```powershell
python agent.py -V
python excel/demo.py "WPS样例.xlsx"
python -m unittest discover -s tests -v
```

用 WPS 打开样例，目标 1,136 件、完成 1,072 件、剩余 64 件、完成率 94.4%。只在台账页把 E6 从 105 改为 108，重算后 E18 应为 1,075、F18 为 61、G18 为 94.6%。检查打印预览、表头和填报底色。详见 [Windows 10 与 WPS 验收步骤](excel/README.md)。

**离线计算**。默认会请求打开时完整重算。写入公式后若没有缓存，请在 WPS 中重算并保存，再用 `/use read_xlsx 文件.xlsx` 复查首表。可选安装 LibreOffice，将其 program 目录放在 PATH 中，在可信的普通表上用 `python excel/demo.py 新样例.xlsx --recalc` 试算。不会自动安装软件或启动 WPS。跨软件结果仍以业务核对为准。

**范围**。受控另存只对通过 `agent_xlsx.save_checked` 的操作生效。模型执行的任意外部脚本不受此函数全面保护。含切片器、绘图、外链等复杂对象的模板会停止受控另存。请保留原件，用 WPS 编辑原模板或让 Agent 独立生成结果表。

## 4.0「潮汐」

名字来自这一版最核心的改进：上下文像潮水，随任务涨起，到线就退，不再漫过堤岸。4.0 是一个大版本，也是一个稳定版本；后续的小修订以增量补丁发布（见[更新](#更新)）。

- **长任务不再撑爆上下文**：一条指令跑上百轮工具调用，也能在回合中途压缩；你的原话一直保留；摘要优先在原窗口上做，命中缓存，看得到全文
- **按真实用量估算**：以接口返回的 token 数为锚点并自动校准。旧算法按字符数估，Qwen 处理数字表格时会低估一倍多
- **对思考模型友好**：思考链按预算回传；思考写满输出上限还没结果时自动降一档重试；空回复会提醒一次
- **出错说人话，能自己恢复**：上下文超限时压缩后重试；鉴权、模型不存在、限流、服务端错误各有提示；流卡住、网络中断自动重试
- **新的终端界面**：工具一行、结果一行；思考折叠成一行；等待和生成时有实时状态；回复渲染 Markdown，中文表格对齐；改文件显示带行号的 diff
- **能上网了**：`web_search` 找资料，`web_fetch` 读正文（自动处理编码、压缩、跳转、代理，脚本生成的页面用系统 Edge 渲染，文件直接下载）；`preview_page` 能直接打开本地 html、等图表画完、按步骤点按钮填表单，并报告失败的网络请求
- **随手可用**：`/dir` 随时切换工作目录；可选的 `install.ps1` 注册 `agent_tide` 命令，打开 PowerShell 就能用
- **增量更新**：补丁包加 `update.py`，只替换改动到的文件，先备份，可回滚

完整变更见 [CHANGELOG.md](CHANGELOG.md)。

---

## 快速开始

### 1. 准备环境

- **Windows 10 / 11 + Python 3.14**（推荐）。`vendor/` 里的原生扩展按 CPython 3.14 win_amd64 编译。其他版本仍可使用核心命令。部分 Office 功能和原生依赖可能无法导入
- **一个 OpenAI 兼容接口**：地址、模型名、API Key
- 网页截图验收用系统自带的 **Microsoft Edge**

macOS / Linux 也能运行核心功能，`vendor/` 里的原生包不适用。

### 2. 配置

```powershell
copy agent_config.example.json agent_config.json
```

打开 `agent_config.json`，把 `YOUR_API_KEY` 换成真实密钥、`model` 换成实际模型名。示例里有三种接法：

| 名字 | 适用 | 要点 |
|------|------|------|
| `default` | DeepSeek 等云端接口 | 只需地址、密钥、模型名 |
| `local` | 本地 vLLM / Qwen | 保留 `"kind": "qwen"`，套用 Qwen 的上下文预算 |
| `openrouter` | OpenRouter | `request` 里的内容会原样并入请求体，用来开思考、指定上游 |

`"provider"` 决定启动时默认用哪一个。`agent_config.json` 只留在本机，已在 `.gitignore` 里。

### 3. 运行

```powershell
python agent.py                                   # 交互模式，在当前目录工作
python agent.py -w D:\work\月报                    # 指定工作目录
python agent.py "列出当前目录的文件并说明用途"        # 单次任务，做完退出
python agent.py -r                                # 继续上一次会话
python agent.py --provider local "看一下目录结构"    # 临时换接口
python agent.py -i 截图.png "说明这张截图里的问题"    # 附带图片
python agent.py -V                                # 版本
```

交互模式里直接输入任务回车；`/help` 看全部命令，`/quit` 退出。

### 4. 可选：注册 agent_tide 命令

不想每次 `cd` 到程序目录再敲 `python agent.py`，可以执行一次：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

之后打开**新的** PowerShell 窗口，在任何目录输入 `agent_tide`（参数和 `agent.py` 一样，如 `agent_tide -w D:\work\月报`）。脚本只改当前用户的设置，不需要管理员：

- 设置用户环境变量 `AGENT_IN_HOME`（程序目录）和 `AGENT_IN_PYTHON`（找到的 Python，优先 3.14）
- 生成 `bin\agent_tide.cmd` 并把 `bin\` 加进用户 PATH
- 执行策略允许运行脚本时，再往 PowerShell 配置文件里加一个同名函数（避免 cmd 在 Ctrl+C 之后问「终止批处理操作吗」）

可选参数：`-Python <python.exe 路径>` 指定解释器，`-Name tide` 换命令名，`-NoProfile` 不改配置文件，`-Uninstall` 全部撤销。

---

## 界面

一次典型的任务长这样（Windows Terminal 下）：

```text
› 把 sales.xlsx 按区域拆成多个 sheet

○ 思考 6s · 1.2K 字
● read_file  sales.xlsx
  ⎿  结构摘要 · [sales.xlsx] 2 个 sheet …
● edit_file  split.py
  ⎿  已替换 1 处
        3 - ws = wb.active
        3 + ws = wb['明细']
● python  wb = openpyxl.load_workbook('sales.xlsx')  (34 行)
  ⎿  写出 6 个 sheet · 0.8s

已按区域拆成 6 个 sheet，写到 output/按区域.xlsx。

  区域  行数  金额（万）
  ────  ────  ──────────
  华东   412     1,286.4
  华南   298       903.7

  ── 4 轮 · 38.4s · 上下文 21K/128K · 输入 72.5K（缓存 64%）· 输出 910 · $0.0061 ──
```

- **● 一行是工具调用，⎿ 是结果**。`edit_file` 显示带行号的 diff，`write_file` 先预览前几行
- **思考默认折叠成一行**，只显示用时和字数。想看全文用 `/think stream`，不想看用 `/think off`
- **等待模型、思考中、生成工具参数时**，当前行是一条实时状态（耗时、字数、第几轮、上下文占用），长时间思考不会像卡住
- **回复按行渲染 Markdown**：标题、加粗、行内代码、列表、代码块，表格按中文显示宽度对齐
- **每个回合结束一行统计**：轮次、耗时、上下文峰值、输入（缓存命中率）、输出，接口返回费用时显示花费

界面分两档，自动选择：

| 外观 | 何时 | 特点 |
|------|------|------|
| fancy | Windows Terminal、VS Code 终端、macOS / Linux 终端 | Unicode 符号，diff 行带背景色 |
| plain | Windows 传统控制台（conhost）、输出被重定向 | 只用 ASCII 符号，中文 GBK 字体也能正常显示，布局相同 |

相关开关（环境变量，PowerShell 里用 `$env:AGENT_UI="plain"` 设置）：

| 变量 | 作用 |
|------|------|
| `AGENT_UI=fancy\|plain` | 强制外观 |
| `THINK_VIEW=fold\|stream\|off` | 思考显示方式（也可以用 `/think` 随时切换） |
| `COLOR=never\|always` | 关闭 / 强制颜色 |
| `SPINNER=0` | 关闭实时状态行和转圈 |
| `STREAM_CODE=0` | 不显示文件预览和 diff |
| `AGENT_AMBIGUOUS_WIDE=0\|1` | 表格错位时手动指定"宽度不定"字符占 1 列还是 2 列 |
| `LOG_TERMINAL=error\|all` | 把日志里的错误 / 警告也打到终端（默认只写日志文件） |

---

## 常用命令

| 命令 | 说明 |
|------|------|
| `/status` | 当前模型、上下文占用、本会话统计、安全开关 |
| `/model 名称 [low\|medium\|xhigh]` | 切换模型或思考强度 |
| `/provider 名称` | 切换配置里的接口 |
| `/think fold\|stream\|off` | 思考显示：折叠 / 流式全文 / 不显示 |
| `/dir [路径\|-]` | 查看 / 切换工作目录；支持相对路径、`~`、`%VAR%`，`/dir -` 切回上一个 |
| `/plan [任务]` | 规划模式：只读摸底 → 追问 → 出方案，你批准后自动执行；`/plan off` 退出，`/plan show` 看已批准的方案 |
| `/mcp [on\|off 名称]` | 列出 MCP 服务器；连接或断开某个服务器（连上后它的工具才会给模型） |
| `/new` | 开新会话 |
| `/sessions`、`/resume 编号` | 最近会话、恢复会话 |
| `/continue` | 任务被停下后，从交接摘要接着做 |
| `/tree`、`/fork [id]` | 会话树；从某条消息分叉 |
| `/memory`、`/memory add 文本` | 查看 / 追加跨会话记忆 |
| `/ls skills`、`/read-skill 名称`、`/use 名称 [参数]` | 列出技能、查看流程、执行脚本技能 |
| `/clean list`、`/clean now` | 列出 / 清理临时文件 |
| `/paste` | 多行粘贴（单独一行 `.` 结束） |
| `/quit` | 退出 |

按 Ctrl+C 中止当前回合，会话保留。

---

## 工具

模型能用的工具固定为 14 个。新能力优先写成技能文件，不轻易加工具。

| 工具 | 作用 |
|------|------|
| `read_file` | 读文本（带行号，单次最多 500 行）；xlsx / docx / pptx / pdf 返回结构摘要，xlsx 还会标出高频值、公式缓存样例、可见错误和复杂对象风险 |
| `write_file` | 新建、覆盖或追加文件；覆盖前自动备份并写明原行数 → 新行数，本回合刚写的文件被误整份替换会先拦下；写完 .py / .json / .js 自动做语法检查 |
| `edit_file` | 精确替换，可一次提交多处，返回 diff |
| `shell` | 执行命令（Windows 下是 PowerShell）；超过 15 秒自动转后台，不会被杀掉 |
| `python` | 直接运行 Python 片段，自带 `vendor/` 里的包；脚本留在会话目录，改完用 `script=` 重跑 |
| `job` | 查看后台任务的新输出，或停止它；`action=port` 查谁占着某个端口，`kill=true` 一并结束 |
| `glob`、`grep` | 找文件、搜内容（`grep` 的 path 可以是目录或单个文件，默认搜全部文本文件） |
| `todo_write` | 多步任务的待办清单，压缩上下文后仍保留 |
| `ask_user` | 需要你拍板时出选择题 |
| `view_image` | 看图（模型支持视觉时） |
| `web_search` | 搜索网页，返回标题、地址、摘要（见下方[网页](#网页)） |
| `web_fetch` | 读网页正文：标题、段落、列表、表格、编号链接；`render=true` 用 Edge 执行脚本后再读；文件自动下载 |
| `preview_page` | 验收自己做的网页：本地 html 或 http 地址，等加载和图表画完，可按步骤点按钮、填表单、拖拽、执行 JS 读状态，在 1440×900 与 390×844 截图，报告控制台错误、失败的请求、弹窗和表单当前值。只用系统 Edge，不依赖 Playwright |

### 网页

- **读网页**：`web_fetch` 只做 GET，不登录。正文太长时只返回前一段，全文存进任务临时目录，模型会用 `read_file` 分段读。同一个网站连续两次连不上就跳过，提示换来源
- **搜索**：没配置时用 Bing 网页结果兜底，并去掉和查询不相关的条目。Bing 对脚本访问常给出不稳定的结果，查不到时模型会直接打开已知的官方网站。要稳定的搜索，在 `agent_config.json` 里配置搜索 API：

  ```json
  "web": {"search_engine": "auto", "brave_api_key": "", "tavily_api_key": "", "searxng_url": ""}
  ```

  填了哪个就优先用哪个：[Brave Search API](https://brave.com/search/api/)、[Tavily](https://tavily.com/)（都要申请 key，额度以官网为准），或者内网自建的 [SearXNG](https://docs.searxng.org/)（需开启 json 输出）。DuckDuckGo、百度对脚本请求要人机验证，没有接入
- **内网离线**：搜索和外网网页不可用，内网地址照常能读
- **验收自己的网页**：静态页面直接给文件路径；有后端先起服务再给 `http://127.0.0.1:端口/`。页面用 `fetch()` 读同目录数据时，`file://` 会被浏览器拦截，需要起个本地服务

---

## 规划模式（/plan）

需求有不少含糊的地方、或者做错了返工代价大时，先输入 `/plan`（也可以 `/plan 任务内容` 直接开始）：

1. **只读摸底**：模型只能读文件、搜索、读 Excel 和网页，写文件和改文件被禁用（任务临时目录里的笔记除外）
2. **追问**：把会影响结果的疑点问清楚，每次一两个、带推荐选项，例如数据口径和异常值、角色权限、风格参考、验收标准
3. **出方案**：目标、关键决定（含你的回答）、步骤（每步怎么验证）、交付物与验收标准，交给你选：批准 / 提修改意见 / 先不做
4. **批准后自动执行**：同一回合接着做；方案固定在系统提示里，压缩上下文也不会丢，结束前逐条核对验收标准

提示符前显示 `[规划]` 表示正在规划模式。方案存在任务临时目录的 `approved_plan.md`，`/plan show` 可以再看。

## MCP（接外部工具）

agent_in 可以作为 MCP 客户端，把外部 MCP 服务器提供的工具接进来（例如公司邮箱、内部系统）。只用标准库，支持两种连接方式：

```json
"mcp": {"servers": {
  "mail": {"command": "python", "args": ["${AGENT_HOME}/mcp_servers/mail_mock.py"],
           "enabled": false, "auto_approve": ["list_*", "read_*", "search_*"]},
  "corp": {"url": "http://内网地址/mcp", "headers": {"Authorization": "Bearer 令牌"}, "timeout": 60}
}}
```

- **本地进程**用 `command` + `args`（`python` 会换成运行 agent 的那个解释器，`${AGENT_HOME}` 是程序目录）；**HTTP** 用 `url` + `headers`
- `enabled: true` 的服务器启动时自动连接，其余用 `/mcp on 名称`。只有连上的服务器，工具才会发给模型（工具名 `mcp__服务器__工具`）
- **只读才直接执行**：服务器标了只读（readOnlyHint）或名字匹配 `auto_approve` 的工具直接执行；其余（发邮件、改数据）每次都要你确认，不分 SAFE_MODE，单次任务里一律拒绝；规划模式只给只读工具
- 可选 `tools: ["list_*", ...]` 只接其中一部分工具，避免工具太多

**模拟邮箱**：`mcp_servers/mail_mock.py` 是一个模拟的邮箱 MCP 服务器（几封银行办公场景的示例邮件，可列出、读、搜、起草、发送），拿到真实接口前用它调通流程；示例配置里已有 `mail` 条目，`/mcp on mail` 即可。也能用 `--http 端口` 以 HTTP 方式运行，模拟内网服务地址。邮件类任务的做法见 `skills/邮件.md`。

## 上下文与长任务

- **只追加，到线才压缩**：没到阈值时完整历史原样发送，请求前缀稳定，接口的前缀缓存能命中
- **压缩**：估算占用达到「输入预算 × 压缩比例」时做一次结构化摘要（目标、约束、已完成、踩过的坑、当前状态、下一步、关键事实），保留最近一段原文；你当前的请求原文固定在摘要后面。摘要优先在原窗口末尾追加指令来做，窗口放不下时改用节选，摘要模型不可用时用程序兜底
- **估算**：以上一次接口返回的真实 token 数为锚点，只估算之后新增的消息，并按真实值校准
- **超限恢复**：接口报上下文超长时，压缩后重试本轮，并从报错里记下真实上限
- **停机**：同一调用得到同一结果 10 次、连续 5 次工具错误、30 轮没有产出也没有待办推进、达到最大轮数时停下，留下交接摘要；输入 `/continue` 接着做

按接口分两档预算，自动选择：名字以 `office` 开头或 `"kind": "qwen"` 的用 Qwen 档，其余用 DeepSeek 档。

| | Qwen 档 | DeepSeek 档 |
|---|---|---|
| 上下文窗口 | 128K | 196K |
| 单次输出上限 | 32K | 16K |
| 最大工具轮次 | 200 | 300 |
| 压缩比例 | 0.70 | 0.75 |
| 回传思考链 | 是，当前回合最多 12000 字 | 否 |

思考强度 `low` / `medium` / `xhigh` 用 `/model <接口> <强度>` 切换，默认 `low`。`xhigh` 思考更长、更慢，4.0 起不会再因此撑爆上下文。

---

## 配置参考

### 顶层字段

| 字段 | 默认 | 说明 |
|------|------|------|
| `provider` | `default` | 启动时用哪个接口 |
| `providers` | | 接口表，见下 |
| `reasoning_effort` | `low` | 思考强度 |
| `safe_mode` | `true` | 危险操作先确认 |
| `auto_summarize` | `true` | 允许自动压缩上下文 |
| `max_retries` | `3` | 连接失败重试次数（指数退避） |
| `rate_limit` | `0` | 同一模型两次请求的最小间隔秒数 |
| `task_temp_ttl_days` | `7` | 临时目录多少天不用就清理 |
| `web` | | 网页搜索设置：`search_engine`（`auto` / `bing` / `brave` / `tavily` / `searxng`）、`brave_api_key`、`tavily_api_key`、`searxng_url` |

### 接口字段（`providers.<名字>`）

| 字段 | 说明 |
|------|------|
| `base_url`、`api_key`、`model` | 必填 |
| `kind` | 写 `qwen` 套用 Qwen 档预算 |
| `request` | 原样并入请求体，例如 OpenRouter 的 `reasoning`、`provider` |
| `context_limit`、`max_tokens`、`max_tool_iterations` | 覆盖档位里的窗口、单次输出、最大轮次 |
| `compact_ratio`、`keep_recent_tokens` | 覆盖压缩阈值比例、压缩后保留的原文量 |
| `keep_turn_reasoning`、`keep_reasoning_chars` | 是否回传当前回合思考、回传的字符预算 |

### 环境变量

除了[界面](#界面)一节的开关，还有：

| 变量 | 作用 |
|------|------|
| `AGENT_PROVIDER`、`CONTEXT_LIMIT`、`MAX_TOKENS`、`SAFE_MODE` | 对应配置项，优先级低于 `agent_config.json` |
| `STREAM_STALL_SEC` | 模型流多少秒没有任何数据算卡住，默认 180 |
| `AGENT_EDGE` | Edge（或 Chromium 系浏览器）的路径，找不到系统 Edge 时用 |
| `AGENT_IN_HOME`、`AGENT_IN_PYTHON` | 由 `install.ps1` 设置；建站脚手架的 `start.bat` 也会用它们找 vendor 和 Python |
| `LOG_LEVEL` | 日志级别 |

优先级：命令行 > `agent_config.json` > 环境变量 > 内置默认。

---

## 技能与离线依赖

技能是文件，不是新工具，放在 `skills/`：

- **流程技能**（`*.md`）：Excel、Word、PPT、PDF、网页（查资料、读网页、抓数据）、周报、翻译、数据拆分入库、数据管理系统、网页验收。模型按需用 `read_file` 读取；你可以用 `/read-skill 名称` 查看（旧名如 `读xlsx`、`excel` 也认）
- **脚本技能**（`skills/<名字>/`）：由你用 `/use 名称 [参数]` 执行，首次执行前做静态扫描并请你确认
- **建站脚手架**：`skills/templates/webapp/`（Vue 3 + ECharts 前端，不需要构建；后端两份接口相同：FastAPI 版 `app.py`，和只用标准库的 `server.py`，`start.bat` 按本机能不能加载 FastAPI 自动选）

办公和建站用到的第三方包都在 `vendor/`（openpyxl、pandas、python-docx、python-pptx、pypdf、FastAPI、Vue、ECharts 等，清单见 `vendor/README.md`），运行时自动加入 `PYTHONPATH`。程序会拒绝 `pip install`、`conda install`、`npm install`。

---

## 安全

agent_in 是个人工具，安全措施够日常使用，不是沙箱：

- `SAFE_MODE` 默认开：危险 shell 命令、写出工作目录、多处替换，执行前请你确认；不交互的单次任务里一律拒绝
- 覆盖工作目录里的文件不逐次确认，覆盖前自动备份到任务临时目录的 `backups/`（每个文件留最近 5 份），结果里写明原行数和新行数
- 规则在 `rules/dangerous_shell.json` 与 `rules/sensitive_paths.json`，可自行增减
- 中高风险操作的审批结果（放行、确认、拒绝、阻断）按月写入 `logs/audit_*.jsonl`
- **局限**：`python` 工具，以及 shell 里运行的 Python 脚本，不经过路径守卫。处理重要文件前请自行备份，或让模型先复制一份再改

---

## 更新

### 版本规则

版本号是 `主版本.次版本.修订号`，每个主版本有一个代号。

- **4.x.y（y > 0）**：都属于「潮汐」，修 bug 和小改动，以**增量补丁**发布
- **4.x.0**：新功能
- **5.0.0**：下一个大版本，换代号；跨主版本请整包重装

### 打补丁

补丁包形如 `agent_in-4.0.1.patch.zip`，只装改动到的文件和一份清单。

1. 关掉正在运行的 agent
2. 把补丁包放进程序目录下的 `updates\`（没有就新建）。跳过的版本一起放进去即可，会按顺序接着打
3. 执行：

```powershell
python update.py
```

脚本列出能接上当前版本的补丁和每个补丁的说明，确认后依次应用。其他用法：

```powershell
python update.py agent_in-4.0.1.patch.zip   # 直接指定补丁包
python update.py --check                    # 只检查，不改文件
python update.py --rollback                 # 撤销最近一次更新，可连续撤销
python update.py --history                  # 已打过的补丁
```

`update.py` 的保证：

- 当前版本必须对得上补丁的起点，补丁内每个文件的校验值必须对得上，否则一个文件都不动
- 你本地改过的文件不会被默默覆盖：脚本会列出来，确认要覆盖再加 `--force`
- 动手前把要改、要删的文件备份到 `backups\`；任何一步失败自动回滚
- 永远不碰你的数据：`agent_config.json`、`sessions\`、`logs\`、`memory\`、`usage\`、`temp\`
- 只用标准库，不依赖程序本身；程序坏了也能用它修

从 3.x 升级到 4.0：整包替换程序文件，保留上面这些数据文件和目录即可。

---

## 目录结构

```text
agent_in/
├── agent.py            入口：交互 / 单次任务
├── loop.py             Agent 循环：请求模型 → 执行工具 → 回填结果
├── context.py          上下文：估算、思考回传、压缩
├── llm.py              OpenAI 兼容客户端：流式、工具调用、思考、错误分类
├── tools.py            14 个工具，规划模式另有 propose_plan
├── web.py              读网页、搜索、Edge 渲染
├── web_preview.py      preview_page 用的固定验收脚本（标准库驱动 Edge 的 DevTools 协议）
├── envcheck.py         启动自检：vendor 与 Python 版本、Edge、node
├── mcp_client.py       MCP 客户端（stdio / HTTP），把外部工具接成 agent 工具
├── mcp_servers/        模拟邮箱 MCP 服务器（mail_mock.py）
├── ui.py               终端界面
├── commands.py         斜杠命令
├── update.py           增量更新
├── install.ps1         可选：注册 agent_tide 命令
├── excel/              WPS 表格保护、排版、离线重算与验收样例
├── version.py          版本号
├── config.py  providers.py  session.py  memory_manager.py  telemetry.py  todo.py  taskdir.py …
├── tool_guard.py  approval.py  audit.py  rules/        审批、审计与规则
├── skills/             流程技能、脚本技能、建站脚手架
├── vendor/             离线第三方包
├── chat_3.8.py         最早的独立对话客户端，agent_in 由它拆出
└── agent_config.example.json
```

运行时生成、不进版本库的目录：`logs/`、`sessions/`、`usage/`、`memory/`、`temp/`、`backups/`、`updates/`、`bin/`。

---

## 常见问题

**Qwen 开 xhigh 以前经常卡住或中途断掉？**
原因是当前回合的思考链全部回传、又没有计入估算，几轮就超出窗口，并被误报成"无法连接模型"。4.0 已经修掉。仍然嫌慢，可以 `/model <接口> medium`。

**终端里出现方框或乱码？**
传统控制台的字体缺少这些符号。设置 `$env:AGENT_UI="plain"`，或者改用 Windows Terminal。

**表格或边框对不齐？**
不同终端对"宽度不定"字符的处理不同，试试 `$env:AGENT_AMBIGUOUS_WIDE="0"` 或 `"1"`。

**提示"无法连接模型"？**
4.0 起只在网络层失败时出现（DNS、代理、TLS、接口地址不通）。鉴权、模型名、额度等问题会直接给出状态码和原因。

**读 xlsx / docx 时报 DLL 加载失败或导入失败？**
`vendor/` 的原生扩展只适配 Python 3.14，请用 3.14 启动 `agent.py`。启动时会自检：版本不一致会在横幅下提示，并告诉模型哪些包用不了（读 docx/pptx、FastAPI、pandas 等），让它改用标准库方案，不去折腾环境。`preview_page` 和 `web_fetch render=true` 只需要系统里有 Edge，跟 Python 版本无关。

**输入 agent_tide 提示找不到命令？**
要在运行 `install.ps1` **之后新开**的 PowerShell 窗口里用；Windows Terminal 里新开标签页仍找不到时，把整个终端关掉再开。

**web_search 总是查不到？**
没配置搜索 API 时只能用 Bing 网页结果，脚本访问时常不稳定。配置 Brave / Tavily / SearXNG 其中一个（见[网页](#网页)），或者直接把网址告诉它用 `web_fetch` 读。

**任务停下来说"连续 N 轮无产出"？**
这是防空转的保护。看一眼交接摘要，没问题就输入 `/continue` 接着做。

---

## 许可

源码采用 [MIT License](LICENSE)。`vendor/` 中的第三方包保留各自的上游许可证。
