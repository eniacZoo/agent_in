#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ui.py — 终端 UI（只用标准库）

两档外观，布局一致：
  fancy  Windows Terminal（WT_SESSION）、VS Code 终端、非 Windows 的 TTY。
         Unicode 符号（● ⎿ ✓ ✗），diff 行带背景色。
  plain  Windows 传统控制台（conhost）、重定向输出。只用 ASCII，GBK 字体也能显示。
  AGENT_UI=fancy|plain 可强制。

布局：
  ● read_file  sales_1.csv        工具调用一行
    ⎿  第 1-301 行 / 共 301 行     结果一到几行（edit_file 显示带行号的 diff）
  ○ 思考 14s · 5.1K 字             思考默认折叠（THINK_VIEW=fold|stream|off，或 /think 切换）
  回复按行提交并渲染 Markdown：标题、加粗、行内代码、列表、引用、代码块、表格（按显示宽度对齐）。
  等待模型 / 思考中 / 生成工具参数时，当前行是一条实时状态（耗时、字数、轮次），不会再"看起来卡住"。

不再做光标回退重绘：状态行只在当前一行里用 \\r 覆盖，回复按行追加。conhost 也稳。
"""
import json
import os
import re
import shutil
import sys
import threading
import time
import unicodedata

import version


W = 58  # 旧框线宽度（plain 横幅仍用）
APP_VERSION = version.VERSION

# ---------------------------------------------------------------------------
# 环境变量
# ---------------------------------------------------------------------------
STREAM_CODE = os.environ.get("STREAM_CODE", "1") in ("1", "true", "yes")
SPINNER_ENABLED = os.environ.get("SPINNER", "1") in ("1", "true", "yes")
STREAM_DIFF = os.environ.get("STREAM_DIFF", "1") in ("1", "true", "yes")  # 兼容旧配置，已不再使用
THINK_VIEWS = ("fold", "stream", "off")
THINK_VIEW = os.environ.get("THINK_VIEW", "fold").lower()
if THINK_VIEW not in THINK_VIEWS:
    THINK_VIEW = "fold"
_STDOUT_LOCK = threading.Lock()

_COLOR_MODE = os.environ.get("COLOR", "auto")
if _COLOR_MODE == "never":
    _USE_COLOR = False
elif _COLOR_MODE == "always":
    _USE_COLOR = True
else:
    _USE_COLOR = sys.stdout.isatty()


def _enable_ansi():
    """Windows 下打开 VT100，控制台切 UTF-8 代码页；标准流重配 UTF-8，防管道下崩溃。"""
    if os.name == "nt":
        os.system("")
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            ENABLE_VIRTUAL_TERMINAL = 0x0004
            # 只开 VT100。不要开延迟换行：Win10 conhost 会把光标留在行尾。
            for handle_id in (-11, -12, -10):
                handle = k32.GetStdHandle(handle_id)
                mode = ctypes.c_uint32()
                if k32.GetConsoleMode(handle, ctypes.byref(mode)):
                    k32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL)
            k32.SetConsoleCP(65001)
            k32.SetConsoleOutputCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            # 不要传 newline="\n"：Windows 上 print 仍需写 \r\n，否则光标不回行首
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        if not sys.stdin.isatty():
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


_enable_ansi()


def _detect_fancy():
    forced = os.environ.get("AGENT_UI", "").strip().lower()
    if forced in ("fancy", "plain"):
        return forced == "fancy"
    if not sys.stdout.isatty():
        return False
    if os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM") == "vscode":
        return True
    return os.name != "nt"


FANCY = _detect_fancy()

# 东亚 Ambiguous 宽度：conhost 中文环境画 2 列；Windows Terminal / VS Code 画 1 列
_amb = os.environ.get("AGENT_AMBIGUOUS_WIDE", "")
if _amb in ("0", "1"):
    _AMBIG_WIDE = _amb == "1"
else:
    _AMBIG_WIDE = (os.name == "nt" and not os.environ.get("WT_SESSION")
                   and os.environ.get("TERM_PROGRAM") != "vscode")

# ---------------------------------------------------------------------------
# 颜色与符号
# ---------------------------------------------------------------------------
C_GRAY = "\033[90m" if _USE_COLOR else ""
C_CYAN = "\033[36m" if _USE_COLOR else ""
C_GREEN = "\033[32m" if _USE_COLOR else ""
C_YELLOW = "\033[33m" if _USE_COLOR else ""
C_RED = "\033[31m" if _USE_COLOR else ""
C_BLUE = "\033[34m" if _USE_COLOR else ""
C_MAGENTA = "\033[35m" if _USE_COLOR else ""
C_BOLD = "\033[1m" if _USE_COLOR else ""
C_ITALIC = "\033[3m" if _USE_COLOR else ""
C_RESET = "\033[0m" if _USE_COLOR else ""

if FANCY and _USE_COLOR:
    C_DIFF_DEL = "\033[38;2;247;193;193m\033[48;2;80;19;19m"
    C_DIFF_ADD = "\033[38;2;192;221;151m\033[48;2;23;52;4m"
    C_CODE = "\033[38;2;133;183;235m"
else:
    C_DIFF_DEL = C_RED
    C_DIFF_ADD = C_GREEN
    C_CODE = C_CYAN

if FANCY:
    ICO_OK, ICO_FAIL, ICO_WARN, ICO_ERR = "✓", "✗", "▲", "✗"
    ICO_TOOL, ICO_USER, ICO_AI, ICO_THINK = "●", "›", "●", "○"
    ICO_FILE, ICO_IMG, ICO_SKILL = "◇", "▣", "✦"
    G_RESULT, G_BULLET, G_RULE, G_GUTTER, G_MORE = "⎿", "•", "─", "│", "…"
    SPIN_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
else:
    # 中文 Windows 的 GBK 和老字体没有这些符号，plain 只用 ASCII
    ICO_OK, ICO_FAIL, ICO_WARN, ICO_ERR = "[+]", "[x]", "[!]", "[!!]"
    ICO_TOOL, ICO_USER, ICO_AI, ICO_THINK = "[>]", ">>", "::", ".."
    ICO_FILE, ICO_IMG, ICO_SKILL = "#", "[#]", "[*]"
    G_RESULT, G_BULLET, G_RULE, G_GUTTER, G_MORE = "->", "-", "-", "|", "..."
    SPIN_FRAMES = "|/-\\"

_VERDICT_LABEL = {
    "allow": "放行",
    "confirmed": "已确认",
    "strong_confirmed": "已确认",
    "rejected": "已拒绝",
    "blocked": "已阻断",
}


def _color(text, color):
    if not _USE_COLOR or not color:
        return text
    return f"{color}{text}{C_RESET}"


def _dim(text):
    return _color(text, C_GRAY)


def _now():
    return time.strftime("%H:%M:%S")


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------
def fmt_tokens(n):
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}".rstrip("0").rstrip(".") + "K"
    return str(n)


def fmt_elapsed(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}m"


def fmt_chars(n):
    n = int(n or 0)
    return f"{n / 1000:.1f}K" if n >= 1000 else str(n)


# ---------------------------------------------------------------------------
# 显示宽度
# ---------------------------------------------------------------------------
_ANSI_RE = re.compile(r"\033\[[0-9;?]*[A-Za-z]")


def _ch_width(ch):
    if unicodedata.combining(ch):
        return 0
    kind = unicodedata.east_asian_width(ch)
    if kind in ("W", "F"):
        return 2
    if kind == "A" and _AMBIG_WIDE:
        return 2
    return 1


def _disp_width(s):
    """字符串在终端的显示宽度（东亚宽字符按 2 列，忽略 ANSI 转义）。"""
    return sum(_ch_width(ch) for ch in _ANSI_RE.sub("", s or ""))


def _fit(s, width):
    """按显示宽度截断（纯文本，不含 ANSI）。"""
    s = s or ""
    width = max(int(width), 1)
    if _disp_width(s) <= width:
        return s
    out, w = [], 0
    limit = width - _disp_width(G_MORE)
    for ch in s:
        cw = _ch_width(ch)
        if w + cw > limit:
            break
        out.append(ch)
        w += cw
    return "".join(out) + G_MORE


def _pad(s, width):
    return s + " " * max(width - _disp_width(s), 0)


def _term_cols():
    return max(shutil.get_terminal_size((100, 30)).columns, 20)


def display_wrap_width(columns):
    """留出最后两列，避免写满行尾触发 conhost 立刻折行。"""
    return max(int(columns) - 2, 4)


def wrap_display_lines(text, width):
    """按显示宽度折行，保留原文换行。"""
    width = max(int(width), 4)
    lines = []
    for para in (text or "").split("\n"):
        if para == "":
            lines.append("")
            continue
        cur, w = "", 0
        for ch in para:
            cw = _ch_width(ch)
            if cur and w + cw > width:
                lines.append(cur)
                cur, w = ch, cw
            else:
                cur += ch
                w += cw
        if cur:
            lines.append(cur)
    return lines or [""]


def diff_line_index(old_lines, new_lines):
    """第一条不同行的下标；完全相同则返回 len(new_lines)。"""
    i = 0
    n = min(len(old_lines), len(new_lines))
    while i < n and old_lines[i] == new_lines[i]:
        i += 1
    return i


# 测试注入：(cursor_x, cursor_y, visible_rows, window_top)。保留旧接口。
_GEOM_OVERRIDE = None
_MOVE_OVERRIDE = None


def console_geom():
    """(cursor_x, cursor_y, visible_rows, window_top)。拿不到则 None。"""
    if _GEOM_OVERRIDE is not None:
        return _GEOM_OVERRIDE
    if os.name != "nt" or not sys.stdout.isatty():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class COORD(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        class SMALL_RECT(ctypes.Structure):
            _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT),
                        ("Right", wintypes.SHORT), ("Bottom", wintypes.SHORT)]

        class CSBI(ctypes.Structure):
            _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", wintypes.WORD),
                        ("srWindow", SMALL_RECT), ("dwMaximumWindowSize", COORD)]

        k32 = ctypes.windll.kernel32
        info = CSBI()
        if not k32.GetConsoleScreenBufferInfo(k32.GetStdHandle(-11), ctypes.byref(info)):
            return None
        visible = int(info.srWindow.Bottom) - int(info.srWindow.Top) + 1
        return (int(info.dwCursorPosition.X), int(info.dwCursorPosition.Y), visible, int(info.srWindow.Top))
    except Exception:
        return None


def move_console_cursor(x, y):
    if _MOVE_OVERRIDE is not None:
        return bool(_MOVE_OVERRIDE(x, y))
    if os.name != "nt" or not sys.stdout.isatty():
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class COORD(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        k32 = ctypes.windll.kernel32
        return bool(k32.SetConsoleCursorPosition(k32.GetStdHandle(-11), COORD(int(x), int(y))))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
_VT_ERASE = sys.stdout.isatty()


def _stdout_write(text):
    with _STDOUT_LOCK:
        sys.stdout.write(text)
        sys.stdout.flush()


def _say(line=""):
    _stdout_write(line + "\n")


# ---------------------------------------------------------------------------
# 实时状态行（等待模型 / 思考中 / 生成参数）
# ---------------------------------------------------------------------------
class LiveStatus:
    """当前一行的实时状态。后台线程每 0.1s 用 \\r 重画；只占一行，宽度超出就截断，不会折行。"""

    def __init__(self):
        self.enabled = bool(_VT_ERASE and SPINNER_ENABLED)
        self._label = ""
        self._detail = ""
        self._t0 = time.time()
        self._stop_ev = threading.Event()
        self._thread = None
        self._drawn = False

    def start(self, label, detail="", t0=None):
        self._label, self._detail = label, detail
        if t0 is not None:
            self._t0 = t0
        if not self.enabled or self._thread is not None:
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._run, name="live-status", daemon=True)
        self._thread.start()

    def update(self, label=None, detail=None):
        if label is not None:
            self._label = label
        if detail is not None:
            self._detail = detail

    @property
    def active(self):
        return self._thread is not None

    def _line(self, i):
        frame = SPIN_FRAMES[i % len(SPIN_FRAMES)]
        hint = "Ctrl+C 中断"
        head = f"{self._label} {fmt_elapsed(time.time() - self._t0)}"
        body = head + (f" · {self._detail}" if self._detail else "")
        room = _term_cols() - 4 - _disp_width(frame) - _disp_width(hint) - 3
        body = _fit(body, room)
        return f"  {_color(frame, C_CYAN)} {_dim(body)}  {_dim(hint)}"

    def _run(self):
        i = 0
        while not self._stop_ev.is_set():
            if Spinner._active is None:
                with _STDOUT_LOCK:
                    sys.stdout.write("\r" + self._line(i) + "\033[K")
                    sys.stdout.flush()
                    self._drawn = True
            i += 1
            self._stop_ev.wait(0.1)

    def stop(self):
        if self._thread is not None:
            self._stop_ev.set()
            self._thread.join(timeout=0.5)
            self._thread = None
        if self._drawn:
            _stdout_write("\r\033[K")
            self._drawn = False


# ---------------------------------------------------------------------------
# Markdown（按行提交）
# ---------------------------------------------------------------------------
_TABLE_SEP = re.compile(r"^\s*:?-{2,}:?\s*$")
_NUMERIC = re.compile(r"^[\s¥$€+\-]*[\d,]+(\.\d+)?\s*(%|万|亿|元|K|M)?\s*$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ORDERED = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")


def _inline(text):
    """行内：`代码`、**加粗**。其余原样（文件名里的下划线、星号不动）。"""
    parts = text.split("`")
    if len(parts) % 2 == 0:          # 反引号不成对，按原文
        parts = [text]
    out = []
    for i, seg in enumerate(parts):
        if i % 2 == 1:
            out.append(_color(seg, C_CODE))
        else:
            out.append(_BOLD_RE.sub(lambda m: _color(m.group(1), C_BOLD), seg))
    return "".join(out)


def _plain_inline(text):
    return _BOLD_RE.sub(lambda m: m.group(1), text).replace("`", "")


def _table_cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def render_table(lines):
    """Markdown 表格 → 按显示宽度对齐的行列表。放不下就返回 None（调用方原样输出）。"""
    rows = [_table_cells(x) for x in lines]
    rows = [r for r in rows if not all(_TABLE_SEP.match(c or "") for c in r)]
    if not rows:
        return None
    n = max(len(r) for r in rows)
    rows = [r + [""] * (n - len(r)) for r in rows]
    plain = [[_plain_inline(c) for c in r] for r in rows]
    widths = [max(_disp_width(r[i]) for r in plain) for i in range(n)]
    gap = "  "
    if sum(widths) + len(gap) * (n - 1) + 2 > _term_cols() - 2:
        return None
    numeric = [all(_NUMERIC.match(r[i]) or not r[i] for r in plain[1:]) and len(plain) > 1 for i in range(n)]
    out = []
    for ri, (r, pr) in enumerate(zip(rows, plain)):
        cells = []
        for i in range(n):
            pad = " " * (widths[i] - _disp_width(pr[i]))
            txt = _color(pr[i], C_BOLD) if ri == 0 else _inline(r[i])
            cells.append(pad + txt if numeric[i] and ri > 0 else txt + pad)
        out.append("  " + gap.join(cells).rstrip())
        if ri == 0:
            out.append("  " + _dim(gap.join(G_RULE * w for w in widths)))
    return out


class MarkdownStream:
    """回复流按行提交：一行收齐才套样式输出；正在写的这一行在 TTY 上原样显示（只占一行时）。"""

    def __init__(self):
        self.buf = ""
        self.in_code = False
        self.table = []
        self.started = False
        self.blank = False
        self._partial = False
        self._last_partial = 0.0

    # -- 输入 --
    def feed(self, s):
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self._commit(line)
        self._show_partial()

    def close(self):
        if self.buf:
            line, self.buf = self.buf, ""
            self._commit(line)
        self._flush_table()
        self._erase_partial()

    # -- 未完成行 --
    def _erase_partial(self):
        if self._partial:
            _stdout_write("\r\033[K")
            self._partial = False

    def _show_partial(self):
        if not _VT_ERASE or not self.buf or self.buf.lstrip().startswith("|"):
            return
        now = time.monotonic()
        if now - self._last_partial < 0.05:
            return
        self._last_partial = now
        shown = (f"{G_GUTTER} " if self.in_code else "") + self.buf
        if _disp_width(shown) >= _term_cols() - 2:
            self._erase_partial()       # 会折行，等收齐再整行输出
            return
        _stdout_write("\r" + shown + "\033[K")
        self._partial = True

    # -- 提交一行 --
    def _emit(self, text):
        self._erase_partial()
        _say(text)

    def _flush_table(self):
        if not self.table:
            return
        lines, self.table = self.table, []
        rendered = render_table(lines)
        for x in (rendered if rendered else [_inline(l) for l in lines]):
            self._emit(x)

    def _commit(self, line):
        stripped = line.strip()
        if not self.started:
            if not stripped:
                return
            self.started = True
        if self.in_code:
            if stripped.startswith("```"):
                self.in_code = False
                return
            self._emit(_dim(G_GUTTER) + " " + _color(line, C_CODE))
            return
        if stripped.startswith("|") and stripped.count("|") >= 2:
            self.table.append(line)
            self.blank = False
            return
        self._flush_table()
        if stripped.startswith("```"):
            self.in_code = True
            lang = stripped[3:].strip()
            if lang:
                self._emit(_dim(f"{G_GUTTER} {lang}"))
            return
        if not stripped:
            if not self.blank:
                self._emit("")
            self.blank = True
            return
        self.blank = False
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            self._emit(_color(_plain_inline(m.group(2)), C_BOLD + (C_CYAN if len(m.group(1)) <= 2 else "")))
            return
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            self._emit(_dim(G_RULE * min(_term_cols() - 4, 40)))
            return
        if stripped.startswith(">"):
            self._emit(_dim(G_GUTTER) + " " + _dim(_plain_inline(stripped.lstrip(">").strip())))
            return
        m = _BULLET.match(line)
        if m:
            indent = " " * len(m.group(1).expandtabs(2))
            self._emit(f"{indent}{_dim(G_BULLET)} {_inline(m.group(2))}")
            return
        m = _ORDERED.match(line)
        if m:
            self._emit(f"{m.group(1)}{_dim(m.group(2) + '.')} {_inline(m.group(3))}")
            return
        self._emit(_inline(line))


# ---------------------------------------------------------------------------
# 回合与页脚
# ---------------------------------------------------------------------------
PROMPT_TAG = ""   # 模式标记（如「规划」），显示在输入提示符前


def prompt_str():
    """交互输入提示符。"""
    tag = f"{_color('[' + PROMPT_TAG + ']', C_YELLOW)} " if PROMPT_TAG else ""
    return f"{tag}{_color('›', C_CYAN)} " if FANCY else f"  {tag}{_color('>', C_CYAN)} "


def turn_start(turn, session_id="", prompt=""):
    """回合开始。输入行本身就是用户原话，只有多行粘贴时才回显。"""
    if not FANCY:
        print(_dim(f"  {G_RULE * 2} #{turn}  {_now()} {G_RULE * 2}"))
    else:
        print()
    if prompt and "\n" in prompt:
        lines = prompt.split("\n")
        for ln in lines[:6]:
            print(_dim(f"  {G_GUTTER} ") + ln)
        if len(lines) > 6:
            print(_dim(f"  {G_GUTTER} {G_MORE} 共 {len(lines)} 行"))


def turn_header(turn, session_id=""):
    """兼容旧调用。"""
    turn_start(turn, session_id)


def turn_sep(label=""):
    if label:
        pad = max(W - 10 - _disp_width(label), 4)
        print(f"   {G_RULE * 6} {_color(label, C_CYAN)} {G_RULE * pad}")
    else:
        print("   " + G_RULE * (W - 4))


def turn_footer(usage=None, elapsed=None, rounds=0, peak=0, ctx_limit=None, cache_rate=None, cost=None):
    """回合结束一行：轮次 · 耗时 · 上下文峰值/上限 · 输入（缓存）· 输出 · 花费。"""
    bits = []
    if rounds:
        bits.append(f"{rounds} 轮")
    if elapsed is not None:
        bits.append(f"{elapsed:.1f}s")
    if peak and ctx_limit:
        bits.append(f"上下文 {fmt_tokens(peak)}/{fmt_tokens(ctx_limit)}")
    if usage:
        inp = f"输入 {fmt_tokens(usage.get('prompt_tokens', 0))}"
        if cache_rate:
            inp += f"（缓存 {cache_rate * 100:.0f}%）"
        bits.append(inp)
        bits.append(f"输出 {fmt_tokens(usage.get('completion_tokens', 0))}")
        rt = ((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
        if rt:
            bits.append(f"思考 {fmt_tokens(rt)}")
    if cost:
        bits.append(f"${cost:.4f}")
    if not bits:
        return
    print(_dim(f"  {G_RULE * 2} " + " · ".join(bits) + f" {G_RULE * 2}"))
    print()


# ---------------------------------------------------------------------------
# 工具调用展示
# ---------------------------------------------------------------------------
def _short(s, n):
    s = str(s or "").replace("\r", "").replace("\n", " ⏎ " if FANCY else " | ").strip()
    return _fit(s, n)


def _summarize_args(name, args):
    a = args if isinstance(args, dict) else {}
    if name == "read_file":
        s = str(a.get("path", "?"))
        if a.get("start_line") or a.get("end_line"):
            s += f"  L{a.get('start_line') or 1}-{a.get('end_line') or 'end'}"
        return s
    if name == "write_file":
        c = a.get("content") or ""
        n = c.count("\n") + (1 if c and not c.endswith("\n") else 0)
        return f"{a.get('path', '?')}  ({n} 行{'，追加' if str(a.get('mode')) == 'append' else ''})"
    if name == "edit_file":
        edits = a.get("edits")
        return str(a.get("path", "?")) + (f"  ({len(edits)} 处)" if isinstance(edits, list) and len(edits) > 1 else "")
    if name == "shell":
        return _short(a.get("command", "?"), 70) + ("  [后台]" if a.get("background") else "")
    if name == "python":
        code = str(a.get("code") or "")
        lines = [x for x in code.split("\n") if x.strip() and not x.strip().startswith(("import ", "from ", "#"))]
        first = lines[0].strip() if lines else (code.strip().split("\n")[0] if code.strip() else "")
        return _short(first, 56) + f"  ({code.count(chr(10)) + 1} 行)"
    if name in ("glob", "grep"):
        s = str(a.get("pattern", "?"))
        if a.get("path"):
            s += f"  in {a.get('path')}"
        if name == "grep" and a.get("glob"):
            s += f"  ({a.get('glob')})"
        return s
    if name == "job":
        return f"{a.get('action', '?')} {a.get('job_id', '')}".strip()
    if name == "todo_write":
        return f"{len(a.get('todos') or [])} 项"
    if name == "ask_user":
        qs = a.get("questions") or []
        return _short((qs[0] or {}).get("prompt", "") if qs and isinstance(qs[0], dict) else "", 50)
    if name in ("view_image",):
        return str(a.get("path", "?"))
    if name == "preview_page":
        acts = a.get("actions") or []
        return str(a.get("url", "?")) + (f"  ({len(acts)} 步交互)" if isinstance(acts, list) and acts else "")
    if name == "web_fetch":
        return str(a.get("url", "?")) + ("  [渲染]" if a.get("render") else "") + \
            (f"  → {a.get('save_as')}" if a.get("save_as") else "")
    if name == "web_search":
        return _short(a.get("query", "?"), 60)
    s = json.dumps(a, ensure_ascii=False)
    return _short(s, 60)


def tool_start(name, args):
    """工具调用一行：● 名称  参数摘要。在审批与执行之前打印。"""
    summary = _summarize_args(name, args)
    cols = _term_cols()
    summary = _fit(summary, cols - _disp_width(name) - 8)
    if FANCY:
        print(f"{_color(ICO_TOOL, C_CYAN)} {_color(name, C_BOLD)}  {_dim(summary)}")
    else:
        print(f"  {_color(ICO_TOOL, C_CYAN)} {_color(name, C_BOLD)} {summary}")


def _result_prefix(first):
    if FANCY:
        return f"  {_dim(G_RESULT)}  " if first else "     "
    return f"      {_dim(G_RESULT)} " if first else "         "


def _render_diff(diff_lines, max_lines=14):
    out = []
    old_no = new_no = 0
    width = max(min(_term_cols() - 14, 110), 20)
    changes = 0
    for line in diff_lines:
        if line.startswith(("---", "+++")):
            continue
        m = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)", line)
        if m:
            old_no, new_no = int(m.group(1)), int(m.group(2))
            if out:
                out.append(_dim("     " + ("⋮" if FANCY else ":")))
            continue
        if line.startswith("... ("):
            out.append(_dim(line))
            continue
        sign = line[:1]
        body = line[1:] if sign in ("+", "-", " ") else line
        if sign == "-":
            num, style = old_no, C_DIFF_DEL
            old_no += 1
            changes += 1
        elif sign == "+":
            num, style = new_no, C_DIFF_ADD
            new_no += 1
            changes += 1
        else:
            num, style = new_no, None
            old_no += 1
            new_no += 1
            sign = " "
        text = _fit(f"{sign} {body.expandtabs(4)}", width)
        if style and FANCY and _USE_COLOR:
            text = style + _pad(text, width) + C_RESET
        elif style:
            text = _color(text, style)
        else:
            text = _dim(text)
        out.append(f"{_dim(f'{num:>4}')} {text}")
    if len(out) > max_lines:
        rest = len(out) - max_lines
        out = out[:max_lines] + [_dim(f"     {G_MORE} 还有 {rest} 行")]
    return out


def _tail_lines(text, n, width):
    lines = [x.rstrip() for x in (text or "").split("\n") if x.strip()]
    if len(lines) > n:
        return [_dim(f"{G_MORE} 前面还有 {len(lines) - n} 行")] + [_dim(_fit(x, width)) for x in lines[-n:]]
    return [_dim(_fit(x, width)) for x in lines]


def _process_result(result):
    """解析 shell / python 结果：(exit_code, 输出正文, 耗时, 是否转入后台, 任务号)。"""
    lines = (result or "").split("\n")
    body, code, elapsed, bg, job = [], 0, "", False, ""
    for ln in lines:
        s = ln.strip()
        if s.startswith("$ ") and not body:
            continue
        m = re.match(r"^\[exit code: (-?\d+)\]$", s)
        if m:
            code = int(m.group(1))
            continue
        m = re.match(r"^\[elapsed: ([\d.]+s)\]$", s)
        if m:
            elapsed = m.group(1)
            continue
        if s.startswith("脚本留在本会话") or s.startswith("[还有 ") or s.startswith("脚本已保存"):
            continue
        if "已转入后台" in s:
            bg = True
            jm = re.search(r"任务 (\w+)", s)
            job = jm.group(1) if jm else ""
            continue
        if s.startswith("目前输出:") or s.startswith("用 job 工具") or s.startswith("action=kill"):
            continue
        body.append(ln)
    return code, "\n".join(body).strip(), elapsed, bg, job


def _result_lines(name, args, verdict, result):
    """→ (status, [行])；status: ok / err / warn。"""
    a = args if isinstance(args, dict) else {}
    r = (result or "").strip()
    width = max(_term_cols() - 12, 20)
    first = r.split("\n")[0] if r else ""
    if verdict in ("rejected", "blocked") or r.startswith("操作被拒绝"):
        return "warn", [_color(f"{_VERDICT_LABEL.get(verdict, '已拒绝')}：" + _fit(first, width - 8), C_YELLOW)]
    if r.startswith("Error"):
        msg = re.sub(r"^Error:\s*", "", first)
        lines = [_color(f"{ICO_FAIL} " + _fit(msg, width - 3), C_RED)]
        return "err", lines
    note = _dim("（已确认）") if verdict in ("confirmed", "strong_confirmed") else ""

    if name == "read_file":
        m = re.match(r"^\[(.+?) \| lines (\d+)-(\d+)/(\d+)\]", first)
        if m:
            s, e, tot = int(m.group(2)), int(m.group(3)), int(m.group(4))
            txt = f"共 {tot} 行" if (s == 1 and e == tot) else f"第 {s}-{e} 行 / 共 {tot} 行"
            if "(truncated at" in r:
                txt += "（单次最多 500 行）"
            return "ok", [_dim(txt) + note]
        return "ok", [_dim("结构摘要 · " + _fit(first, width - 10)) + note]
    if name == "write_file":
        m = re.search(r"\((\d+) lines, (\d+) bytes\)", first)
        if m:
            return "ok", [_dim(f"已写入 {m.group(1)} 行 · {fmt_chars(int(m.group(2)))} 字节") + note]
        m = re.search(r"\(\+(\d+) lines", first)
        if m:
            return "ok", [_dim(f"已追加 {m.group(1)} 行") + note]
        return "ok", [_dim(_fit(first, width)) + note]
    if name == "edit_file":
        m = re.search(r"Replaced (\d+) occurrence", first)
        head = _dim(f"已替换 {m.group(1)} 处") if m else _dim(_fit(first, width))
        diff = [x for x in r.split("\n")[1:] if x and not x.startswith("[还有 ")]
        return "ok", [head + note] + (_render_diff(diff) if STREAM_CODE else [])
    if name in ("shell", "python"):
        code, body, elapsed, bg, job = _process_result(r)
        if bg:
            lines = [_color(f"已转入后台 {job}，用 job 查看输出或停止", C_YELLOW)]
            return "warn", lines + _tail_lines(body, 3, width)
        tail = _tail_lines(body, 4, width) if body and body != "(no output)" else [_dim("（没有输出）")]
        if code:
            tail.append(_color(f"退出码 {code}", C_RED) + (_dim(f" · {elapsed}") if elapsed else ""))
        elif elapsed:
            tail[-1] = tail[-1] + _dim(f" · {elapsed}")
        return ("err" if code else "ok"), [tail[0] + note] + tail[1:]
    if name == "glob":
        if r == "(no matches)":
            return "ok", [_dim("没有匹配的文件")]
        n = len([x for x in r.split("\n") if x.strip()])
        return "ok", [_dim(f"{n} 个文件")]
    if name == "grep":
        if r == "(no matches)":
            return "ok", [_dim("没有匹配")]
        n = len([x for x in r.split("\n") if x.strip()])
        return "ok", [_dim(f"{n} 行匹配")]
    if name == "todo_write":
        items = [x for x in r.split("\n")[1:] if x.strip() and not x.startswith("计划已写入")]
        marks = {"[x]": _color(ICO_OK, C_GREEN), "[>]": _color("◐" if FANCY else "[>]", C_CYAN),
                 "[ ]": _dim("○" if FANCY else "[ ]"), "[-]": _dim("–" if FANCY else "[-]")}
        out = []
        for it in items[:10]:
            mk, rest = it[:3], it[3:].strip()
            rest = re.sub(r"^[\w.-]+:\s*", "", rest)
            styled = _dim(rest) if mk in ("[x]", "[-]") else rest
            out.append(f"{marks.get(mk, mk)} {styled}")
        return "ok", out or [_dim("待办已更新")]
    if name == "job":
        return "ok", _tail_lines(r, 4, width) or [_dim("（没有输出）")]
    if name == "web_fetch":
        if r.startswith("OK: 已下载"):
            return "ok", [_dim(_fit(first[4:], width)) + note]
        m = re.search(r"正文 (\d+) 字", r)
        title = first.replace("[网页] ", "", 1)
        return "ok", [_dim(_fit(title, width - 14) + (f" · {fmt_chars(int(m.group(1)))} 字" if m else ""))]
    if name == "web_search":
        items = re.findall(r"^\d+\. (.+)$", r, re.M)
        head = re.search(r"（(\w+)，(\d+) 条）", first)
        lines = [_dim(f"{head.group(2)} 条结果（{head.group(1)}）" if head else _fit(first, width))]
        return "ok", lines + [_dim(f"{G_BULLET} " + _fit(t, width - 2)) for t in items[:3]]
    if name == "preview_page":
        t = re.search(r"^title: (.*)$", r, re.M)
        errs = re.search(r"^console_errors: (.*)$", r, re.M)
        n_err = 0 if not errs or errs.group(1).strip() in ("[]", "") else errs.group(1).count("\",") + 1
        n_net = len(re.findall(r"^failed_requests: ", r, re.M))
        failed = re.findall(r"^step (\d+): .* FAILED", r, re.M)
        bits = [_fit((t.group(1) if t else "") or "(无标题)", width - 30)]
        if n_err:
            bits.append(_color(f"控制台错误 {n_err}", C_YELLOW))
        if n_net:
            bits.append(_color("有失败请求", C_YELLOW))
        if failed:
            bits.append(_color(f"第 {failed[0]} 步失败", C_RED))
        steps = len(re.findall(r"^step \d+:", r, re.M))
        if steps and not failed:
            bits.append(_dim(f"{steps} 步交互通过"))
        return ("warn" if (n_err or n_net or failed) else "ok"), [" · ".join(bits)]
    return "ok", [_dim(_fit(first, width)) + note]


def tool_done(name, args, verdict, result=""):
    """工具结果：⎿ 一到几行。"""
    _status, lines = _result_lines(name, args, verdict, result)
    for i, ln in enumerate(lines):
        print(_result_prefix(i == 0) + ln)


def print_tool_status(name, args, verdict, result=""):
    """兼容旧调用：等同 tool_done。"""
    tool_done(name, args, verdict, result)


def print_tool_result(result, max_lines=30):
    lines = result.split("\n") if result else ["(empty)"]
    for line in lines[:max_lines]:
        print(f"    {line}")
    if len(lines) > max_lines:
        print(f"    ... ({len(lines) - max_lines} more lines)")


def preview_code(path, content, max_lines=8):
    """write_file 执行前（审批前）预览前几行，带行号。"""
    lines = (content or "").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    width = max(min(_term_cols() - 12, 120), 20)
    for i, line in enumerate(lines[:max_lines], 1):
        print(_result_prefix(False) + _dim(f"{i:>4} ") + _fit(line.rstrip().expandtabs(4), width))
    if len(lines) > max_lines:
        print(_result_prefix(False) + _dim(f"     {G_MORE} 还有 {len(lines) - max_lines} 行"))


def preview_edit(path, old_text, new_text, context_lines=2):
    """兼容旧接口：edit_file 现在执行后显示真实 diff。"""
    diff = [f"-{x}" for x in (old_text or "").split("\n")] + [f"+{x}" for x in (new_text or "").split("\n")]
    for ln in _render_diff(["@@ -1 +1 @@"] + diff):
        print(_result_prefix(False) + ln)


# ---------------------------------------------------------------------------
# 工具执行中的转圈
# ---------------------------------------------------------------------------
class Spinner:
    """
    工具执行时的进度指示器。超过 delay 秒后才开始显示。
    工具里需要用户输入（审批）时，ui.confirm / ui.text_input 会自动暂停它，避免覆写提示行。
    """
    FRAMES = SPIN_FRAMES
    _active = None

    def __init__(self, text="executing", delay=1.5):
        self.text = text
        self.delay = delay
        self._stop_event = threading.Event()
        self._paused = threading.Event()
        self._thread = None
        self._t0 = 0
        self._last_width = 0

    def _render(self, body):
        if _VT_ERASE:
            _stdout_write("\r" + body + "\033[K")
        else:
            pad = max(self._last_width - _disp_width(body), 0)
            _stdout_write("\r" + body + " " * pad)
        self._last_width = _disp_width(body)

    def _erase_line(self):
        if self._last_width <= 0:
            return
        if _VT_ERASE:
            _stdout_write("\r\033[K")
        else:
            _stdout_write("\r" + " " * self._last_width + "\r")
        self._last_width = 0

    def pause(self):
        if not self._paused.is_set():
            self._paused.set()
            self._erase_line()
            time.sleep(0.12)

    def resume(self):
        self._paused.clear()

    def _spin(self):
        i = 0
        while not self._stop_event.is_set():
            if not self._paused.is_set() and _VT_ERASE:   # 输出不是终端时不画，免得污染重定向的日志
                elapsed = time.time() - self._t0
                if elapsed >= self.delay:
                    frame = self.FRAMES[i % len(self.FRAMES)]
                    text = _fit(self.text, _term_cols() - 24)
                    self._render(f"  {_color(frame, C_CYAN)} {_dim(text)} {_dim(fmt_elapsed(elapsed))}  "
                                 f"{_dim('Ctrl+C 中断')}")
            i += 1
            time.sleep(0.1)
        self._erase_line()

    def __enter__(self):
        self._t0 = time.time()
        self._stop_event.clear()
        self._paused.clear()
        Spinner._active = self
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        if Spinner._active is self:
            Spinner._active = None
        return False


# ---------------------------------------------------------------------------
# 流式输出
# ---------------------------------------------------------------------------
class StreamDisplay:
    """
    处理一次模型请求的流式 chunk：

        disp = StreamDisplay(show_reasoning=True, status="第 3 轮 · 上下文 21K/128K")
        for chunk in llm.chat(...):
            disp.handle(chunk)
        disp.finish()

    status 显示在实时状态行里；非 TTY 时打印成一行灰字。
    """

    def __init__(self, show_reasoning=True, status=""):
        self.view = THINK_VIEW if show_reasoning else "off"
        self.status = status
        self._t0 = time.time()
        self._live = LiveStatus()
        self._think_chars = 0
        self._think_t0 = None
        self._think_done = False
        self._think_streaming = False
        self._md = None
        self._text_buf = ""
        self._tool_chars = {}
        self._live.start("等待模型", status, t0=self._t0)
        if not self._live.enabled and status:
            _say(_dim(f"  · {status}"))

    # -- 思考 --
    def _on_reasoning(self, s):
        if self._think_t0 is None:
            self._think_t0 = time.time()
        self._think_chars += len(s)
        if self.view == "stream":
            if not self._think_streaming:
                self._live.stop()
                self._think_streaming = True
                _stdout_write(_dim(f"{ICO_THINK} "))
            _stdout_write(_color(s, C_ITALIC + C_GRAY) if _USE_COLOR else s)
        else:
            detail = f"{fmt_chars(self._think_chars)} 字" + (f" · {self.status}" if self.status else "")
            self._live.update("思考中", detail)

    def _end_think(self):
        if self._think_t0 is None or self._think_done:
            return
        self._think_done = True
        secs = time.time() - self._think_t0
        if self.view == "stream":
            _stdout_write("\n")
        elif self.view == "fold":
            restart = self._live.active
            self._live.stop()
            lead = "" if FANCY else "  "
            _say(_dim(f"{lead}{ICO_THINK} 思考 {fmt_elapsed(secs)} · {fmt_chars(self._think_chars)} 字"))
            if restart:
                self._live.start("等待模型", self.status)

    # -- 正文 --
    def _on_text(self, s):
        if self._md is None:
            if not s.strip():
                return
            self._end_think()
            self._live.stop()
            self._md = MarkdownStream()
            s = s.lstrip("\n")
        self._text_buf += s
        self._md.feed(s)

    def _close_text(self):
        if self._md is not None:
            self._md.close()
            self._md = None

    # -- 工具参数生成中 --
    def _on_tool_progress(self, chunk):
        self._end_think()
        self._close_text()
        idx = chunk.get("index", 0)
        self._tool_chars[idx] = int(chunk.get("chars") or 0)
        name = chunk.get("name") or "工具"
        detail = f"{fmt_chars(sum(self._tool_chars.values()))} 字"
        if len(self._tool_chars) > 1:
            detail = f"{len(self._tool_chars)} 个调用 · " + detail
        self._live.start(f"生成 {name} 参数", detail)
        self._live.update(f"生成 {name} 参数", detail)

    def handle(self, chunk):
        ctype = chunk.get("type")
        if ctype == "reasoning":
            self._on_reasoning(chunk.get("content") or "")
        elif ctype == "text":
            self._on_text(chunk.get("content") or "")
        elif ctype == "tool_progress":
            self._on_tool_progress(chunk)
        elif ctype == "tool_call":
            self._end_think()
            self._close_text()
            self._live.stop()
        elif ctype == "error":
            self._end_think()
            self._close_text()
            self._live.stop()
            print_error(chunk.get("content") or "模型请求失败")

    def finish(self):
        self._end_think()
        self._close_text()
        self._live.stop()
        return self._text_buf.strip()

    @staticmethod
    def _summarize_args(name, args):
        return " " + _summarize_args(name, args)


# ---------------------------------------------------------------------------
# 交互提示
# ---------------------------------------------------------------------------
def _pause_spinner():
    sp = Spinner._active
    if sp is not None:
        sp.pause()


def _resume_spinner():
    sp = Spinner._active
    if sp is not None:
        sp.resume()


LAST_CONFIRM_RAW = ""


def confirm(prompt):
    """用户确认，返回 True/False。空回车再问一次；实际输入记在 LAST_CONFIRM_RAW。
    输入前暂停 spinner，否则动画会覆写 [y/N] 提示和回显。"""
    global LAST_CONFIRM_RAW
    warn_icon = _color(ICO_WARN, C_YELLOW)
    _pause_spinner()
    raw = ""
    try:
        for attempt in range(2):
            hint = "[y/N]" if attempt == 0 else "[y/N]（空回车再问一次）"
            try:
                raw = input("  {} {} {}: ".format(warn_icon, prompt, hint)).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                raw = ""
                LAST_CONFIRM_RAW = raw
                confirm.last_answer = raw
                return False
            LAST_CONFIRM_RAW = raw
            confirm.last_answer = raw
            if raw:
                break
            if attempt == 0:
                print("  空输入，请再确认一次（y 同意 / n 拒绝）")
        return raw.lower() in ("y", "yes")
    finally:
        _resume_spinner()


def text_input(prompt=""):
    """input() 包装：输入期间暂停 spinner（强确认键入 token 时用）。"""
    _pause_spinner()
    try:
        return input(prompt)
    finally:
        _resume_spinner()


def print_warning(msg):
    print("  {} {}".format(_color(ICO_WARN, C_YELLOW), msg))


def print_error(msg):
    print("  {} {}".format(_color(ICO_ERR, C_RED), _color(msg, C_RED) if FANCY else msg))


def print_note(msg):
    """灰色的一行过程说明（压缩中、重试中等）。"""
    print("  {}".format(_dim(msg)))


def print_compaction(info):
    """压缩结果：前后 token、摘要方式。"""
    before = fmt_tokens(int(info.get("before") or 0))
    after = fmt_tokens(int(info.get("after") or 0))
    method = {"in_place": "原窗口摘要", "rendered": "节选摘要", "fallback": "程序兜底"}.get(
        info.get("method"), info.get("method") or "")
    print_note(f"{ICO_FILE} 上下文已压缩 {before} -> {after}（{method}，折叠 {info.get('dropped', 0)} 条）")


def print_image_loaded(path, size_kb):
    print(_result_prefix(False) + _dim(f"{ICO_IMG} {os.path.basename(path)} ({size_kb}KB)"))


# ---------------------------------------------------------------------------
# 横幅 & 汇总
# ---------------------------------------------------------------------------
def print_banner(model, base_url, work_dir, show_reasoning, safe_mode=None,
                 context_limit=None, capability=None, connected=None,
                 thinking=None):
    if FANCY:
        print()
        head = [_color(f"agent_in {version.display()}", C_BOLD), _color(str(model), C_CYAN)]
        if thinking:
            head.append(f"思考 {thinking}")
        if context_limit:
            head.append(f"窗口 {fmt_tokens(context_limit)}")
        print("  " + _dim(" · ").join(head))
        tail = [_dim(str(work_dir))]
        if safe_mode is not None:
            tail.append(_dim("SAFE_MODE " + ("开" if safe_mode else "关")))
        if capability:
            tc = capability.get("tool_call")
            vi = capability.get("vision")
            tail.append(_dim("看图 " + ("可" if vi else ("否" if vi is False else "?"))))
            if tc is False:
                tail.append(_color("不支持工具调用", C_YELLOW))
        if connected is False:
            tail.append(_color("未连接", C_RED))
        tail.append(_dim("/help 查看命令"))
        print("  " + _dim(" · ").join(tail))
        print()
        return
    print()
    print(f"  {'=' * W}")
    print(f"   {_color('agent_in', C_BOLD)} — 离线命令行 Agent  {version.VERSION} {version.CODENAME}")
    print(f"   {'-' * W}")
    print(f"   Model      : {model}")
    print(f"   Base URL   : {base_url}")
    print(f"   Work Dir   : {work_dir}")
    if context_limit:
        print(f"   Context    : {fmt_tokens(context_limit)}")
    print(f"   Reasoning  : {'ON' if show_reasoning else 'OFF'} ({THINK_VIEW})")
    if safe_mode is not None:
        print(f"   SAFE_MODE  : {'ON' if safe_mode else 'OFF'}")
    if connected is not None:
        print(f"   Connected  : {'yes' if connected else 'DISCONNECTED'}")
    if thinking:
        print(f"   Think      : {thinking}")
    if capability:
        tc = capability.get("tool_call")
        vi = capability.get("vision")
        tc_s = "yes" if tc else ("no" if tc is False else "?")
        vi_s = "yes" if vi else ("no" if vi is False else "?")
        print(f"   Caps       : tool_call {tc_s}  vision {vi_s}")
    print(f"  {'=' * W}")
    print()
    print("   命令: /quit 退出 | /new 新会话 | /help 帮助")
    print()


def print_summary(turns, total_prompt, total_completion):
    print()
    print(_dim(f"  {G_RULE * 2} 会话结束 · {turns} 个回合 · 输入 {fmt_tokens(total_prompt)} · "
               f"输出 {fmt_tokens(total_completion)} {G_RULE * 2}"))


def print_help():
    print()
    rows = [
        ("/quit, /exit, /q", "退出"),
        ("/new", "新会话"),
        ("/sessions", "最近会话"),
        ("/resume [id]", "恢复会话"),
        ("/save", "保存当前会话"),
        ("/status", "token / SAFE_MODE / 上下文"),
        ("/history", "当前路径最近消息"),
        ("/tree", "会话树"),
        ("/fork [id]", "把叶设到某条消息，下一句分叉"),
        ("/config", "当前配置"),
        ("/provider [name]", "切换 provider"),
        ("/model [provider] [low|medium|xhigh]", "切换模型 / 思考强度"),
        ("/think [fold|stream|off]", "思考显示：折叠成一行 / 流式全文 / 不显示"),
        ("/plan [任务]", "规划模式：只读摸底 → 追问 → 出方案，批准后自动执行；/plan off 退出，/plan show 看已批准方案"),
        ("/mcp [on|off 名称]", "MCP 服务器：列出、连接、断开（配置在 agent_config.json 的 mcp.servers）"),
        ("/dir [路径|-]", "查看 / 切换工作目录（- 切回上一个）"),
        ("/probe [force]", "探测模型能力"),
        ("/memory", "查看记忆"),
        ("/memory add <text>", "追加记忆"),
        ("/memory del <kw>", "删除匹配记忆"),
        ("/memory clear", "清空记忆"),
        ("/ls skills", "列出流程 md 与脚本 skill"),
        ("/read-skill [name]", "打印 markdown 流程（read_file 的糖）"),
        ("/use <name> [path]", "手动执行脚本 skill"),
        ("/del <name>", "删除脚本 skill"),
        ("/logs [n]", "最近日志"),
        ("/continue", "从交接摘要接着做被打断的任务"),
        ("/clean [list|now]", "清理过期临时文件（now=连当前会话，含 run/ 脚本）"),
        ("/debug on|off|report", "长链路交互记录"),
        ("/paste", "多行粘贴（单独一行 . 结束）"),
        ("/help", "显示本帮助"),
    ]
    width = max(_disp_width(k) for k, _ in rows) + 2
    for k, v in rows:
        print(f"  {_color(_pad(k, width), C_CYAN)}{_dim(v)}")
    print()
