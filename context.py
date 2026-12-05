#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
context.py — 上下文窗口与压缩（叶子模块，零本地依赖）

只追加：未到阈值时把完整轨迹发给模型，请求前缀稳定，缓存能命中。
到阈值才压缩一次，结果作为 marker 消息追加进轨迹（可存盘、可恢复）。

要点：
- 估算：优先用上一次接口返回的真实 prompt_tokens 作锚点，只对之后新增的消息做粗估。
  粗估按 ASCII / 非 ASCII 分开算，并计入要回传的思考链。
- 思考回传：当前回合的 assistant 思考从新到旧在字符预算内回传，最新一条超预算时只回传首尾节选。
- 压缩：单个长任务（一条用户消息 + 上百轮工具调用）也能压。用户当前请求原文固定在摘要后面，
  不再因为要保留它而保留它之后的全部内容。
- 摘要：能放下时在现有窗口末尾追加压缩指令（前缀相同，缓存命中，摘要模型看得到全文）；
  放不下（例如已经超限）时退回渲染节选；摘要模型不可用时用程序兜底。

依赖注入 llm_chat_fn，不 import llm。
"""
import json


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
TRANSCRIPT_TOOL_MAX_CHARS = 20000   # 轨迹里单条 tool / write content 上限
COMPACT_MARK = "context_compaction"  # marker 消息的 name
SUMMARY_NAME = "context_summary"     # 窗口里渲染出的摘要消息的 name
NOTE_NAME = "agent_note"             # 程序插入的提示（续写、空回复提醒等），不算用户回合
COMPACT_SUMMARY_MAX = 7000           # 摘要正文上限（字符）
COMPACT_INPUT_MAX = 90000            # 渲染节选喂给摘要模型的上限（字符）
COMPACT_MIN_GAIN = 2000              # 能省下的估算 token 少于这个数就不值得调一次摘要
TASK_PIN_MAX = 6000                  # 固定在摘要后的用户原话上限（字符）
REASONING_KEEP_CHARS = 12000         # 当前回合回传思考的默认字符预算
IMAGE_PART_TOKENS = 800              # 多模态图片的粗估

_INTERNAL_USER_NAMES = (COMPACT_MARK, SUMMARY_NAME, NOTE_NAME)


# ---------------------------------------------------------------------------
# 估算
# ---------------------------------------------------------------------------
def text_tokens(s) -> float:
    """粗估一段文本的 token。ASCII 约 3.3 字符/token，中文等非 ASCII 约 0.7 token/字。"""
    if not s:
        return 0.0
    if not isinstance(s, str):
        s = str(s)
    n = len(s)
    extra = len(s.encode("utf-8", "replace")) - n   # 非 ASCII 多出来的字节数
    wide = extra // 2                                # CJK 每字 3 字节，多 2 字节
    return (n - wide) / 3.3 + wide * 0.7


def reasoning_text(m) -> str:
    """消息里的思考全文：优先 reasoning_details，其次 reasoning_content。"""
    det = m.get("reasoning_details")
    if isinstance(det, list) and det:
        parts = []
        for it in det:
            if isinstance(it, dict):
                t = it.get("text") or it.get("summary") or ""
                if isinstance(t, str):
                    parts.append(t)
        if parts:
            return "".join(parts)
    rc = m.get("reasoning_content")
    return rc if isinstance(rc, str) else ""


def message_tokens(m) -> float:
    t = 4.0
    c = m.get("content")
    if isinstance(c, str):
        t += text_tokens(c)
    elif isinstance(c, list):
        for part in c:
            if isinstance(part, dict) and part.get("type") == "text":
                t += text_tokens(part.get("text") or "")
            else:
                t += IMAGE_PART_TOKENS
    tcs = m.get("tool_calls")
    if tcs:
        t += text_tokens(json.dumps(tcs, ensure_ascii=False))
    if m.get("_keep_reasoning"):
        t += text_tokens(m.get("_reasoning_send") or reasoning_text(m))
    return t


def estimate_tokens(messages) -> int:
    """无 LLM 成本的粗估。只算会发出去的部分（思考仅算标了 _keep_reasoning 的）。"""
    return max(int(sum(message_tokens(m) for m in messages)), 1)


# ---------------------------------------------------------------------------
# 用户回合
# ---------------------------------------------------------------------------
def is_real_user(m) -> bool:
    return (isinstance(m, dict) and m.get("role") == "user"
            and m.get("name") not in _INTERNAL_USER_NAMES)


def last_real_user_index(msgs, default=-1):
    for i in range(len(msgs) - 1, -1, -1):
        if is_real_user(msgs[i]):
            return i
    return default


# ---------------------------------------------------------------------------
# 思考回传
# ---------------------------------------------------------------------------
def mark_turn_reasoning(window, budget_chars=REASONING_KEEP_CHARS):
    """
    给当前回合（最后一条真实用户消息之后）的 assistant 标记要回传的思考。
    从新到旧累加，超出 budget_chars 就停。最新一条单独就超预算时，只回传首尾节选（纯文本）。
    只改 window 里的副本。返回回传的思考字符数。
    """
    budget = int(budget_chars or 0)
    if budget <= 0:
        return 0
    start = last_real_user_index(window) + 1
    used = 0
    for m in reversed(window[start:]):
        if m.get("role") != "assistant":
            continue
        r = reasoning_text(m)
        if not r:
            continue
        if used == 0 and len(r) > budget:
            head = budget // 3
            tail = budget - head
            m["_reasoning_send"] = r[:head] + "\n…（中间思考已省略）…\n" + r[-tail:]
            m["_keep_reasoning"] = True
            return budget
        if used + len(r) > budget:
            break
        m["_keep_reasoning"] = True
        used += len(r)
    return used


# ---------------------------------------------------------------------------
# 压缩 marker 与窗口
# ---------------------------------------------------------------------------
def is_compaction(m) -> bool:
    return isinstance(m, dict) and m.get("name") == COMPACT_MARK


def _last_marker(transcript):
    """返回 (index, marker) 或 (-1, None)。marker 必须有 covers_until 且被覆盖的消息在轨迹里。"""
    ids = {m.get("id"): i for i, m in enumerate(transcript) if m.get("id")}
    for i in range(len(transcript) - 1, -1, -1):
        m = transcript[i]
        if is_compaction(m) and m.get("covers_until") in ids:
            return i, m
    return -1, None


def live_slice(transcript):
    """返回 (marker_or_None, live_messages)：marker 之后尚未被压缩的消息（不含 marker 本身）。"""
    idx, marker = _last_marker(transcript)
    if marker is None:
        return None, [m for m in transcript if not is_compaction(m)]
    ids = {m.get("id"): i for i, m in enumerate(transcript) if m.get("id")}
    cut = ids[marker["covers_until"]]
    live = [m for j, m in enumerate(transcript) if j > cut and not is_compaction(m)]
    return marker, live


def marker_text(marker) -> str:
    """marker 渲染成发给模型的摘要正文（含固定的用户原话）。"""
    text = "【此前对话的交接摘要】\n" + (marker.get("content") or "")
    task = marker.get("task")
    if task:
        text += ("\n\n## 用户当前请求（原文，仍然有效）\n" + task)
    return text


def derive_window(transcript, system_content):
    """[system] (+ 压缩摘要) + 其后的全部消息。不修改 transcript。"""
    marker, live = live_slice(transcript)
    window = [{"role": "system", "content": system_content}]
    if marker is not None:
        window.append({"role": "user", "name": SUMMARY_NAME, "content": marker_text(marker)})
    window.extend(dict(m) for m in live)
    return window


# ---------------------------------------------------------------------------
# 摘要用的辅助
# ---------------------------------------------------------------------------
def _unit_start(messages, end_idx):
    """包含 end_idx 的完整单位起点：单条，或 assistant(tool_calls)+tools。"""
    if messages[end_idx].get("role") != "tool":
        return end_idx
    i = end_idx
    while i > 0 and messages[i].get("role") == "tool":
        i -= 1
    if messages[i].get("role") == "assistant" and messages[i].get("tool_calls"):
        return i
    return end_idx


def _tool_call_brief(tc):
    fn = tc.get("function") or {}
    name = fn.get("name") or ""
    try:
        a = json.loads(fn.get("arguments") or "{}")
    except (json.JSONDecodeError, TypeError):
        a = {}
    if not isinstance(a, dict):
        a = {}
    if name in ("read_file", "write_file", "edit_file"):
        extra = ""
        if name == "read_file" and (a.get("start_line") or a.get("end_line")):
            extra = f" [{a.get('start_line', 1)}-{a.get('end_line', '')}]"
        return f"{name} {a.get('path', '')}{extra}"
    if name in ("shell", "python"):
        body = a.get("command") or a.get("code") or ""
        return f"{name} {str(body).strip().replace(chr(10), ' ; ')[:160]}"
    if name in ("glob", "grep"):
        return f"{name} {a.get('pattern', '')}"
    return f"{name} {str(a)[:80]}"


def collect_files(msgs, files=None):
    """从工具调用里程序化统计读过/改过的文件。返回 {"read": [...], "written": [...]}。"""
    files = files or {"read": [], "written": []}
    for m in msgs:
        if m.get("role") != "assistant":
            continue
        for tc in (m.get("tool_calls") or []):
            fn = tc.get("function") or {}
            name = fn.get("name")
            try:
                a = json.loads(fn.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            p = a.get("path") if isinstance(a, dict) else None
            if not p:
                continue
            key = "read" if name == "read_file" else ("written" if name in ("write_file", "edit_file") else None)
            if key and p not in files[key]:
                files[key].append(p)
    for k in files:
        files[k] = files[k][-40:]
    return files


def format_files(files):
    r = ", ".join(files.get("read") or []) or "无"
    w = ", ".join(files.get("written") or []) or "无"
    return f"## 文件清单（程序统计）\n读过: {r}\n写/改过: {w}"


def _render_for_summary(prev_summary, old_slice):
    """把待压缩的历史渲染成文本，供摘要模型阅读。每条限长，总量封顶。"""
    out = []
    if prev_summary:
        out.append("【更早的摘要（请并入新摘要，勿丢信息）】\n" + prev_summary[:COMPACT_SUMMARY_MAX])
    for m in old_slice:
        role = m.get("role")
        c = m.get("content")
        if isinstance(c, list):
            c = "[多模态内容]"
        c = c if isinstance(c, str) else ""
        if role == "user":
            out.append("用户: " + c[:1500])
        elif role == "assistant":
            # 模型的结论常常只写在思考里（读完文件直接调下一个工具），取思考末尾
            r = reasoning_text(m).strip()
            if r:
                out.append("  思考末尾: " + r[-600:].replace("\n", " "))
            if c.strip():
                out.append("助手: " + c.strip()[:1000])
            for tc in (m.get("tool_calls") or []):
                out.append("  调用: " + _tool_call_brief(tc))
        elif role == "tool":
            out.append("  结果: " + c.strip().replace("\n", " ")[:800])
    text = "\n".join(out)
    if len(text) > COMPACT_INPUT_MAX:
        head = text[: COMPACT_INPUT_MAX // 3]
        tail = text[-(COMPACT_INPUT_MAX * 2 // 3):]
        text = head + "\n…（中间部分略）…\n" + tail
    return text


def fallback_summary(prev_summary, old_slice):
    """摘要模型不可用时的程序化兜底：用户目标 + 最近动作。"""
    users = [m for m in old_slice if is_real_user(m) and isinstance(m.get("content"), str)]
    lines = []
    if prev_summary:
        lines.append(prev_summary[:3000])
    lines.append("## 用户消息（原文节选）")
    for m in users[-8:]:
        lines.append("- " + m["content"].strip().replace("\n", " ")[:300])
    acts = []
    for m in old_slice:
        if m.get("role") == "assistant":
            for tc in (m.get("tool_calls") or []):
                acts.append(_tool_call_brief(tc))
    lines.append("## 最近的动作（摘要模型不可用，仅列调用）")
    for a in acts[-40:]:
        lines.append("- " + a)
    text = "\n".join(lines)
    return text[:COMPACT_SUMMARY_MAX]


COMPACT_PROMPT = """你在为一个命令行 agent 压缩对话历史。请输出"交接摘要"：另一个模型只看这份摘要加最近的消息，就能无缝接着干活，不用重读文件、不用重做已完成的事。

