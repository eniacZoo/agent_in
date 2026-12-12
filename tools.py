#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools.py — Agent 工具定义与执行

文件/检索：read_file, write_file, edit_file, view_image, glob, grep
执行：shell（慢命令自动转后台）, python（内联代码，脚本留到任务结束）, preview_page（Edge 截图）, job（后台任务）
协作：todo_write（任务清单）, ask_user（选择题式提问）
零依赖，跨平台（Windows / Linux / macOS）
"""
import atexit
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import locale
import fnmatch
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logger
import skill_manager
import vision
import tool_guard
import approval
import audit
import taskdir
import todo as todo_mod


def _parent_of(pid):
    """返回 pid 的父进程。查不到则为 0。"""
    if sys.platform != "win32":
        if pid == os.getpid():
            try:
                return os.getppid()
            except OSError:
                return 0
        return 0
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        ntdll = ctypes.windll.ntdll
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        class PROCESS_BASIC_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("Reserved1", ctypes.c_void_p),
                ("PebBaseAddress", ctypes.c_void_p),
                ("Reserved2", ctypes.c_void_p * 2),
                ("UniqueProcessId", ctypes.c_void_p),
                ("InheritedFromUniqueProcessId", ctypes.c_void_p),
            ]

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return 0
        info = PROCESS_BASIC_INFORMATION()
        status = ntdll.NtQueryInformationProcess(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info), None
        )
        kernel32.CloseHandle(handle)
        if status != 0:
            return 0
        return int(info.InheritedFromUniqueProcessId or 0)
    except Exception:
        return 0


def _protected_pids():
    """本进程以及启动它的父链。这些 PID 不能被 shell 停掉。"""
    found = []
    pid = os.getpid()
    for _ in range(8):
        if not pid or pid in found:
            break
        found.append(pid)
        parent = _parent_of(pid)
        if parent == pid:
            break
        pid = parent
    return found


_KILL_VERB = re.compile(r"(?i)\b(stop-process|taskkill|spps|kill)\b")
_EXPLICIT_PID = re.compile(
    r"(?i)(?:(?:^|[\s;(])(?:-id|/pid)\s*[:=]?\s*|\.id\s+-eq\s+|processid\s+-eq\s+)(\d+)"
)
_IMAGE_KILL = re.compile(
    r"(?i)(?:/im\s+| -name\s+)['\"]?(python|py)(?:\.exe)?\b"
)
_GET_PYTHON = re.compile(r"(?i)\bget-process\s+(?:-name\s+)?['\"]?(python|py)(?:\.exe)?\b")


def _self_kill_error(command):
    """命令会结束本程序或它的父进程时返回错误文案，否则 None。"""
    if not command or not _KILL_VERB.search(command):
        return None
    protected = _protected_pids()
    protected_set = set(protected)
    targeted = []
    for match in _EXPLICIT_PID.finditer(command):
        pid = int(match.group(1))
        if pid not in targeted:
            targeted.append(pid)
    hit = [pid for pid in targeted if pid in protected_set]
    broad = bool(_IMAGE_KILL.search(command))
    if _GET_PYTHON.search(command) and _KILL_VERB.search(command):
        if not targeted or hit:
            broad = True
    if not hit and not broad:
        return None
    me = protected[0] if protected else os.getpid()
    return (
        "Error: 这条命令会结束本程序（PID {}）或启动它的父进程，没有执行。"
        "停服务时只结束 netstat 里 LISTENING 对应的那个 PID，"
        "不要按名字结束 python/py，也不要把本进程的 PID 放进 Stop-Process / taskkill。"
    ).format(me)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
WORK_DIR = os.environ.get("WORK_DIR", os.getcwd())
SAFE_MODE = False  # 由 agent 入口赋值（v6.0 陷阱 E）
SHELL_TIMEOUT = 60  # 默认 shell 超时
MAX_READ_LINES = 500  # read_file 最大行数
MAX_OUTPUT_CHARS = 10_000  # shell 输出上限（超出：保留首尾，全文落盘）
AUTO_BG_SEC = 15  # 前台命令超过这么久自动转后台（不杀进程）
SESSION_ID = ""   # 当前会话 id；execute() 每次刷新，决定 task_temp() 目录
JOBS = {}         # 后台任务注册表 job_id -> dict
_job_seq = 0
OFFICE_MAX_COLS = 80
OFFICE_SUMMARY_MAX = 10000
GLOB_MAX = 200
GREP_PER_FILE = 20
GREP_MAX = 100
_SKIP_DIRS = frozenset({"vendor", ".git", "__pycache__", "node_modules"})
_PY_SCRIPT = re.compile(
    r'(?i)(?:python(?:w)?(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?'
    r'["\']?(?:\s+-[^\s"\']+)*\s+["\']?([^\s"\']+\.py)'
)
_MAX_COL_RANGE = re.compile(r"range\s*\(")
_MAX_COL_CAP = re.compile(
    r"min\s*\(\s*(?:[^,]+max_column[^,]*,\s*(\d+)|(\d+)\s*,[^)]*max_column)",
    re.I,
)
_ITER_ROWS_BARE = re.compile(r"iter_rows\s*\(\s*\)")


def ensure_temp_dir(work_dir=None):
    """保证 {work_dir}/temp 存在，返回绝对路径。"""
    wd = os.path.abspath(work_dir or WORK_DIR)
    d = os.path.join(wd, "temp")
    os.makedirs(d, exist_ok=True)
    return d


def task_temp(create=True):
    """当前会话的任务临时目录 {work_dir}/temp/tasks/<session_id>/（P4）。"""
    ensure_temp_dir(WORK_DIR)
    return taskdir.task_dir(WORK_DIR, SESSION_ID or "default", create=create)


# ---------------------------------------------------------------------------
# OpenAI Function Calling Schema
# ---------------------------------------------------------------------------
BASE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file. Text files return numbered lines. xlsx/docx/pptx/pdf return a bounded structure summary, not raw bytes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path (absolute, or relative to working directory)",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "First line to read (1-based, inclusive). Optional.",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Last line to read (1-based, inclusive). Optional.",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a file, or replace an existing one (the old version is backed up first). Parent directories are created automatically. Write a whole file in ONE call when it fits (up to ~600 lines / 25K chars). Only for a bigger file: write the first part, then add each next part with mode=\"append\". Replacing a file you already wrote earlier in this turn is refused unless you pass mode=\"overwrite\" explicitly (this catches a forgotten mode=append). .py/.json/.js files are syntax-checked after writing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path (absolute, or relative to working directory)",
                    },
                    "content": {
                        "type": "string",
                        "description": "Content to write",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["overwrite", "append"],
                        "description": "Omit for a new file. append adds content to the end (creates the file if missing). overwrite replaces the whole file; pass it explicitly to replace a file you wrote earlier in this turn.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Exact-text replacement in a file. old_text must match exactly once (including whitespace) unless replace_all=true; if it matches several places, add surrounding context to make it unique. To change several places in one file, pass edits[] in ONE call (all edits are validated first, then applied together). Returns a short diff.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path",
                    },
                    "old_text": {
                        "type": "string",
                        "description": "Exact text to find (single edit)",
                    },
                    "new_text": {
                        "type": "string",
                        "description": "Replacement text (single edit)",
                    },
                    "replace_all": {
                        "type": "boolean",
                        "description": "Replace every occurrence of old_text (default false: must be unique).",
                    },
                    "edits": {
                        "type": "array",
                        "description": "Several edits applied to the same file in order, instead of old_text/new_text.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string"},
                                "new_text": {"type": "string"},
                                "replace_all": {"type": "boolean"},
                            },
                            "required": ["old_text", "new_text"],
                        },
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Execute a shell command and return its output. Use for: running scripts, listing files, git, starting servers. On Windows the shell is PowerShell: separate commands with ';', not '&&' or '&'. A command still running after ~15s is moved to the background (it is NOT killed): you get a job id, then use the job tool to read output or kill it. Start servers/watchers with background=true. For short Python snippets prefer the python tool (no quoting problems).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Seconds to wait in the foreground before it moves to background (default 15, max 300). Use when you expect a slow command.",
                    },
                    "background": {
                        "type": "boolean",
                        "description": "Start in the background immediately and return a job id (servers, long builds).",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "view_image",
            "description": (
                "Load an image file so you can visually analyze it. "
                "Use when the user asks to look at, describe, OCR, read text from, "
                "or analyze an image (screenshot, diagram, chart, photo). "
                "Supported formats: png, jpg, jpeg, gif, webp, bmp. Max 10MB per image."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Image file path (absolute, or relative to working directory)",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "glob",
            "description": "List files under the working directory matching a glob pattern (e.g. *.xlsx, **/*.py). Does not leave the work dir.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern (required)",
                    },
                    "path": {
                        "type": "string",
                        "description": "Directory to search (default: working directory)",
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search file contents under the working directory. pattern is a regex; invalid regex is treated as a literal. path may be a directory or a single file. Without glob every text file is searched (temp/ is skipped unless you point path into it).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Regex or literal to search for",
                    },
                    "glob": {
                        "type": "string",
                        "description": "Optional file filter such as *.js or *.{py,html}. Default: all text files.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Directory or single file to search (default: working directory)",
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "python",
            "description": "Run Python directly (no shell quoting). Uses the current interpreter with vendor packages (openpyxl, pandas, docx, pptx...). Pass code for a new snippet; it is saved in this session's run/ directory. To fix and re-run it, edit_file that script and call python again with script=<its path> instead of pasting the whole code again. Print what you need to see; keep output small (summaries, not whole tables). Use save_as only for a script the user wants to keep.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python source code (for a new snippet)"},
                    "script": {
                        "type": "string",
                        "description": "Run an existing .py file instead of code, e.g. the run/ script from an earlier call after you edited it.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Seconds to wait in the foreground before it moves to background (default 15, max 300).",
                    },
                    "save_as": {
                        "type": "string",
                        "description": "Optional path to keep the script at (relative to working directory).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "preview_page",
            "description": "Check a page you built: open it in the system Edge browser (headless, no Playwright needed), wait until it has loaded and charts have drawn, optionally run interaction steps, then screenshot at 1440x900 and 390x844. Returns title, visible text, console errors, failed network requests, native dialogs (alert/confirm/prompt are auto-accepted) and each step's result; screenshots are attached for vision models. A static .html file can be given as a path (no server needed); for apps with a backend, start the server first and pass http://127.0.0.1:<port>/ (hash routes like /#/view work). Do not write your own Playwright/CDP/screenshot script or install a browser. If Edge is missing or the page does not open, report the reason and stop.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "http(s) URL such as http://127.0.0.1:8000/, or a local .html path relative to the working directory",
                    },
                    "actions": {
                        "type": "array",
                        "description": (
                            "Optional steps run on the desktop page before its screenshot, in order. Each item is one of: "
                            "{\"click\": selector}, {\"fill\": selector, \"value\": text}, {\"press\": key, \"selector\": optional}, "
                            "{\"select\": selector, \"value\": option}, {\"check\": selector}, {\"hover\": selector}, {\"wait\": ms}, "
                            "{\"wait_for\": selector}, {\"scroll\": \"bottom\"|\"top\"|pixels}, "
                            "{\"drag\": source_selector, \"to\": target_selector} (HTML5 drag-and-drop or mouse-drag libraries), "
                            "{\"eval\": \"JS expression\"} (returns its value, e.g. a count or text to verify). "
                            "Any step may add \"prompt\": text to answer a window.prompt() it triggers. Selectors are CSS (first visible match) or text=..., "
                            "e.g. [{\"fill\": \"#name\", \"value\": \"张三\"}, {\"click\": \"text=保存\"}, {\"wait_for\": \".toast\"}, "
                            "{\"drag\": \".card\", \"to\": \".zone\"}, {\"eval\": \"document.querySelectorAll('.row').length\"}]. "
                            "The page already waits for network idle plus 800 ms; for long animations put {\"wait\": 2000} first."
                        ),
                        "items": {"type": "object"},
                    },
                    # 不再提供 wait_ms：OpenRouter 上的 Qwen（wafer）把「整数参数后面跟数组参数」解析坏，
                    # 模型先写 wait_ms 再写 actions 时 actions 整个丢掉。等待改用 actions 里的 {"wait": ms}；
                    # 传了 wait_ms 照样认（旧会话、别的模型）。
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Read a web page (http/https GET) and return its readable text: title, headings, paragraphs, lists, table rows, and numbered links [n]. Use this instead of writing urllib/requests/curl scripts. Long pages are cut; the full text is saved to a file you can read_file in parts. Set render=true when the page builds its content with JavaScript (the result is almost empty without it); it uses the system Edge. Files (pdf/xlsx/docx/zip/images) are downloaded to the task folder and the path is returned: then use read_file or view_image. No login, no POST.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// or https:// address"},
                    "render": {"type": "boolean", "description": "Run the page's JavaScript in headless Edge before reading (slower, ~5-15s)."},
                    "max_chars": {"type": "integer", "description": "How much text to return (default 12000, max 16000). The rest stays in the saved file."},
                    "save_as": {"type": "string", "description": "Save the raw response (page or file) to this path in the working directory."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web and return the top results (title, URL, snippet). Then open the relevant ones with web_fetch; do not answer from snippets alone. Needs internet access: on an offline intranet it fails quickly, so ask the user for the URL instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search words. Add site:example.com to limit to one site."},
                    "count": {"type": "integer", "description": "Number of results (default 8, max 15)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "job",
            "description": "Manage background jobs started by shell/python. action=output returns the NEW output since the last check (wait_sec lets you wait for it to finish); action=kill stops the job and its child processes; action=list shows all jobs; action=port shows which process listens on a TCP port, and with kill=true stops it (use before restarting a server, so an old process does not keep answering).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["output", "kill", "list", "port"]},
                    "job_id": {"type": "string", "description": "e.g. j1 (for output / kill)"},
                    "wait_sec": {"type": "integer", "description": "For output: wait up to this many seconds (max 120) for the job to finish."},
                    "port": {"type": "integer", "description": "For port: the TCP port, e.g. 8321."},
                    "kill": {"type": "boolean", "description": "For port: stop the listening process(es) and their children."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "todo_write",
            "description": "Keep a task checklist for multi-step work (3+ steps). Persisted across context compaction and session resume. Default merge=true: send only the items that changed (id + status), or new items. Keep exactly one item in_progress. Mark an item completed right after it is really done (verified). Optional plan: the agreed plan text, saved as plan.md.",
            "parameters": {
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "content": {"type": "string"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "cancelled"]},
                            },
                            "required": ["id"],
                        },
                    },
                    "merge": {"type": "boolean", "description": "true (default): merge by id; false: replace the whole list."},
                    "plan": {"type": "string", "description": "Optional: the confirmed plan text to save as plan.md."},
                },
                "required": ["todos"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "Ask the user multiple-choice questions when a decision is genuinely theirs (scope, tech choice, destructive action). Put your recommended option FIRST and mark it '(Recommended)'. First show your plan or findings in normal text, then ask. Do not ask what you can decide from the request or by looking at the files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "prompt": {"type": "string"},
                                "options": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                                        "required": ["label"],
                                    },
                                },
                                "allow_multiple": {"type": "boolean"},
                            },
                            "required": ["prompt", "options"],
                        },
                    },
                },
                "required": ["questions"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# 规划模式（/plan）：只读摸底 → 追问 → propose_plan，用户批准后切回执行模式
# ---------------------------------------------------------------------------
PLAN_MODE = False
APPROVED_PLAN_NAME = "approved_plan.md"
PLAN_BLOCKED = frozenset({"write_file", "edit_file"})   # 规划模式里只能写到 task_temp

PROPOSE_PLAN_TOOL = {
    "type": "function",
    "function": {
        "name": "propose_plan",
        "description": (
            "Plan mode only. Submit the plan for the user's approval after you have explored (read-only) and asked "
            "the questions that change the result. Write it in Chinese markdown: 目标; 关键决定 (include the user's "
            "answers, data rules, parameters); 步骤 (numbered, each with how you will verify it); 交付物与验收标准. "
            "If the user approves, write/edit tools unlock and you continue executing in the same turn; if the user "
            "gives feedback, revise and submit again."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan": {"type": "string", "description": "The full plan in markdown."},
            },
            "required": ["plan"],
        },
    },
}


def approved_plan_path(work_dir=None, session_id=None):
    return os.path.join(taskdir.task_dir(work_dir or WORK_DIR, session_id or SESSION_ID or "default"),
                        APPROVED_PLAN_NAME)


def read_approved_plan(work_dir=None, session_id=None):
    try:
        with open(approved_plan_path(work_dir, session_id), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def active_tools():
    """这一轮发给模型的工具表：规划模式去掉写文件、加上 propose_plan；接上的 MCP 工具追加在后面。"""
    if PLAN_MODE:
        base = [t for t in BASE_TOOLS if t["function"]["name"] not in PLAN_BLOCKED] + [PROPOSE_PLAN_TOOL]
    else:
        base = list(BASE_TOOLS)
    try:
        import mcp_client
        base += mcp_client.tool_schemas(plan_mode=PLAN_MODE)
    except Exception:
        pass
    return base


def _plan_mode_block(tool_name, args):
    """规划模式下拦住写操作。返回给模型的说明，或 None。"""
    if not PLAN_MODE:
        return None
    if tool_name in PLAN_BLOCKED:
        p = _resolve_path(args.get("path", "")) if args.get("path") else None
        if p is not None and tool_guard.is_under_temp(str(p), WORK_DIR):
            return None
        return ("Error: 现在是规划模式（只读）。先摸清情况、把疑点问清楚，再用 propose_plan 提交方案；"
                "用户批准后才能写文件。草稿和笔记可以写到 task_temp。")
    if tool_name == "propose_plan":
        return None
    return None


def _exec_propose_plan(args, input_fn):
    global PLAN_MODE
    plan = str(args.get("plan") or "").strip()
    if not plan:
        return "Error: plan 不能为空，写清目标、关键决定、步骤（每步怎么验证）、交付物与验收标准"
    if not PLAN_MODE:
        return "Error: 现在不在规划模式，直接按任务执行即可"
    print("\n  ── 方案 ──")
    for ln in plan.splitlines():
        print("  " + ln)
    print("  ──────────")
    if input_fn is None:
        return ("Error: 当前是非交互模式，没法当场批准。把方案写进最终回复，等用户下一条消息。")
    print("    1. 批准，开始执行")
    print("    2. 提修改意见")
    print("    3. 先不做，退出规划模式")
    try:
        raw = str(input_fn("  请选择（序号）: ") or "").strip()
    except (EOFError, KeyboardInterrupt):
        raw = "3"
    if raw in ("1", "批准", "y", "yes", "ok"):
        path = approved_plan_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write(plan + "\n")
        PLAN_MODE = False
        return ("用户已批准方案，已切换到执行模式：写文件、改文件已放开。方案存在 {}，已固定在系统提示里。"
                "现在按方案逐步执行，每步按方案里写的办法验证；结束前把「交付物与验收标准」逐条核对一遍，"
                "做不到的如实说明。").format(path)
    if raw in ("3", "取消", "退出"):
        PLAN_MODE = False
        return "用户不做了，已退出规划模式。不要执行方案，简短回复用户即可。"
    if raw == "2" or not raw:
        try:
            raw = str(input_fn("  修改意见: ") or "").strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
    return ("用户没有批准，修改意见：{}\n按意见改方案（需要时再用 ask_user 问清楚），然后再用 propose_plan 提交。"
            .format(raw or "（没写具体意见，请把方案说得更具体、更短）"))


def _load_tools():
    """构建 TOOLS 列表 = 固定基础工具（技能不注册为 function）。"""
    return list(BASE_TOOLS)


# 初始加载（agent 启动时调用 reload_tools 刷新）
TOOLS = _load_tools()


def reload_tools():
    """刷新 TOOLS。v7.0 起技能不再进入工具表，结果仍是 BASE_TOOLS。"""
    global TOOLS
    TOOLS = _load_tools()


# ---------------------------------------------------------------------------
# 多模态：待发送图片缓冲（v3.0）
# ---------------------------------------------------------------------------
# view_image 执行后，data_url 暂存于此，由 agent 在下一轮 LLM 调用时取出并清空。
PENDING_IMAGES = []
LAST_VERDICT = "allow"  # 最近一次工具审批：allow / confirmed / rejected / blocked


def drain_pending_images():
    """取出并清空所有待发送图片（agent 每轮 LLM 调用前调用）。"""
    imgs = list(PENDING_IMAGES)
    PENDING_IMAGES.clear()
    return imgs


# ---------------------------------------------------------------------------
# Shell 检测（跨平台）
# ---------------------------------------------------------------------------
def _detect_shell():
    """
    返回 (shell_cmd_prefix: list[str], is_windows: bool)
    例：Linux → ["bash", "-c"], Windows → ["powershell", "-NoProfile", "-Command"]
    """
    if sys.platform == "win32":
        # 优先 pwsh (PowerShell 7)，其次 powershell (5.x)，最后 cmd
        if shutil.which("pwsh"):
            return ["pwsh", "-NoProfile", "-Command"]
        elif shutil.which("powershell"):
            return ["powershell", "-NoProfile", "-Command"]
        else:
            return ["cmd", "/c"]
    else:
        if shutil.which("bash"):
            return ["bash", "-c"]
        elif shutil.which("sh"):
            return ["sh", "-c"]
        else:
            return ["/bin/sh", "-c"]


def shell_name():
    """返回当前 shell 可执行名，用于写进 system prompt。"""
    return _detect_shell()[0]


# ---------------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------------
def _resolve_path(path):
    """将相对路径解析为绝对路径（相对于 WORK_DIR）。"""
    p = Path(path)
    if not p.is_absolute():
        p = Path(WORK_DIR) / p
    return p.resolve()


# ---------------------------------------------------------------------------
# 工具执行
# ---------------------------------------------------------------------------
def execute(tool_name, args, confirm_fn=None, input_fn=None, session_id=None):
    """
    执行工具，返回结果字符串（喂回给 LLM）。
    confirm_fn: 确认函数 (prompt: str) -> bool，用于安全审批。
    input_fn:   输入函数 () -> str，用于强确认键入 token。
    session_id: 审计"谁"；非交互/未知 → "-"。
    """
    t0 = time.time()
    global LAST_VERDICT, SESSION_ID
    LAST_VERDICT = "allow"
    if session_id:
        SESSION_ID = str(session_id)
    ensure_temp_dir(WORK_DIR)
    try:
        taskdir.touch(task_temp())
    except OSError:
        pass
    if not isinstance(args, dict):
        args = {}
    logger.info("tool_call", {"name": tool_name, "args_keys": list(args.keys())})

    blocked = _plan_mode_block(tool_name, args) or _security_gate(tool_name, args, confirm_fn, input_fn, session_id)
    if blocked is not None:
        return blocked

    # ---- 分发（原 try/except 体）----
    try:
        if tool_name == "read_file":
            result = _exec_read_file(args)
        elif tool_name == "write_file":
            result = _exec_write_file(args)
        elif tool_name == "edit_file":
            result = _exec_edit_file(args)
        elif tool_name == "shell":
            result = _exec_shell(args)
        elif tool_name == "python":
            result = _exec_python(args)
        elif tool_name == "preview_page":
            result = _exec_preview_page(args)
        elif tool_name == "web_fetch":
            result = _exec_web_fetch(args)
        elif tool_name == "web_search":
            result = _exec_web_search(args)
        elif tool_name == "job":
            result = _exec_job(args)
        elif tool_name == "todo_write":
            result = _exec_todo_write(args)
        elif tool_name == "ask_user":
            result = _exec_ask_user(args, input_fn)
        elif tool_name == "view_image":
            result = _exec_view_image(args)
        elif tool_name == "glob":
            result = _exec_glob(args)
        elif tool_name == "grep":
            result = _exec_grep(args)
        elif tool_name == "propose_plan":
            result = _exec_propose_plan(args, input_fn)
        elif tool_name.startswith("mcp__"):
            import mcp_client
            result = mcp_client.call_tool(tool_name, args, confirm_fn=confirm_fn, plan_mode=PLAN_MODE)
        elif tool_name.startswith("skill_"):
            skill_name = tool_name[len("skill_"):]
            result = skill_manager.execute_skill(
                skill_name, args, session_id=session_id,
                confirm_fn=confirm_fn, input_fn=input_fn)
            logger.info("skill_executed", {"name": skill_name,
                                            "elapsed_ms": int((time.time() - t0) * 1000)})
        else:
            result = f"Error: Unknown tool '{tool_name}'"
    except Exception as e:
        result = f"Error: {type(e).__name__}: {e}"
        logger.warn("tool_error", {"name": tool_name, "error": str(e)[:200]})

    elapsed_ms = int((time.time() - t0) * 1000)
    output_size = len(result) if result else 0
    logger.info("tool_result", {"name": tool_name, "elapsed_ms": elapsed_ms,
                                "output_size": output_size})

    if tool_name != "job":
        note = running_jobs_note()
        if note:
            result = f"{result}\n{note}"
    return result


def _apply_verdict(verdict, tool_name, source, confirm_fn, input_fn, session_id):
    """审批网关。ALLOW 返回 None；拒绝返回给 LLM 的说明字符串。"""
    global LAST_VERDICT
    if verdict.get("action") == tool_guard.ACTION_ALLOW:
        LAST_VERDICT = "allow"
        return None
    ctx = {
        "session_id": session_id,
        "tool": tool_name,
        "source": source,
        "rule_id": ";".join(verdict.get("findings", [])),
    }
    decision = approval.resolve(verdict, confirm_fn, input_fn, ctx)
    LAST_VERDICT = decision.get("action") or "rejected"
    if not decision["approved"]:
        msg = "操作被拒绝（{}）：{}".format(decision["action"], decision["reason"])
        logger.warn("tool_blocked", {"name": tool_name, "reason": decision["reason"]})
        return msg
    return None


def _security_gate(tool_name, args, confirm_fn, input_fn, session_id):
    """路径/命令守卫 + 覆盖确认 + 多处替换确认。拒绝时返回字符串。"""
    if tool_name == "web_fetch" and args.get("save_as"):
        # 下载到指定路径等同写文件：出界、敏感路径、覆盖都按 write_file 审批
        return _security_gate("write_file", {"path": args.get("save_as"), "content": ""},
                              confirm_fn, input_fn, session_id)
    if tool_name in ("shell", "write_file", "edit_file"):
        guard_args = args
        if tool_name in ("write_file", "edit_file"):
            # 相对路径按 WORK_DIR 解析后再判定，避免相对 cwd 误判出界
            guard_args = dict(args)
            guard_args["path"] = str(_resolve_path(args.get("path", "")))
        verdict = tool_guard.assess_call(tool_name, guard_args, WORK_DIR, SAFE_MODE)
        source = {"shell": "shell", "write_file": "file_write",
                  "edit_file": "file_edit"}[tool_name]
        blocked = _apply_verdict(verdict, tool_name, source, confirm_fn, input_fn, session_id)
        if blocked is not None:
            return blocked

    if tool_name == "write_file":
        # 覆盖工作目录内的文件不再逐次确认（4.0.1）：写入前自动备份，结果里写明原行数 → 新行数，
        # 本回合刚写过的文件被整个替换还会先拦一次（见 _exec_write_file）。逐次确认挡不住误覆盖
        # （确认框里看不出是把 476 行换成了 120 行），却会让无人值守的长任务停在那里等。
        # 工作目录外的写入、覆盖仍由上面的 assess_call 走确认。
        path = _resolve_path(args.get("path", ""))
        if not _within_workdir(path) and not tool_guard.is_under_temp(str(path), WORK_DIR):
            blocked = _apply_verdict(
                tool_guard.assess_overwrite(str(path)),
                tool_name, "file_write", confirm_fn, input_fn, session_id)
            if blocked is not None:
                return blocked

    if tool_name == "edit_file":
        path = _resolve_path(args.get("path", ""))
        if tool_guard.is_under_temp(str(path), WORK_DIR):
            return None
        # 只有显式 replace_all 的"多处替换"才需要确认；默认要求唯一匹配，不唯一时在执行期报错
        if path.exists() and path.is_file():
            content, _enc = _read_text(path)
            worst = 0
            for old_text, _new, rall in _edit_specs(args):
                if rall and old_text:
                    worst = max(worst, content.count(old_text))
            if worst > 1:
                blocked = _apply_verdict(
                    tool_guard.assess_multi_replace(worst, str(path)),
                    tool_name, "file_edit", confirm_fn, input_fn, session_id)
                if blocked is not None:
                    return blocked

    return None


# ---------------------------------------------------------------------------
# view_image（v3.0 多模态）
# ---------------------------------------------------------------------------
def _exec_view_image(args):
    """
    加载图片，编码为 base64 data URL，存入 PENDING_IMAGES 供下一轮 LLM 使用。
    返回给 LLM 的确认文本。
    """
    path = args.get("path", "")
    resolved = _resolve_path(path)

    # H4: vision 能力降级（读 llm.CAPABILITY，函数内延迟 import 避免加载期耦合）
    try:
        import llm as _llm
        if _llm.CAPABILITY.get("vision") is False:
            logger.warn("view_image_degraded", {"path": str(resolved)})
            return (
                "当前模型不支持图像分析（已自动降级）。"
                "无法查看/描述该图片，请改用其他文本方式处理。"
            )
    except Exception:
        pass

    # 获取图片信息
    try:
        info = vision.image_info(str(resolved))
    except FileNotFoundError as e:
        msg = str(e)
        if "，" in str(path) or "，" in str(resolved):
            msg += "。路径含中文逗号，可能是「目录 + 文件名」而不是单个文件名。"
        return "Error: {}".format(msg)
    except ValueError as e:
        return "Error: {}".format(str(e))

    # 检查是否超过单请求上限
    if len(PENDING_IMAGES) >= vision.MAX_IMAGES_PER_REQUEST:
        return (
            "Error: 已达到单次请求图片上限 ({} 张)。"
            "请分析当前图片后再加载新图片。".format(vision.MAX_IMAGES_PER_REQUEST)
        )

    # 编码（超限时自动缩图）
    try:
        data_url, note = vision.encode_for_llm(str(resolved))
    except (FileNotFoundError, ValueError) as e:
        return "Error: {}".format(str(e))

    # 存入缓冲
    PENDING_IMAGES.append(data_url)
    logger.info(
        "image_loaded",
        {"name": info["name"], "size_kb": info["size_kb"], "pending": len(PENDING_IMAGES)},
    )

    extra = "（{}）".format(note) if note else ""
    return (
        "图片已加载: {} ({}KB, {}格式){}。"
        "我已看到这张图片，可以继续描述或分析。".format(
            info["name"], info["size_kb"], info["ext"].lstrip(".").upper(), extra
        )
    )


# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------
def _ensure_vendor():
    v = _vendor_dir()
    if v not in sys.path:
        sys.path.insert(0, v)


def _col_letter(n):
    s = ""
    n = int(n)
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s or "A"


def _xlsx_used_bounds(ws):
    cells = getattr(ws, "_cells", None) or {}
    max_r, max_c = 0, 0
    for key in cells:
        r, c = key[0], key[1]
        if r > max_r:
            max_r = r
        if c > max_c:
            max_c = c
    return max_r, max_c


_PLACEHOLDER_TEXT = frozenset({"-", "/", "—", "--", "无", "na", "n/a", "null", "none", "#n/a", "#div/0!",
                               "#value!", "#ref!", "?", "？", "待定", "不详"})
XLSX_FLAG_MAX_ROWS = 20000
_XLSX_ID_HEADER = re.compile(r"编号|编码|序列|代码|号$|号[（(]|ID|日期|时间|年份|年度|月份|date|time|year", re.I)


def _xlsx_norm(v):
    """单元格值归一：去空白和 Excel 文本数字前导的 '，能转数字就转成数字。"""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lstrip("'").strip()
    if not s:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return s


