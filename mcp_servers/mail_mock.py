#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mail_mock.py — 模拟邮箱 MCP 服务器（只用标准库）

拿到公司真实邮箱 MCP 之前，用它把 agent 的 MCP 功能、邮件类 skill 调通。工具和真实邮箱接口相近：
  list_messages   列出邮件（收件箱 / 已发送 / 草稿）            只读
  read_message    读一封邮件全文（顺带标为已读）                 只读
  search_messages 按关键词搜主题、正文、发件人                   只读
  create_draft    起草邮件存进草稿箱                             会改数据（要确认）
  send_message    发送邮件（这里只是放进「已发送」）             会改数据、不可撤销（要确认）

两种运行方式：
  python mail_mock.py                       stdio：agent 用 command 方式拉起（默认）
  python mail_mock.py --http 8765           HTTP：模拟内网的 MCP 服务地址 http://127.0.0.1:8765/mcp
数据存在 %TEMP%/agentin_mail_mock.json（--data 可改），第一次运行写入几封示例邮件；--reset 恢复示例。
"""
import argparse
import json
import os
import sys
import tempfile
import threading
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "mail-mock", "version": "1.0"}
_LOCK = threading.Lock()
DATA = {"path": os.path.join(tempfile.gettempdir(), "agentin_mail_mock.json")}


def _sample():
    now = datetime.now().replace(second=0, microsecond=0)
    rows = [
        ("运行管理部 王科长", "wang@bank.example", "关于本周自助设备巡检安排", "各支行：本周四前完成辖内 ATM 与智能柜员机巡检，"
         "重点检查投产满 8 年的设备，巡检表周五 12:00 前回传运行管理部。", 3, False),
        ("金融科技部 李工", "li@bank.example", "【审批】龙华支行 3 台设备调拨申请", "龙华支行申请将 0400005146 等 3 台存取款一体机调往"
         "东门支行，原因：网点业务量下降。请运管部在系统中审批，附件见调拨单。", 20, False),
        ("办公室", "office@bank.example", "会议通知：12 月经营分析会", "定于 12 月 10 日（周三）14:30 在 8 楼大会议室召开 12 月经营分析会，"
         "请各部门负责人准备本部门 1-11 月重点工作完成情况，限时 5 分钟。", 26, True),
        ("信息科技部", "it@bank.example", "系统维护通知（12 月 7 日 22:00-24:00）", "因核心系统升级，12 月 7 日 22:00-24:00 暂停"
         "自助设备跨行业务，请各网点提前张贴公告。", 30, True),
        ("龙华支行 张行长", "zhang@bank.example", "回复：低效设备清单核对", "清单中 3 台设备是关系机（公积金中心、社保局），"
         "建议剔除出低效清单，其余 7 台同意下季度撤并。", 2, False),
        ("人力资源部", "hr@bank.example", "年度培训学时提醒", "截至 11 月底，你的年度培训学时为 28 学时，距离 40 学时要求还差 12 学时，"
         "请在 12 月 20 日前完成。", 50, True),
    ]
    msgs = []
    for i, (name, addr, subject, body, hours_ago, read) in enumerate(rows, 1):
        msgs.append({"id": "m%03d" % i, "folder": "inbox", "from": "{} <{}>".format(name, addr), "to": ["me@bank.example"],
                     "cc": [], "subject": subject, "body": body, "read": read,
                     "date": (now - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M")})
    return {"messages": msgs}


def _load():
    try:
        with open(DATA["path"], encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        d = _sample()
        _save(d)
        return d


def _save(d):
    tmp = DATA["path"] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA["path"])


def _brief(m):
    return {"id": m["id"], "from": m["from"], "to": m["to"], "subject": m["subject"], "date": m["date"],
            "read": m.get("read", True), "folder": m["folder"]}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
TOOLS = [
    {"name": "list_messages", "title": "列出邮件",
     "description": "列出邮件（按时间倒序），返回 id、发件人、主题、时间、是否已读。正文用 read_message 读。",
     "inputSchema": {"type": "object", "properties": {
         "folder": {"type": "string", "enum": ["inbox", "sent", "drafts"], "description": "默认 inbox"},
         "unread_only": {"type": "boolean", "description": "只列未读"},
         "limit": {"type": "integer", "description": "最多几封，默认 20"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "read_message", "title": "读邮件",
     "description": "按 id 读一封邮件的全文，并标为已读。",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
     "annotations": {"readOnlyHint": True, "idempotentHint": True}},
    {"name": "search_messages", "title": "搜索邮件",
     "description": "在主题、正文、发件人里搜关键词（所有文件夹）。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "description": "默认 10"}}, "required": ["query"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "create_draft", "title": "起草邮件",
     "description": "起草一封邮件存进草稿箱，不会发出。回复某封邮件时带上 reply_to（原邮件 id），主题自动加「回复：」。",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "array", "items": {"type": "string"}, "description": "收件人邮箱"},
         "cc": {"type": "array", "items": {"type": "string"}},
         "subject": {"type": "string"}, "body": {"type": "string"}, "reply_to": {"type": "string"}},
         "required": ["to", "body"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "send_message", "title": "发送邮件",
     "description": "发送邮件（不可撤回）。可以直接发，也可以给 draft_id 发送已有草稿。",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "array", "items": {"type": "string"}},
         "cc": {"type": "array", "items": {"type": "string"}},
         "subject": {"type": "string"}, "body": {"type": "string"}, "draft_id": {"type": "string"}}},
     "annotations": {"readOnlyHint": False, "destructiveHint": True}},
]


def _text(obj, error=False):
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1)
    res = {"content": [{"type": "text", "text": text}]}
    if error:
        res["isError"] = True
    return res


def call_tool(name, a):
    with _LOCK:
        d = _load()
        msgs = d["messages"]
        if name == "list_messages":
            folder = a.get("folder") or "inbox"
            rows = [m for m in msgs if m["folder"] == folder and (not a.get("unread_only") or not m.get("read"))]
            rows.sort(key=lambda m: m["date"], reverse=True)
            limit = int(a.get("limit") or 20)
            return _text({"folder": folder, "total": len(rows), "messages": [_brief(m) for m in rows[:limit]]})
        if name == "read_message":
            m = next((x for x in msgs if x["id"] == a.get("id")), None)
            if not m:
                return _text("没有 id 为 {} 的邮件".format(a.get("id")), error=True)
            m["read"] = True
            _save(d)
            return _text(m)
        if name == "search_messages":
            q = str(a.get("query") or "").strip().lower()
            if not q:
                return _text("query 不能为空", error=True)
            rows = [m for m in msgs if q in (m["subject"] + m["body"] + m["from"]).lower()]
            rows.sort(key=lambda m: m["date"], reverse=True)
            return _text({"query": q, "total": len(rows), "messages": [_brief(m) for m in rows[:int(a.get("limit") or 10)]]})
        if name in ("create_draft", "send_message"):
            draft = None
            if name == "send_message" and a.get("draft_id"):
                draft = next((x for x in msgs if x["id"] == a["draft_id"] and x["folder"] == "drafts"), None)
                if not draft:
                    return _text("没有这封草稿：{}".format(a["draft_id"]), error=True)
            to = a.get("to") or (draft or {}).get("to") or []
            if isinstance(to, str):
                to = [to]
            if not to:
                return _text("需要收件人 to", error=True)
            subject = a.get("subject") or (draft or {}).get("subject") or ""
            if a.get("reply_to"):
                orig = next((x for x in msgs if x["id"] == a["reply_to"]), None)
                if orig and not subject:
                    subject = "回复：" + orig["subject"]
            body = a.get("body") or (draft or {}).get("body") or ""
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            if draft:
                draft.update({"folder": "sent", "to": to, "subject": subject, "body": body, "date": now})
                m = draft
            else:
                m = {"id": "m" + uuid.uuid4().hex[:6], "folder": "drafts" if name == "create_draft" else "sent",
                     "from": "我 <me@bank.example>", "to": to, "cc": a.get("cc") or [], "subject": subject,
                     "body": body, "read": True, "date": now}
                msgs.append(m)
            _save(d)
            verb = "已存为草稿" if m["folder"] == "drafts" else "已发送"
            return _text({"result": verb, "id": m["id"], "to": m["to"], "subject": m["subject"]})
    return None


# ---------------------------------------------------------------------------
# JSON-RPC
# ---------------------------------------------------------------------------
def handle(msg):
    """处理一条消息；通知（没有 id）返回 None。"""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    if method == "initialize":
        want = params.get("protocolVersion")
        result = {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                  "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO,
                  "instructions": "模拟邮箱：读邮件随便用；起草、发送会改数据。"}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        res = call_tool(params.get("name"), params.get("arguments") or {})
        if res is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "没有这个工具：%s" % params.get("name")}}
        result = res
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found: %s" % method}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve_stdio():
    out = sys.stdout.buffer
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle(msg)
        if resp is not None:
            out.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()


class _Http(BaseHTTPRequestHandler):
    sessions = set()

    def log_message(self, *a):
        pass

    def do_POST(self):
        if self.path.rstrip("/") != "/mcp":
            self.send_error(404)
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        sid = self.headers.get("Mcp-Session-Id")
        if isinstance(msg, dict) and msg.get("method") == "initialize":
            sid = uuid.uuid4().hex
            self.sessions.add(sid)
        elif sid not in self.sessions:
            self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "缺少或无效的 Mcp-Session-Id"}})
            return
        resp = handle(msg)
        if resp is None:
            self.send_response(202)
            self.end_headers()
            return
        self._json(200, resp, sid)

    def do_DELETE(self):
        self.sessions.discard(self.headers.get("Mcp-Session-Id"))
        self.send_response(200)
        self.end_headers()

    def _json(self, code, obj, sid=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if sid:
            self.send_header("Mcp-Session-Id", sid)
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def main():
    ap = argparse.ArgumentParser(description="模拟邮箱 MCP 服务器")
    ap.add_argument("--http", type=int, help="用 HTTP 方式在这个端口提供 /mcp")
    ap.add_argument("--data", help="数据文件路径")
    ap.add_argument("--reset", action="store_true", help="恢复示例邮件")
    a = ap.parse_args()
    if a.data:
        DATA["path"] = os.path.abspath(a.data)
    if a.reset or not os.path.exists(DATA["path"]):
        _save(_sample())
    if a.http:
        srv = _Server(("127.0.0.1", a.http), _Http)
        print("模拟邮箱 MCP：http://127.0.0.1:{}/mcp  数据：{}".format(a.http, DATA["path"]), file=sys.stderr, flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    else:
        serve_stdio()


if __name__ == "__main__":
    main()