要求：
- 具体：保留路径、函数名、表名/字段名、列映射、数值、命令、端口、错误信息原文，不要写空话。
- 区分"已验证的事实"和"猜测"。
- 不要输出文件清单（系统会自动补）。
- 总长度不超过 {max_chars} 字。

按下列栏目输出（没有内容写"无"）：
## 目标
## 约束与用户已确认的决定
## 已完成
## 关键发现与踩过的坑
## 当前状态
## 下一步
## 后续还要用到的关键事实（接口约定、表结构、列映射、解析规则等）"""

_IN_PLACE_SUFFIX = """

【系统指令】上下文快满了，现在暂停任务，只做一件事：为上面的全部对话写交接摘要。
不要调用任何工具，不要继续执行任务，直接输出摘要正文。"""


def _collect_text(chunks):
    """从 llm_chat_fn 的 chunk 流里拼出正文。出错返回 ''。工具调用忽略。"""
    parts = []
    for chunk in chunks:
        t = chunk.get("type")
        if t == "text":
            parts.append(chunk.get("content") or "")
        elif t == "error":
            return ""
    return "".join(parts).strip()


def summarize_in_place(window, llm_chat_fn, tools=None):
    """在现有窗口末尾追加压缩指令。前缀与上一次请求相同，缓存命中，摘要模型看得到全文。"""
    if not llm_chat_fn or not window:
        return ""
    prompt = COMPACT_PROMPT.format(max_chars=COMPACT_SUMMARY_MAX - 1000) + _IN_PLACE_SUFFIX
    msgs = list(window) + [{"role": "user", "name": NOTE_NAME, "content": prompt}]
    try:
        text = _collect_text(llm_chat_fn(msgs, tools=tools, max_tokens=4000, think=False))
    except Exception:
        return ""
    return text[:COMPACT_SUMMARY_MAX - 800] if text else ""