def _xlsx_value_flags(ws, used_r, used_c, limit=6):
    """找「某个值出现得特别多」的列：数值列里一个值占到 5% 以上（且至少 20 次、列里不同值多于 5 个），
    或文本占位符（-、/、#DIV/0!…）出现 5 次以上。返回最多 limit 条说明。"""
    if not used_r or used_r < 30 or not used_c:
        return []
    last = min(used_r, XLSX_FLAG_MAX_ROWS)
    headers = {}
    try:
        for c, v in enumerate(next(ws.iter_rows(min_row=1, max_row=1, max_col=used_c, values_only=True)), 1):
            if v not in (None, ""):
                headers[c] = str(v).strip().replace("\n", " ")[:16]
    except StopIteration:
        pass
    cols = [dict() for _ in range(used_c + 1)]
    for row in ws.iter_rows(min_row=2, max_row=last, max_col=used_c, values_only=True):
        for c, v in enumerate(row, 1):
            if isinstance(v, str) and v.startswith("="):
                continue
            n = _xlsx_norm(v)
            if n is None:
                continue
            cols[c][n] = cols[c].get(n, 0) + 1
    out = []
    for c in range(1, used_c + 1):
        counts = cols[c]
        filled = sum(counts.values())
        if filled < 30:
            continue
        head = headers.get(c, "")
        name = "{}列 {}".format(_col_letter(c), head).strip()
        numeric = sum(k for v, k in counts.items() if isinstance(v, float))
        if numeric >= filled * 0.8 and len(counts) > 5 and not _XLSX_ID_HEADER.search(head):
            val, k = max(((v, k) for v, k in counts.items() if isinstance(v, float)), key=lambda x: x[1])
            # 编号、日期一类的列（大整数或 8 位日期）同值多是同一批次，不算可疑
            id_like = val == int(val) and (abs(val) >= 1e7 or 19000101 <= val <= 21001231)
            if k >= 20 and k >= filled * 0.05 and not id_like:
                shown = int(val) if val == int(val) else round(val, 4)
                out.append((k / filled, "{}={} ×{}（{:.0%}）".format(name, shown, k, k / filled)))
        for v, k in counts.items():
            if isinstance(v, str) and v.lower() in _PLACEHOLDER_TEXT and k >= 5:
                out.append((k / filled, "{}=「{}」 ×{}".format(name, v, k)))
    out.sort(key=lambda x: -x[0])
    return [t for _, t in out[:limit]]


def _summarize_xlsx(path):
    _ensure_vendor()
    try:
        from excel.agent_xlsx import xl as openpyxl
    except ImportError:
        return "Error: openpyxl 不可用，无法读取 xlsx（请用 vendor，不要 pip）。"
    try:
        wb = openpyxl.load_workbook(str(path), data_only=False, read_only=False)
    except Exception as e:
        return f"Error: 无法打开 xlsx: {type(e).__name__}: {e}"
    try:
        lines = [f"xlsx: {path.name}", f"sheets: {', '.join(wb.sheetnames)}"]
        from excel.agent_xlsx import inspect_book, summary
        try:
            check = summary(inspect_book(path, limit=2))
            if check:
                lines.extend([check[:1800], "编辑时使用 agent_xlsx.open_edit 和 save_checked，详见 skills/xlsx.md。"])
        except Exception as exc:
            lines.append(f"未能检查公式缓存和复杂对象：{exc}。不可据此判定安全。")
        for ws in wb.worksheets:
            name = ws.title
            used_r, used_c_raw = _xlsx_used_bounds(ws)
            used_c = min(used_c_raw, OFFICE_MAX_COLS) if used_c_raw else 0
            merges = list(ws.merged_cells.ranges) if getattr(ws, "merged_cells", None) else []
            lines.append(
                f"sheet '{name}': used_rows={used_r} used_cols={used_c}"
                + (f" (occupied {used_c_raw}, capped {OFFICE_MAX_COLS})" if used_c_raw > OFFICE_MAX_COLS else "")
                + f" merges={len(merges)}"
            )
            if merges:
                lines.append("  merge ranges: " + ", ".join(str(x) for x in merges[:30]))
            header_n = min(8, used_r) if used_r else 0
            shown = 0
            for r in range(1, header_n + 1):
                cells = []
                for c in range(1, (used_c or 0) + 1):
                    val = ws.cell(r, c).value
                    if val is None or val == "":
                        continue
                    cells.append(f"{_col_letter(c)}{r}={val}")
                if cells:
                    lines.append("  " + "; ".join(cells)[:400])
                    shown += 1
                if shown >= 15:
                    break
            flags = _xlsx_value_flags(ws, used_r, used_c)
            if flags:
                lines.append("  高频值（可能是默认值或填充值，汇总统计前先核实）：" + "；".join(flags))
        lines.append("不要用 max_column 扫全表，本摘要列已封顶。")
        text = "\n".join(lines)
        if len(text) > OFFICE_SUMMARY_MAX:
            text = text[:OFFICE_SUMMARY_MAX] + "\n…(truncated)"
        return text
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _summarize_docx(path):
    _ensure_vendor()
    try:
        from docx import Document
        doc = Document(str(path))
    except Exception as e:
        msg = f"Error: 无法打开 docx: {type(e).__name__}: {e}"
        if isinstance(e, (ImportError, OSError)):
            msg += _vendor_abi_hint()
        return msg
    paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()][:40]
    text = f"docx: {path.name}\nparagraphs: {len(doc.paragraphs)}\n" + "\n".join(paras)
    return text[:OFFICE_SUMMARY_MAX]