def summarize_structured(prev_summary, old_slice, llm_chat_fn):
    """把历史渲染成节选再摘要（窗口放不下时用）。失败返回 ''。"""
    if not llm_chat_fn or not old_slice:
        return ""
    msgs = [
        {"role": "system", "content": COMPACT_PROMPT.format(max_chars=COMPACT_SUMMARY_MAX - 1000)},
        {"role": "user", "content": _render_for_summary(prev_summary, old_slice)},
    ]
    try:
        text = _collect_text(llm_chat_fn(msgs, max_tokens=4000, think=False))
    except Exception:
        return ""
    return text[:COMPACT_SUMMARY_MAX - 800] if text else ""


def _pinned_task(old):
    """old 里最近的用户原话。很短（如 /continue、继续）时连上一条一起带上。"""
    users = [m for m in old if is_real_user(m) and isinstance(m.get("content"), str)]
    if not users:
        return ""
    picked = [users[-1]["content"].strip()]
    if len(picked[0]) < 40 and len(users) >= 2:
        picked.insert(0, users[-2]["content"].strip())
    text = "\n---\n".join(picked)
    if len(text) > TASK_PIN_MAX:
        text = text[:TASK_PIN_MAX] + "\n…（原话过长，已截断）"
    return text


# ---------------------------------------------------------------------------
# 压缩
# ---------------------------------------------------------------------------
def compact(transcript, llm_chat_fn, keep_recent_tokens, window=None, tools=None, force=False):
    """
    对 transcript 做一次压缩。成功返回 (marker_message, info)，没有可压缩内容返回 (None, None)。
    marker 由调用方 append 进 transcript。

    参数：
        keep_recent_tokens: 尾部按完整单位保留的原文量（估算 token）
        window: 上一次实际发出的窗口（已标好思考回传）。给了就先试"原窗口追加压缩指令"。
                已经超限时传 None，直接走渲染节选。
        tools: 原窗口请求带的工具表（前缀要一致才能命中缓存）
        force: True 时省得少也压（超限后的被动压缩）
    """
    prev, live = live_slice(transcript)
    if len(live) < 3:
        return None, None

    kept_from = len(live)
    tokens = 0
    i = len(live) - 1
    while i >= 0:
        start = _unit_start(live, i)
        t = estimate_tokens(live[start:i + 1])
        if kept_from < len(live) and tokens + t > keep_recent_tokens:
            break
        tokens += t
        kept_from = start
        i = start - 1
    if kept_from < 1:
        return None, None

    old = live[:kept_from]
    tail = old[-1]
    if not tail.get("id"):
        return None, None

    prev_tokens = estimate_tokens([{"content": marker_text(prev)}]) if prev else 0
    before = estimate_tokens(live) + prev_tokens
    dropped_tokens = estimate_tokens(old)
    if not force and dropped_tokens < COMPACT_MIN_GAIN:
        return None, None

    prev_text = ((prev or {}).get("content") or "").split("\n\n## 文件清单")[0]
    method = "in_place"
    body = summarize_in_place(window, llm_chat_fn, tools) if window else ""
    if not body:
        method = "rendered"
        body = summarize_structured(prev_text, old, llm_chat_fn)
    if not body:
        method = "fallback"
        body = fallback_summary(prev_text, old)

    files = collect_files(old, dict((prev or {}).get("files") or {"read": [], "written": []}))
    files = {k: list(v) for k, v in files.items()}

    # 用户当前请求：落在被压缩段里就固定原文；还在保留段里就不用重复
    task = _pinned_task(old) if last_real_user_index(live[kept_from:]) < 0 else ""
    if not task and prev is not None and last_real_user_index(live) < 0:
        task = prev.get("task") or ""

    marker = {
        "role": "user",
        "name": COMPACT_MARK,
        "content": body + "\n\n" + format_files(files),
        "covers_until": tail["id"],
        "files": files,
    }
    if task:
        marker["task"] = task
    after = estimate_tokens(live[kept_from:]) + estimate_tokens([{"content": marker_text(marker)}])
    return marker, {"before": before, "after": after, "dropped": len(old),
                    "method": method, "kept_tokens": int(tokens)}