def _summarize_pptx(path):
    _ensure_vendor()
    try:
        from pptx import Presentation
        prs = Presentation(str(path))
    except Exception as e:
        msg = f"Error: 无法打开 pptx: {type(e).__name__}: {e}"
        if isinstance(e, (ImportError, OSError)):
            msg += _vendor_abi_hint()
        return msg
    total = len(prs.slides)
    lines = [f"pptx: {path.name}", f"slides: {total}"]
    for i, slide in enumerate(prs.slides, 1):
        bits = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                t = " ".join(shape.text_frame.text.split())
                if t:
                    bits.append(t[:160])
            elif getattr(shape, "has_table", False):
                rows = []
                for r in list(shape.table.rows)[:4]:
                    rows.append(" | ".join(" ".join(c.text.split())[:20] for c in r.cells))
                bits.append("[表] " + " / ".join(rows))
        title = bits[0] if bits else "(empty)"
        lines.append(f"  {i}. {title}")
        body = "；".join(bits[1:])
        if body:
            lines.append("     " + body[:360])     # 正文、表格（以前只给标题，正文全丢）
        if i >= 30:
            lines.append(f"  …还有 {total - 30} 页")
            break
    return "\n".join(lines)[:OFFICE_SUMMARY_MAX]


def _summarize_pdf(path):
    _ensure_vendor()
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
    except Exception as e:
        return f"Error: 无法打开 pdf: {type(e).__name__}: {e}"
    n = len(reader.pages)
    lines = [f"pdf: {path.name}", f"pages: {n}"]
    for i, page in enumerate(reader.pages[:3], 1):
        try:
            t = (page.extract_text() or "").strip().replace("\n", " ")[:500]
        except Exception:
            t = ""
        lines.append(f"  p{i}: {t or '(no text)'}")
    return "\n".join(lines)[:OFFICE_SUMMARY_MAX]


AGENT_HOME = os.path.dirname(os.path.abspath(__file__))


def _skill_fallback(raw):
    """skills/xxx.md 在工作目录里找不到时，回退到程序目录的 skills/（/dir 切换后常见）。"""
    s = str(raw or "").strip().strip("\"'").replace("\\", "/")
    if s.startswith("./"):
        s = s[2:]
    if not s.lower().startswith("skills/"):
        return None
    rest = s[len("skills/"):]
    cand = Path(AGENT_HOME) / "skills" / rest
    if cand.is_file():
        return cand.resolve()
    stem = Path(rest).name
    if stem.endswith(".md"):
        alias = skill_manager.SKILL_ALIASES.get(stem[:-3])
        if alias:
            cand = Path(AGENT_HOME) / "skills" / (alias + ".md")
            if cand.is_file():
                return cand.resolve()
    return None


def _exec_read_file(args):
    path = _resolve_path(args["path"])
    if not path.exists():
        alt = _skill_fallback(args.get("path"))
        if alt is None:
            return f"Error: File not found: {path}"
        path = alt
    if not path.is_file():
        return f"Error: Not a file: {path}"

    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _summarize_xlsx(path)
    if suffix == ".docx":
        return _summarize_docx(path)
    if suffix == ".pptx":
        return _summarize_pptx(path)
    if suffix == ".pdf":
        return _summarize_pdf(path)

    try:
        content, _enc = _read_text(path)
    except PermissionError:
        return f"Error: Permission denied: {path}"

    lines = content.split("\n")
    total = len(lines)

    start = args.get("start_line", 1)
    end = args.get("end_line", total)
    start = max(1, start)
    end = min(total, end)

    if end - start + 1 > MAX_READ_LINES:
        end = start + MAX_READ_LINES - 1
        truncated = True
    else:
        truncated = False

    numbered = []
    for i in range(start, end + 1):
        numbered.append(f"{i:5d}: {lines[i - 1]}")

    result = "\n".join(numbered)
    header = f"[{path} | lines {start}-{end}/{total}]"
    if truncated:
        result += f"\n... (truncated at {MAX_READ_LINES} lines, file has {total} lines)"

    return f"{header}\n{result}"


# ---------------------------------------------------------------------------
# write_file
# ---------------------------------------------------------------------------
_TRIM_LEAK = "…(已省略"


def _reject_trim_leak(*chunks):
    for s in chunks:
        if isinstance(s, str) and _TRIM_LEAK in s:
            return ("Error: 内容含窗口裁剪占位（trimmed），不要写进文件。"
                    "请重新生成完整内容。")
    return None


TURN_WRITES = {}     # 本回合 write_file 写过的文件（规范化路径 → 次数）；loop 每回合开始时清空
BACKUP_KEEP = 5      # 每个文件保留的覆盖前备份份数


def begin_turn():
    """新回合开始（loop.agent_loop 调用）：清空本回合写入记录。"""
    TURN_WRITES.clear()


def _path_key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _count_lines(text):
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def _text_encoding(path):
    """.ps1 写成带 BOM 的 UTF-8：Windows PowerShell 5.1 把无 BOM 的文件按 GBK 读，中文全乱。"""
    return "utf-8-sig" if path.suffix.lower() == ".ps1" else "utf-8"


def _first_line(text):
    for ln in (text or "").lstrip("\ufeff").splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _backup_before_overwrite(path):
    """覆盖前把旧文件拷进 task_temp/backups/，每个文件留最近 BACKUP_KEEP 份。返回备份路径或 None。"""
    try:
        d = taskdir.sub_dir(WORK_DIR, SESSION_ID or "default", "backups")
        try:
            rel = os.path.relpath(str(path), os.path.abspath(WORK_DIR))
        except ValueError:
            rel = path.name
        if rel.startswith(".."):
            rel = path.name
        stem = re.sub(r"[\\/:]+", "__", rel)
        dest = os.path.join(d, "{}.{}.bak".format(stem, time.strftime("%H%M%S")))
        n = 1
        while os.path.exists(dest):
            n += 1
            dest = os.path.join(d, "{}.{}-{}.bak".format(stem, time.strftime("%H%M%S"), n))
        shutil.copyfile(str(path), dest)
        olds = sorted((f for f in os.listdir(d) if f.startswith(stem + ".") and f.endswith(".bak")),
                      key=lambda f: os.path.getmtime(os.path.join(d, f)))
        for f in olds[:-BACKUP_KEEP]:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass
        return dest
    except OSError:
        return None


def _exec_write_file(args):
    path = _resolve_path(args["path"])
    content = args.get("content", "")
    if not isinstance(content, str):
        content = str(content)
    leaked = _reject_trim_leak(content)
    if leaked:
        return leaked

    # 出界/敏感判定已在 execute() 网关完成；此处只执行写入。
    path.parent.mkdir(parents=True, exist_ok=True)
    key = _path_key(path)
    raw_mode = args.get("mode")
    mode = str(raw_mode or "overwrite").lower()
    lines = _count_lines(content)

    if mode == "append":
        fresh = not path.is_file() or path.stat().st_size == 0
        with open(path, "a", encoding=_text_encoding(path) if fresh else "utf-8", newline="") as f:
            f.write(content)
        TURN_WRITES[key] = TURN_WRITES.get(key, 0) + 1
        total = path.stat().st_size
        msg = f"OK: Appended {path} (+{lines} lines, +{len(content)} chars; file now {total} bytes)"
        return msg + _syntax_note(path, partial=True)

    old = None
    if path.is_file():
        try:
            old, _enc = _read_text(path)
        except (OSError, UnicodeDecodeError):
            old = None

    if old is not None and key in TURN_WRITES and raw_mode is None:
        # 本回合刚写过的文件又被整个替换，开头还对不上：多半是想追加却忘了 mode=append
        if _first_line(old) and _first_line(content) != _first_line(old):
            return (
                "Error: 没有写入。{} 是你本回合刚写过的文件（现有 {} 行），这次的内容开头和它对不上，"
                "像是想接着写却忘了 mode=\"append\"。接着写请传 mode=\"append\"；"
                "确实要整个替换，请带上 mode=\"overwrite\" 再调一次。"
            ).format(path, _count_lines(old))

    backup = None
    if old is not None and not tool_guard.is_under_temp(str(path), WORK_DIR):
        backup = _backup_before_overwrite(path)
    path.write_text(content.lstrip("\ufeff"), encoding=_text_encoding(path))
    TURN_WRITES[key] = TURN_WRITES.get(key, 0) + 1

    if old is None:
        msg = f"OK: Wrote {path} ({lines} lines, {len(content)} bytes)"
    else:
        old_lines = _count_lines(old)
        msg = f"OK: Overwrote {path}：原 {old_lines} 行 → 现 {lines} 行（{len(content)} bytes）"
        if backup:
            msg += f"。覆盖前的版本已备份：{backup}"
        if old_lines >= 20 and lines < old_lines * 0.5:
            msg += ("\n注意：新内容比原文件少了一半以上。如果原本想追加，用备份恢复后改用 mode=\"append\"。")
    return msg + _syntax_note(path)


# ---------------------------------------------------------------------------
# 写入后的语法检查（.py / .json / .js）
# ---------------------------------------------------------------------------
_JS_EXTS = (".js", ".mjs", ".cjs")
_SYNTAX_MAX_BYTES = 2_000_000
_NODE_EXE = None


def _node_exe():
    global _NODE_EXE
    if _NODE_EXE is None:
        _NODE_EXE = shutil.which("node") or ""
    return _NODE_EXE


def _check_js(path, text):
    """node --check。浏览器 ES module（含 import/export）按 .mjs 检查。没有 node 返回 None。"""
    node = _node_exe()
    if not node:
        return None
    target = str(path)
    tmp = None
    if path.suffix.lower() == ".js" and re.search(r"(?m)^\s*(import\s.+from\s|import\s*['\"{]|export\s)", text):
        fd, tmp = tempfile.mkstemp(suffix=".mjs")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        target = tmp
    try:
        p = subprocess.run([node, "--check", target], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
    if p.returncode == 0:
        return ""
    err = _decode_bytes(p.stderr or p.stdout).strip()
    if tmp:
        err = err.replace(tmp, str(path))
    lines = [ln for ln in err.splitlines() if ln.strip()]
    # node 的格式：path:行号 / 出错行 / ^^^ / SyntaxError: ...
    loc = lines[0] if lines else ""
    msg = next((ln for ln in lines if "Error" in ln), lines[-1] if lines else "SyntaxError")
    return "{} {}".format(loc, msg).strip()[:300]


def _syntax_error(path):
    """返回语法错误描述；通过或不检查返回空串。"""
    suffix = path.suffix.lower()
    if suffix not in (".py", ".json") + _JS_EXTS:
        return ""
    try:
        if path.stat().st_size > _SYNTAX_MAX_BYTES:
            return ""
        text, _enc = _read_text(path)
    except (OSError, UnicodeDecodeError):
        return ""
    if suffix == ".py":
        try:
            compile(text, str(path), "exec", dont_inherit=True)
        except SyntaxError as e:
            src = (e.text or "").strip()[:120]
            return "第 {} 行：{}{}".format(e.lineno, e.msg, "（{}）".format(src) if src else "")
        except (ValueError, TypeError):
            return ""
        return ""
    if suffix == ".json":
        if not text.strip():
            return ""
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            return "第 {} 行第 {} 列：{}".format(e.lineno, e.colno, e.msg)
        return ""
    return _check_js(path, text) or ""


def _syntax_note(path, partial=False):
    err = _syntax_error(path)
    if not err:
        return ""
    if partial:
        return "\n语法检查未通过（如果后面还要接着追加，可以先不管）：" + err
    return "\n⚠ 语法检查未通过：" + err + "。先把它修好再往下做（文件可能被截断，或拼接/替换出了错）。"


# ---------------------------------------------------------------------------
# edit_file
# ---------------------------------------------------------------------------
def _edit_specs(args):
    """归一化为 [(old, new, replace_all)]。edits[] 优先，否则取顶层 old_text/new_text。"""
    edits = args.get("edits")
    if isinstance(edits, list) and edits:
        out = []
        for e in edits:
            if isinstance(e, dict):
                out.append((str(e.get("old_text", "")), str(e.get("new_text", "")),
                            bool(e.get("replace_all"))))
        return out
    if "old_text" in args:
        return [(str(args.get("old_text", "")), str(args.get("new_text", "")),
                 bool(args.get("replace_all")))]
    return []


def _short_diff(old, new, path, max_lines=60):
    diff = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(), fromfile=path.name, tofile=path.name, lineterm="", n=1))
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"... (diff 共 {len(diff)} 行，已截断)"]
    return "\n".join(diff)


def _exec_edit_file(args):
    path = _resolve_path(args["path"])
    specs = _edit_specs(args)
    if not specs:
        return "Error: 需要 old_text/new_text，或 edits[]"
    for o, n, _r in specs:
        leaked = _reject_trim_leak(o, n)
        if leaked:
            return leaked

    if not path.exists():
        return f"Error: File not found: {path}"

    content, enc = _read_text(path)
    work = content
    total = 0
    # 先在内存里依次应用并校验；任何一处失败都不落盘（原子）
    for i, (old_text, new_text, rall) in enumerate(specs, 1):
        tag = f"edits[{i}] " if len(specs) > 1 else ""
        if not old_text:
            return f"Error: {tag}old_text 不能为空"
        count = work.count(old_text)
        if count == 0:
            return (
                f"Error: {tag}old_text not found in {path.name}（未修改任何内容）.\n"
                f"Make sure it matches exactly (including whitespace and indentation); "
                f"edits[] 按顺序依次应用，后一处要匹配前一处改完之后的文本。\n"
                f"First 200 chars of file: {repr(work[:200])}"
            )
        if count > 1 and not rall:
            return (
                f"Error: {tag}old_text 在 {path.name} 中出现 {count} 次，无法确定改哪一处（未修改任何内容）。"
                f"请在 old_text 里加上前后几行上下文使其唯一；确实要全部替换时传 replace_all=true。"
            )
        work = work.replace(old_text, new_text)
        total += count

    path.write_text(work, encoding=enc)
    head = f"OK: Replaced {total} occurrence(s) in {path}"
    if len(specs) > 1:
        head += f" ({len(specs)} edits)"
    return head + "\n" + _short_diff(content, work, path) + _syntax_note(path)


# ---------------------------------------------------------------------------
# shell
# ---------------------------------------------------------------------------
def _vendor_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")


def _vendor_python():
    """当前进程的解释器。vendor 原生扩展按这个版本打包。"""
    return sys.executable or None


def _vendor_abi_hint():
    ver = "%d.%d" % (sys.version_info[0], sys.version_info[1])
    return (
        " vendor 与解释器不匹配，不要搜索其他 python。"
        " 当前解释器: %s (%s)。"
    ) % (sys.executable, ver)


def _shell_env():
    """子进程环境：vendor 在 PYTHONPATH 最前，stdout 用 UTF-8。"""
    env = os.environ.copy()
    vendor = _vendor_dir()
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [vendor, os.path.join(AGENT_HOME, "excel"), old]))
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["AGENT_HOME"] = AGENT_HOME
    try:
        env["TASK_TEMP"] = task_temp()
    except OSError:
        pass
    return env


def _matching_paren(src, open_idx):
    depth = 0
    for i in range(open_idx, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


def _range_exprs_with_max_column(src):
    out = []
    for m in _MAX_COL_RANGE.finditer(src or ""):
        end = _matching_paren(src, m.end() - 1)
        if end is None:
            continue
        expr = src[m.start():end + 1]
        if "max_column" in expr:
            out.append(expr)
    return out


def _max_column_range_capped(expr):
    """range 内有 min(..., N) 或 min(N, ...)，且 N 是 ≤80 的数字。"""
    m = _MAX_COL_CAP.search(expr or "")
    if not m:
        return False
    n = int(m.group(1) or m.group(2))
    return n <= 80


def _reject_max_column_script(command):
    """跑 python 脚本前：无上界的 max_column 循环则不启动。min(..., N≤80) 放行。"""
    m = _PY_SCRIPT.search(command or "")
    if not m:
        return None
    script = m.group(1)
    try:
        p = _resolve_path(script)
        src = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    return _xlsx_script_error(src)


XLSX_INFLATED_COLS = 300   # max_column 超过这个数，多半是整行刷了格式的空列
_XLSX_LITERAL = re.compile(r"[\"']([^\"'\n]+?\.xls[xm])[\"']", re.I)


def _inflated_sheets(src):
    """脚本里引用到的 xlsx 中，max_column 虚高的 sheet：[(文件名, sheet, max_column)]。
    读的是 xlsx 自带的尺寸信息（只读模式，不扫单元格），打不开或找不到文件就当没有。"""
    found = []
    paths = []
    for raw in _XLSX_LITERAL.findall(src or ""):
        p = Path(raw) if os.path.isabs(raw) else Path(WORK_DIR) / raw
        if p.is_file() and p not in paths:
            paths.append(p)
    if not paths:
        return found
    try:
        _ensure_vendor()
        from excel.agent_xlsx import xl as openpyxl
    except Exception:
        return found
    for p in paths[:5]:
        try:
            wb = openpyxl.load_workbook(str(p), read_only=True)
        except Exception:
            continue
        try:
            for ws in wb.worksheets:
                n = ws.max_column or 0
                if n > XLSX_INFLATED_COLS:
                    found.append((p.name, ws.title, n))
        finally:
            try:
                wb.close()
            except Exception:
                pass
    return found


def _xlsx_script_error(src):
    """拦下能静态确认的缓存视图直接保存。复杂路径还需 save_checked 回读。"""
    if "load_workbook" in src and "save" in src:
        import ast
        try:
            root = ast.parse(src)
        except SyntaxError:
            return _max_column_error(src)

        def scan(scope):
            cached = set()
            for stmt in scope.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if scan(stmt):
                        return True
                    continue
                if isinstance(stmt, ast.Assign):
                    call = stmt.value
                    is_cached = isinstance(call, ast.Name) and call.id in cached
                    if isinstance(call, ast.Call):
                        func = getattr(call.func, "attr", getattr(call.func, "id", ""))
                        is_cached = func == "load_workbook" and any(
                            k.arg == "data_only" and isinstance(k.value, ast.Constant)
                            and k.value.value is True for k in call.keywords)
                    for t in stmt.targets:
                        if isinstance(t, ast.Name):
                            (cached.add if is_cached else cached.discard)(t.id)
                for node in ast.walk(stmt):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "save" and isinstance(node.func.value, ast.Name)
                            and node.func.value.id in cached):
                        return True
            return False

        if scan(root):
            return ("Error: 未启动。data_only=True 只读缓存，保存会丢公式。"
                    "用 agent_xlsx.open_edit 另开公式视图修改，再用 save_checked 另存。")
    return _max_column_error(src)


def _max_column_error(src):
    """无上界的 max_column 循环 / 无界 iter_rows()，且脚本引用的 xlsx 里真有列数虚高的 sheet 时，
    返回错误文案；否则 None。4.0.3 前不看表一律拦截，列数正常的表也被拦，模型要白改一轮。"""
    bad = any(not _max_column_range_capped(expr) for expr in _range_exprs_with_max_column(src))
    if _ITER_ROWS_BARE.search(src) and "max_col" not in src:
        bad = True
    if not bad:
        return None
    inflated = _inflated_sheets(src)
    if not inflated:
        return None
    where = "；".join("《{}》{} max_column={}".format(f, s, n) for f, s, n in inflated[:4])
    return (
        "Error: 没有启动。{}，多半是整行刷了格式的空列，按 max_column 循环会扫上万列。"
        "列循环请加上界，例如 range(1, min(ws.max_column, 40)+1)，或 iter_rows(max_col=40)；"
        "真实列数用 read_file 看 xlsx 结构摘要里的 used_cols。".format(where)
    )


def _is_powershell():
    shell = _detect_shell()[0].lower()
    return "powershell" in shell or shell == "pwsh"


# Windows PowerShell 5.1 默认按 GBK 读无 BOM 的 UTF-8、管道里也按 GBK 解码 python 的输出，
# Get-Content | Set-Content 一圈就把中文文件写成乱码。每条命令前统一切到 UTF-8。
_PS_UTF8_PREFIX = (
    "$PSDefaultParameterValues['*:Encoding']='utf8';"
    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
    "$OutputEncoding=[System.Text.Encoding]::UTF8;"
)
_HEREDOC = re.compile(r"(?m)<<-?\s*['\"]?[A-Za-z_]\w*['\"]?\s*$")


def _powershell_heredoc_error(command):
    if not _is_powershell() or not _HEREDOC.search(command or ""):
        return None
    return ("Error: PowerShell 没有 heredoc（<<EOF）。多行 Python 用 python 工具（code=...），"
            "多行文本用 write_file。")


def _powershell_ampersand_error(command):
    shell = _detect_shell()[0].lower()
    if "powershell" not in shell and shell != "pwsh":
        return None
    if "&&" not in (command or ""):
        return None
    return "Error: PowerShell 请用 `;` 分隔命令，不要用 `&&`。"


def _kill_shell_tree(proc):
    """超时后结束外壳和它拉起的子进程。Windows 上只杀外壳时，孙进程会占住管道。"""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.communicate(timeout=2)
    except Exception:
        pass


class _Job:
    """一个后台（或刚结束的）子进程。输出按字节追加到日志，按需解码。"""

    def __init__(self, jid, command, proc, log_path, script=None):
        self.id = jid
        self.command = command
        self.proc = proc
        self.log_path = log_path
        self.script = script
        self.started = time.time()
        self.ended = None
        self.returncode = None
        self.read_pos = 0


def _new_job_id():
    global _job_seq
    _job_seq += 1
    return "j{}".format(_job_seq)


def _wait_job(job, seconds):
    end = time.time() + max(0, seconds)
    while job.ended is None and time.time() < end:
        time.sleep(0.05)


def _read_job_new(job):
    """读出自上次以来新增的输出（字节解码，避免 text 模式按错误编码解码）。"""
    try:
        with open(job.log_path, "rb") as f:
            f.seek(job.read_pos)
            data = f.read()
            job.read_pos = f.tell()
    except OSError:
        data = b""
    return _decode_bytes(data)


def _cap_output(text, label):
    """超长输出保留首尾，全文落到任务目录 out/，返回带路径的截断文本。"""
    if not isinstance(text, str) or len(text) <= MAX_OUTPUT_CHARS:
        return text
    head = MAX_OUTPUT_CHARS // 2
    tail = MAX_OUTPUT_CHARS - head
    saved = ""
    try:
        d = taskdir.sub_dir(WORK_DIR, SESSION_ID or "default", "out")
        path = os.path.join(d, "{}-{}.log".format(label, int(time.time() * 1000)))
        with open(path, "w", encoding="utf-8", errors="replace") as f:
            f.write(text)
        saved = path
    except OSError:
        saved = "(落盘失败)"
    omitted = len(text) - head - tail
    return text[:head] + "\n…(中间省略 {} 字，全文: {})…\n".format(omitted, saved) + text[-tail:]


def _spawn_process(argv, command, script=None):
    """启动进程，输出由守护线程写入日志。返回 _Job；启动失败返回 None 并把异常存在 ._spawn_error。"""
    jid = _new_job_id()
    log_path = os.path.join(taskdir.sub_dir(WORK_DIR, SESSION_ID or "default", "jobs"), jid + ".log")
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=WORK_DIR,
            env=_shell_env(),
        )
    except Exception as e:
        job = _Job(jid, command, None, log_path, script=script)
        job.ended = time.time()
        job.returncode = -1
        job._spawn_error = "{}: {}".format(type(e).__name__, e)
        return job
    job = _Job(jid, command, proc, log_path, script=script)
    JOBS[jid] = job

    def _pump():
        try:
            with open(log_path, "wb") as f:
                while True:
                    chunk = proc.stdout.read(8192)
                    if not chunk:
                        break
                    f.write(chunk)
                    f.flush()
        except Exception:
            pass
        try:
            proc.wait()
        except Exception:
            pass
        job.returncode = proc.returncode
        job.ended = time.time()

    threading.Thread(target=_pump, name="job-" + jid, daemon=True).start()
    return job


def _format_finished(job, command):
    err = getattr(job, "_spawn_error", None)
    if err:
        return "Error: {}".format(err)
    output = _read_job_new(job).strip() or "(no output)"
    output = _cap_output(output, job.id)
    elapsed = (job.ended or time.time()) - job.started
    result = "$ {}\n".format(command)
    if job.returncode:
        result += "[exit code: {}]\n".format(job.returncode)
    result += output
    result += "\n[elapsed: {:.1f}s]".format(elapsed)
    if job.returncode:
        blob = output.lower()
        if "greenlet" in blob or "lxml" in blob or "dll load failed" in blob:
            result += _vendor_abi_hint()
    return result


_FIRST_OUTPUT_WAIT = 1.0  # 转入后台时，日志仍空则最多再等这么久拿首包


def _log_size(job):
    try:
        return os.path.getsize(job.log_path)
    except OSError:
        return 0


def _wait_first_output(job, seconds):
    """进程还在跑且日志仍空时，最多再等 seconds 秒。有新字节或进程结束即返回。"""
    end = time.time() + max(0, seconds)
    while job.ended is None and time.time() < end:
        if _log_size(job) > (job.read_pos or 0):
            return
        time.sleep(0.05)


def _after_foreground(job, command):
    """前台等待结束后：仍在跑且日志为空，再等一小段首包，然后格式化。"""
    if job.ended is None and _log_size(job) <= (job.read_pos or 0):
        _wait_first_output(job, _FIRST_OUTPUT_WAIT)
    if job.ended is not None:
        return _format_finished(job, command)
    return _format_running(job, command)


def _format_running(job, command):
    output = _read_job_new(job).strip()
    if output:
        text = (
            "$ {}\n已转入后台，任务 {} 仍在运行（没有被终止）。"
            "用 job 工具 action=output 查看新输出，action=kill 停止。日志: {}"
        ).format(command, job.id, job.log_path)
        text += "\n目前输出:\n" + _cap_output(output, job.id)
        return text
    return (
        "$ {}\n已转入后台，任务 {} 仍在运行（没有被终止）。"
        "日志可能还没写入。用 job 工具 action=output，并带上 wait_sec 再看；"
        "action=kill 停止。日志: {}"
    ).format(command, job.id, job.log_path)


def running_jobs_note():
    alive = [j.id for j in JOBS.values() if j.ended is None]
    if not alive:
        return ""
    return "[还有 {} 个后台任务在运行: {}。用 job 查看或停止。]".format(len(alive), ", ".join(alive))


def kill_all_jobs():
    """会话退出时停掉仍在跑的后台任务。返回杀掉的数量。"""
    n = 0
    for job in list(JOBS.values()):
        if job.ended is None and job.proc is not None:
            _kill_shell_tree(job.proc)
            n += 1
    return n


atexit.register(kill_all_jobs)


def _bounded_timeout(value, default):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, 300))


def _exec_shell(args, confirm_fn=None):
    """执行 shell 命令。超过前台等待时间不杀进程，转入后台并返回 job id。"""
    command = str(args.get("command", "")).strip()
    if not command:
        return "Error: Empty command"
    amp = _powershell_ampersand_error(command) or _powershell_heredoc_error(command)
    if amp:
        return amp
    blocked = _reject_max_column_script(command)
    if blocked:
        return blocked

    wait = 0.4 if args.get("background") else _bounded_timeout(args.get("timeout", AUTO_BG_SEC), AUTO_BG_SEC)
    self_kill = _self_kill_error(command)
    if self_kill:
        return self_kill
    run = _PS_UTF8_PREFIX + command if _is_powershell() else command
    job = _spawn_process(_detect_shell() + [run], command)
    _wait_job(job, wait)
    return _after_foreground(job, command)


def _script_keep_note(script):
    return ("\n脚本留在本会话: {}。要改就 edit_file 这个文件，再用 python 工具 script=这个路径 重跑，"
            "不要另写一份。").format(script)


def _run_existing_script(path_arg, args):
    """python 工具的 script=：重跑一个已有的 .py（改完 run/ 里的脚本后用）。"""
    path = _resolve_path(str(path_arg))
    if not path.is_file():
        return f"Error: 找不到脚本 {path}"
    if path.suffix.lower() != ".py":
        return f"Error: script 只接受 .py 文件：{path}"
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"Error: 读不了脚本：{e}"
    blocked = _xlsx_script_error(src)
    if blocked:
        return blocked
    label = "python {}".format(path.name)
    job = _spawn_process([sys.executable, str(path)], label, script=str(path))
    wait = _bounded_timeout(args.get("timeout", AUTO_BG_SEC), AUTO_BG_SEC)
    _wait_job(job, wait)
    if job.ended is None and _log_size(job) <= (job.read_pos or 0):
        _wait_first_output(job, _FIRST_OUTPUT_WAIT)
    if job.ended is None:
        return _format_running(job, label)
    return _format_finished(job, label)


def _exec_python(args):
    """内联执行 Python。脚本留在本会话的 run/，/clean now 或过期清理才删。"""
    code = args.get("code")
    script_arg = args.get("script")
    if script_arg and isinstance(code, str) and code.strip():
        return "Error: code 和 script 只能给一个：新代码用 code，重跑改过的脚本用 script"
    if script_arg:
        return _run_existing_script(script_arg, args)
    if not isinstance(code, str) or not code.strip():
        return "Error: 需要 code（新代码）或 script（已有 .py 的路径）"
    blocked = _xlsx_script_error(code)
    if blocked:
        return blocked
    save_as = args.get("save_as")
    if save_as:
        dest = _resolve_path(str(save_as))
        if not _within_workdir(dest):
            return "Error: save_as 必须在工作目录内。工作目录外的文件请用 write_file。"
    run_dir = taskdir.sub_dir(WORK_DIR, SESSION_ID or "default", "run")
    script = os.path.join(run_dir, "py-{}-{}.py".format(int(time.time() * 1000), os.getpid()))
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write(code)
    if save_as:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(script, str(dest))
    py = sys.executable
    label = "python {}".format(os.path.basename(script))
    job = _spawn_process([py, script], label, script=script)
    wait = _bounded_timeout(args.get("timeout", AUTO_BG_SEC), AUTO_BG_SEC)
    _wait_job(job, wait)
    if job.ended is None and _log_size(job) <= (job.read_pos or 0):
        _wait_first_output(job, _FIRST_OUTPUT_WAIT)
    keep = _script_keep_note(script)
    if job.ended is None:
        return _format_running(job, label) + keep
    text = _format_finished(job, label) + keep
    if save_as and job.returncode == 0:
        text += "\n脚本已保存: {}".format(dest)
    return text


def _preview_script():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_preview.py")


def _parse_preview_payload(text):
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "ok" in obj:
            return obj
    return None


def _vision_enabled():
    try:
        import llm as _llm
        return _llm.CAPABILITY.get("vision") is not False
    except Exception:
        return True


def _format_preview_payload(payload):
    if not payload.get("ok"):
        return payload.get("error") or "页面没打开。报告原因并停止。不要安装浏览器，不要另写验收脚本。"
    shots = payload.get("shots") or {}
    lines = [
        "title: {}".format(payload.get("title") or ""),
        "console_errors: {}".format(json.dumps(payload.get("errors") or [], ensure_ascii=False)),
    ]
    net = payload.get("network") or []
    if net:
        lines.append("failed_requests: {}".format(json.dumps(net[:15], ensure_ascii=False)))
    dialogs = payload.get("dialogs") or []
    if dialogs:
        lines.append("dialogs（已自动点确定）: {}".format(json.dumps(dialogs, ensure_ascii=False)))
    steps = payload.get("steps") or []
    for st in steps:
        mark = "ok" if st.get("ok") else "FAILED"
        detail = "" if st.get("ok") else " — " + str(st.get("error") or "")[:200]
        if st.get("ok") and "value" in st:
            detail = " → " + str(st.get("value"))[:800]
        lines.append("step {}: {} {}{}".format(st.get("i"), json.dumps(st.get("action"), ensure_ascii=False), mark, detail))
    for name in ("desktop", "mobile"):
        lines.append("{}: {}".format(name, shots.get(name) or ""))
    excerpt = (payload.get("excerpt") or "").strip()
    if excerpt:
        lines.append("visible_text（桌面页，节选）:\n" + excerpt[:1500])
    fields = payload.get("fields") or []
    if fields:
        lines.append("表单当前值（visible_text 里看不到输入框的值，以这里为准）: " + "；".join(fields)[:1200])
    if _vision_enabled():
        for name in ("desktop", "mobile"):
            path = shots.get(name)
            if not path or not os.path.isfile(path):
                continue
            if len(PENDING_IMAGES) >= vision.MAX_IMAGES_PER_REQUEST:
                break
            try:
                data_url, _note = vision.encode_for_llm(path)
            except (FileNotFoundError, ValueError, OSError):
                continue
            PENDING_IMAGES.append(data_url)
        lines.append("截图已附在下一轮。直接根据画面改页面。不要自己写 Playwright / CDP 脚本。")
    else:
        lines.append("当前模型不支持图像分析，按上面的可见文字、错误与失败请求判断。")
    return "\n".join(lines)


def _preview_target(raw):
    """preview_page 的地址：http(s) 原样；本地 .html 路径转成 file:/// 地址。返回 (url, err)。"""
    s = str(raw or "").strip().strip("\"'")
    if re.match(r"^https?://", s, re.I) or s.lower().startswith("file:///"):
        return s, None
    if not s:
        return None, "Error: 需要 url（http 地址或本地 .html 路径）"
    p = _resolve_path(s)
    if not p.is_file():
        return None, f"Error: 找不到页面文件 {p}。有后端的应用先启动服务，再给 http://127.0.0.1:<端口>/"
    if p.suffix.lower() not in (".html", ".htm", ".svg"):
        return None, f"Error: 只能直接打开 .html 文件：{p}"
    return p.as_uri(), None


def _exec_preview_page(args):
    """用当前解释器跑仓库里的固定脚本，打开 Edge、按需交互，再截图。"""
    url, err = _preview_target(args.get("url"))
    if err:
        return err
    actions = args.get("actions") or []
    if not isinstance(actions, list):
        return "Error: actions 必须是数组，如 [{\"click\": \"text=保存\"}]"
    try:
        wait_ms = max(0, min(int(args.get("wait_ms", 800)), 10000))
    except (TypeError, ValueError):
        wait_ms = 800
    script = _preview_script()
    out = task_temp()
    spec = os.path.join(out, "preview_spec.json")
    with open(spec, "w", encoding="utf-8") as f:
        json.dump({"actions": actions, "wait_ms": wait_ms}, f, ensure_ascii=False)
    label = "preview_page {}".format(url)
    job = _spawn_process([sys.executable, script, url, out, spec], label)
    _wait_job(job, 90)
    if job.ended is None and _log_size(job) <= (job.read_pos or 0):
        _wait_first_output(job, _FIRST_OUTPUT_WAIT)
    if job.ended is None:
        return _format_running(job, label) + "\n页面还在打开。不要另写验收脚本。"
    if getattr(job, "_spawn_error", None):
        return _format_finished(job, label)
    raw = _read_job_new(job).strip()
    payload = _parse_preview_payload(raw)
    if payload is None:
        text = "$ {}\n".format(label)
        if job.returncode:
            text += "[exit code: {}]\n".format(job.returncode)
        text += raw or "(no output)"
        blob = text.lower()
        if "greenlet" in blob or "lxml" in blob or "dll load failed" in blob:
            if "不要搜索其他 python" not in text:
                text += _vendor_abi_hint()
        return text
    return _format_preview_payload(payload)


WEB_MAX_CHARS = 12000
WEB_MAX_CHARS_CAP = 16000


def _web_slug(url, ext):
    import urllib.parse as _up
    parts = _up.urlsplit(url)
    base = (parts.netloc + parts.path).strip("/").replace("/", "_") or "page"
    base = re.sub(r"[^\w.\-]+", "_", base)[:60].strip("_") or "page"
    return "{}-{}{}".format(base, int(time.time() * 1000) % 10_000_000, ext)


def _download_name(r):
    import urllib.parse as _up
    cd = (r.get("headers") or {}).get("Content-Disposition") or ""
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
    if m:
        name = _up.unquote(m.group(1)).strip()
    else:
        name = os.path.basename(_up.urlsplit(r["url"]).path) or "download"
    return re.sub(r'[\\/:*?"<>|]+', "_", name)[:120] or "download"


def _cut_lines(text, limit):
    """按行截到 limit 字以内。返回 (显示部分, 是否截断)。"""
    if len(text) <= limit:
        return text, False
    cut = text.rfind("\n", 0, limit)
    if cut < limit * 0.6:
        cut = limit
    return text[:cut].rstrip(), True


_WEB_HOST_FAILS = {}   # 本进程里连不上的网站：host → 次数


def _host_of(url):
    import urllib.parse as _up
    return (_up.urlsplit(url).hostname or "").lower()


def _exec_web_fetch(args):
    import web
    url = str(args.get("url") or "").strip()
    if not url:
        return "Error: 需要 url"
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^[\w.-]+\.[a-z]{2,}(?::\d+)?(/|$)", url, re.I):
            url = "https://" + url
        else:
            return "Error: url 须以 http:// 或 https:// 开头。本地文件用 read_file"
    try:
        limit = int(args.get("max_chars") or WEB_MAX_CHARS)
    except (TypeError, ValueError):
        limit = WEB_MAX_CHARS
    limit = max(2000, min(limit, WEB_MAX_CHARS_CAP))
    out_dir = taskdir.sub_dir(WORK_DIR, SESSION_ID or "default", "web")
    save_as = args.get("save_as")
    host = _host_of(url)
    if _WEB_HOST_FAILS.get(host, 0) >= 2:
        return ("Error: {} 本次已经连续 {} 次连不上，跳过。换别的来源，或请用户确认这个网站在本机能否打开"
                "（内网、代理、地区限制都会导致连不上）。").format(host, _WEB_HOST_FAILS[host])

    if args.get("render"):
        html, err = web.render(url)
        if err:
            if "打不开" in err:
                _WEB_HOST_FAILS[host] = _WEB_HOST_FAILS.get(host, 0) + 1
            return "Error: {}".format(err)
        r = {"url": url, "status": 200, "content_type": "text/html; charset=utf-8", "headers": {},
             "data": html.encode("utf-8"), "truncated": False}
        kind, charset = "html", "utf-8（Edge 渲染）"
    else:
        try:
            r = web.fetch(url)
        except web.WebError as e:
            msg = str(e)
            if msg.startswith("连不上"):
                _WEB_HOST_FAILS[host] = _WEB_HOST_FAILS.get(host, 0) + 1
                msg += "。同一网站连不上时不要反复重试：换别的来源，或请用户确认本机能否打开"
            return "Error: {}".format(msg)
        _WEB_HOST_FAILS.pop(host, None)
        kind = web.kind_of(r["content_type"], r["url"])
        charset = ""

    if save_as or kind == "binary":
        dest = _resolve_path(str(save_as)) if save_as else Path(out_dir) / _download_name(r)
        dest.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if save_as and dest.is_file() and not tool_guard.is_under_temp(str(dest), WORK_DIR):
            backup = _backup_before_overwrite(dest)     # 和 write_file 一样：覆盖前先备份
        dest.write_bytes(r["data"])
        size = len(r["data"])
        status_note = "" if r["status"] < 400 else "（注意：HTTP {}）".format(r["status"])
        hint = "用 read_file 读（xlsx/docx/pptx/pdf 会给结构摘要），图片用 view_image" if kind == "binary" \
            else "用 read_file 查看"
        return "OK: 已下载 {}（{} 字节，{}）{}{}。{}{}".format(
            dest, size, r["content_type"] or "未知类型", status_note,
            "，内容被截断（超过 10MB）" if r.get("truncated") else "", hint,
            "。覆盖了原有文件，旧版本已备份：{}".format(backup) if backup else "")

    text_raw, cs = web.decode(r["data"], r["content_type"])
    charset = charset or cs
    title, links = "", []
    if kind == "html":
        title, body, links = web.html_to_text(text_raw, r["url"])
    elif kind == "json":
        try:
            body = json.dumps(json.loads(text_raw), ensure_ascii=False, indent=2)
        except ValueError:
            body = text_raw
    else:
        body = text_raw

    full = body
    if links:
        full += "\n\n## 链接\n" + "\n".join("[{}] {} — {}".format(i, t, u) for i, (t, u) in enumerate(links, 1))
    saved = os.path.join(out_dir, _web_slug(r["url"], ".md"))
    with open(saved, "w", encoding="utf-8") as f:
        f.write("# {}\n\nURL: {}\n\n{}\n".format(title or r["url"], r["url"], full))

    shown, cut = _cut_lines(body, limit)
    head = ["[网页] {}".format(title or "(无标题)"), "URL: {}".format(r["url"])]
    if r["url"].rstrip("/") != url.rstrip("/"):
        head[-1] += "（由 {} 跳转）".format(url)
    meta = "状态 {} · {} · {} · 正文 {} 字".format(r["status"], (r["content_type"] or "?").split(";")[0],
                                               charset, len(body))
    if cut:
        meta += "（下面是前 {} 字；全文在 {}，用 read_file 分段读）".format(len(shown), saved)
    else:
        meta += " · 已存 {}".format(saved)
    head.append(meta)
    if kind == "html" and len(body) < 300 and not args.get("render"):
        head.append("正文很少：页面可能靠 JavaScript 生成内容，试试 render=true")
    parts = ["\n".join(head), "", shown or "(没有正文)"]
    if links:
        top = links[:40]
        parts.append("\n链接（编号对应正文里的 [n]）：\n" + "\n".join(
            "[{}] {} — {}".format(i, t[:60], u) for i, (t, u) in enumerate(top, 1)))
        if len(links) > len(top):
            parts.append("…另有 {} 个链接在全文文件里".format(len(links) - len(top)))
    text = "\n".join(parts)
    if r["status"] >= 400:
        return "Error: HTTP {}（页面打开了但返回错误）\n{}".format(r["status"], text[:3000])
    return text


def _exec_web_search(args):
    import web
    import config as _config
    query = str(args.get("query") or "").strip()
    if not query:
        return "Error: 需要 query"
    try:
        n = max(1, min(int(args.get("count") or 8), 15))
    except (TypeError, ValueError):
        n = 8
    cfg = _config.get("web") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        engine, results = web.search(query, n, engine=cfg.get("search_engine", "auto"),
                                     searxng_url=cfg.get("searxng_url", ""),
                                     brave_api_key=cfg.get("brave_api_key", ""),
                                     tavily_api_key=cfg.get("tavily_api_key", ""))
    except web.WebError as e:
        return "Error: {}".format(e)
    lines = ["[搜索] {}（{}，{} 条）".format(query, engine, len(results))]
    for i, x in enumerate(results, 1):
        lines.append("{}. {}".format(i, x["title"]))
        lines.append("   {}".format(x["url"]))
        if x.get("snippet"):
            lines.append("   {}".format(x["snippet"][:220]))
    if engine == "bing":
        lines.append("（Bing 网页结果，已去掉不相关的条目；相关性可能不稳定，必要时直接 web_fetch 官方网站）")
    lines.append("挑相关的用 web_fetch 打开读正文，不要只凭摘要下结论。")
    return "\n".join(lines)


def _exec_job(args):
    action = str(args.get("action") or "output").lower()
    if action == "port":
        return _exec_port(args)
    if action == "list":
        if not JOBS:
            return "(没有后台任务)"
        lines = []
        for job in JOBS.values():
            state = "running" if job.ended is None else "exit {}".format(job.returncode)
            lines.append("{}  {}  {}".format(job.id, state, job.command[:80]))
        return "\n".join(lines)
    jid = str(args.get("job_id") or "")
    job = JOBS.get(jid)
    if job is None:
        have = ", ".join(JOBS) or "无"
        return "Error: 没有任务 {}。当前: {}".format(jid, have)
    if action == "kill":
        if job.ended is None and job.proc is not None:
            _kill_shell_tree(job.proc)
            _wait_job(job, 3)
        return "已停止 {} (exit {})".format(jid, job.returncode)
    if action == "output":
        wait = _bounded_timeout(args.get("wait_sec", 0), 0) if args.get("wait_sec") else 0
        if wait and job.ended is None:
            _wait_job(job, min(wait, 120))
        text = _read_job_new(job).strip() or "(没有新输出)"
        text = _cap_output(text, job.id)
        state = "已结束 exit {}".format(job.returncode) if job.ended is not None else "仍在运行"
        return "[{} {}]\n{}\n日志: {}".format(jid, state, text, job.log_path)
    return "Error: action 应为 output / kill / list / port"


# ---------------------------------------------------------------------------
# job action=port：谁在监听某个端口；kill=true 时结束它（重启服务前清掉残留进程）
# ---------------------------------------------------------------------------
_SYSTEM_IMAGES = frozenset({"system", "system idle process", "svchost.exe", "lsass.exe", "services.exe",
                            "wininit.exe", "csrss.exe", "smss.exe", "winlogon.exe", "spoolsv.exe"})


def _listening_pids(port):
    """返回在 TCP 端口 port 上监听的 PID 列表。"""
    pids = set()
    try:
        if sys.platform == "win32":
            out = subprocess.run(["netstat", "-ano"], capture_output=True, timeout=15).stdout
            for line in _decode_bytes(out).splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
                    if parts[1].rsplit(":", 1)[-1] == str(port) and parts[4].isdigit():
                        pids.add(int(parts[4]))
        else:
            out = subprocess.run(["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"],
                                 capture_output=True, timeout=15).stdout
            pids.update(int(x) for x in _decode_bytes(out).split() if x.isdigit())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return sorted(pids)


def _process_name(pid):
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                                 capture_output=True, timeout=10).stdout
            text = _decode_bytes(out).strip()
            if text.startswith('"'):
                return text.split('","')[0].strip('"')
            return ""
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, timeout=10).stdout
        return _decode_bytes(out).strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _job_of_pid(pid):
    """这个 PID 是不是本会话某个后台任务（或它的子进程）。"""
    parent = _parent_of(pid)
    for job in JOBS.values():
        if job.proc is not None and job.proc.pid in (pid, parent):
            return job.id
    return ""


def _exec_port(args):
    try:
        port = int(args.get("port"))
    except (TypeError, ValueError):
        return "Error: 需要 port（端口号），例如 {\"action\": \"port\", \"port\": 8321}"
    if not 1 <= port <= 65535:
        return "Error: 端口号不对：{}".format(port)
    pids = _listening_pids(port)
    if not pids:
        return "端口 {} 没有进程在监听，可以直接启动服务。".format(port)
    rows = []
    for pid in pids:
        jid = _job_of_pid(pid)
        rows.append((pid, _process_name(pid), jid))
    desc = "；".join("PID {} {}{}".format(p, n or "?", "（本会话任务 {}）".format(j) if j else "") for p, n, j in rows)
    if not args.get("kill"):
        return ("端口 {} 有 {} 个进程在监听：{}。要结束它们再重启服务，用 {{\"action\": \"port\", \"port\": {}, \"kill\": true}}。"
                "提醒：Windows 上 http.server 默认允许端口复用，旧进程没停掉时新服务也能启动，请求却可能落到旧进程上。").format(
                    port, len(rows), desc, port)
    if port < 1024:
        return "Error: 不结束 1024 以下端口（系统服务）的进程：{}".format(desc)
    protected = set(_protected_pids())
    done, skipped = [], []
    for pid, name, _j in rows:
        if pid in protected or pid <= 4 or (name or "").lower() in _SYSTEM_IMAGES:
            skipped.append("PID {} {}".format(pid, name or "?"))
            continue
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
            else:
                os.kill(pid, 9)
            done.append("PID {} {}".format(pid, name or "?"))
        except (OSError, subprocess.TimeoutExpired) as e:
            skipped.append("PID {}（{}）".format(pid, e))
    for _ in range(30):
        if not _listening_pids(port):
            break
        time.sleep(0.1)
    left = _listening_pids(port)
    msg = "已结束：{}".format("、".join(done) or "无")
    if skipped:
        msg += "；没有结束：{}".format("、".join(skipped))
    msg += "。端口 {} 现在{}。".format(port, "空闲" if not left else "仍被 PID {} 占用".format(left))
    return msg


def _exec_todo_write(args):
    d = task_temp()
    items = todo_mod.load(d)
    merge = args.get("merge", True)
    if isinstance(merge, str):
        merge = merge.strip().lower() not in ("false", "0", "no")
    updated = todo_mod.apply(items, args.get("todos") or [], merge=bool(merge))
    todo_mod.save(d, updated)
    note = ""
    plan = args.get("plan")
    if isinstance(plan, str) and plan.strip():
        path = os.path.join(d, "plan.md")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(plan)
        note = "\n计划已写入 {}".format(path)
    return "待办已更新:\n" + todo_mod.render(updated) + note


def _exec_ask_user(args, input_fn):
    questions = args.get("questions") or []
    if not isinstance(questions, list) or not questions:
        return "Error: questions required"
    if input_fn is None:
        return ("Error: 当前是非交互模式，无法当场提问。"
                "请把选项写进回复正文，等用户的下一条消息。")
    answers = []
    for i, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            continue
        prompt = str(q.get("prompt") or "")
        opts = [o for o in (q.get("options") or []) if isinstance(o, dict)]
        multi = bool(q.get("allow_multiple"))
        print("\n  问题 {}: {}".format(i, prompt))
        for j, o in enumerate(opts, 1):
            print("    {}. {}".format(j, o.get("label") or o.get("id") or ""))
        print("    0. 其他（自己输入）")
        hint = "序号，多选用逗号分隔" if multi else "序号"
        try:
            raw = str(input_fn("  请选择（{}）: ".format(hint)) or "").strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
        picked = []
        if raw == "0" or raw.lower() in ("other", "其他"):
            try:
                custom = str(input_fn("  请输入: ") or "").strip()
            except (EOFError, KeyboardInterrupt):
                custom = ""
            picked.append(custom or "(空)")
        else:
            for part in raw.replace("，", ",").split(","):
                part = part.strip()
                if part.isdigit() and 1 <= int(part) <= len(opts):
                    o = opts[int(part) - 1]
                    picked.append(o.get("label") or o.get("id") or part)
                elif part:
                    picked.append(part)
            if not multi:
                picked = picked[:1]
        if not picked:
            picked = ["(未选择)"]
        answers.append("{}: {}".format(prompt, "；".join(picked)))
    if not answers:
        return "Error: 没有有效的问题"
    return "用户的选择:\n" + "\n".join(answers)


# ---------------------------------------------------------------------------
# glob / grep
# ---------------------------------------------------------------------------
def _within_workdir(path):
    wd = Path(os.path.abspath(WORK_DIR)).resolve()
    try:
        Path(path).resolve().relative_to(wd)
        return True
    except ValueError:
        return False


def _expand_braces(pat):
    m = re.match(r"^(.*)\{([^}]+)\}(.*)$", pat or "")
    if not m:
        return [pat]
    return [m.group(1) + p.strip() + m.group(3) for p in m.group(2).split(",")]


def _glob_match(rel, name, pattern):
    rel = rel.replace("\\", "/")
    for pat in _expand_braces(pattern):
        pat = (pat or "").replace("\\", "/")
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat):
            return True
        if pat.startswith("**/"):
            rest = pat[3:]
            if fnmatch.fnmatch(name, rest) or fnmatch.fnmatch(rel, rest):
                return True
            if "/" in rel and fnmatch.fnmatch(rel.split("/")[-1], rest):
                return True
    return False


def _iter_work_files(root, skip_temp=False):
    """遍历工作目录内的文件，yield (Path, 相对工作目录的路径, 文件名)。root 是单个文件时只 yield 它。"""
    root = Path(root)
    wd = Path(os.path.abspath(WORK_DIR)).resolve()

    def _rel(p):
        try:
            return str(p.resolve().relative_to(wd)).replace("\\", "/")
        except ValueError:
            return None

    if root.is_file():
        rel = _rel(root)
        if rel is not None:
            yield root, rel, root.name
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in _SKIP_DIRS and not (skip_temp and d == "temp" and Path(dirpath).resolve() == wd)]
        for fn in filenames:
            p = Path(dirpath) / fn
            rel = _rel(p)
            if rel is not None:
                yield p, rel, fn


def _exec_glob(args):
    pattern = (args.get("pattern") or "").strip()
    if not pattern:
        return "Error: pattern required"
    base = _resolve_path(args.get("path") or WORK_DIR)
    if not _within_workdir(base):
        return "Error: path outside working directory"
    if not base.exists():
        return f"Error: Not found: {base}"
    hits = []
    for _p, rel, name in _iter_work_files(base):
        if _glob_match(rel, name, pattern):
            hits.append(rel)
            if len(hits) >= GLOB_MAX:
                break
    if not hits:
        return "(no matches)"
    out = "\n".join(hits)
    if len(hits) >= GLOB_MAX:
        out += f"\n... (truncated at {GLOB_MAX})"
    return out


# grep 默认搜所有文本文件；这些扩展名一看就是二进制，直接跳过
_BINARY_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".svgz", ".pdf", ".zip", ".7z", ".rar",
    ".gz", ".tar", ".xlsx", ".xlsm", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".db", ".sqlite",
    ".sqlite3", ".exe", ".dll", ".pyd", ".so", ".pyc", ".whl", ".woff", ".woff2", ".ttf", ".otf",
    ".eot", ".mp3", ".mp4", ".wav", ".avi", ".mov", ".bin", ".dat", ".bak",
})


def _exec_grep(args):
    raw = args.get("pattern")
    if raw is None or str(raw) == "":
        return "Error: pattern required"
    raw = str(raw)
    try:
        rx = re.compile(raw)
    except re.error:
        rx = re.compile(re.escape(raw))
    gpat = args.get("glob")
    base = _resolve_path(args.get("path") or WORK_DIR)
    if not _within_workdir(base):
        return "Error: path outside working directory"
    if not base.exists():
        return f"Error: Not found: {base}"
    single = base.is_file()
    # 从工作目录根往下搜时跳过 temp/（任务草稿、网页存档、日志），点名 temp 里的路径时照搜
    skip_temp = Path(base).resolve() == Path(os.path.abspath(WORK_DIR)).resolve()
    lines = []
    for p, rel, name in _iter_work_files(base, skip_temp=skip_temp):
        if not single:
            if gpat:
                if not _glob_match(rel, name, gpat):
                    continue
            elif p.suffix.lower() in _BINARY_EXTS:
                continue
        try:
            if p.stat().st_size > 2_000_000:
                continue
            data = p.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:4096]:
            continue
        text = _decode_bytes(data)
        nfile = 0
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                lines.append(f"{rel}:{i}:{line[:200]}")
                nfile += 1
                if nfile >= GREP_PER_FILE or len(lines) >= GREP_MAX:
                    break
        if len(lines) >= GREP_MAX:
            break
    return "\n".join(lines) if lines else "(no matches)"


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _decode_bytes(data):
    """按 utf-8 → gb18030 → locale → replace 解码子进程输出。"""
    if not data:
        return ""
    encodings = ["utf-8", "gb18030"]
    pref = locale.getpreferredencoding(False)
    if pref and pref.lower() not in ("utf-8", "utf8", "gb18030"):
        encodings.append(pref)
    for enc in encodings:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _read_text(path):
    """按 utf-8 → gb18030 → locale 默认读取，返回 (text, encoding)。"""
    encodings = ["utf-8", "gb18030"]
    pref = locale.getpreferredencoding(False)
    if pref and pref.lower() not in ("utf-8", "utf8", "gb18030"):
        encodings.append(pref)
    for enc in encodings:
        try:
            return path.read_text(encoding=enc), enc
        except UnicodeDecodeError:
            continue
        except PermissionError:
            raise
    return path.read_text(encoding="utf-8", errors="replace"), "utf-8"
