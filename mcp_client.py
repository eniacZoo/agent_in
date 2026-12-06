#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mcp_client.py — MCP（Model Context Protocol）客户端，只用标准库

把外部 MCP 服务器的工具接成 agent 的工具（名字 mcp__<服务器>__<工具>）。两种连接方式：
  - 本地进程（stdio）：{"command": "python", "args": ["${AGENT_HOME}/mcp_servers/mail_mock.py"]}
  - HTTP（Streamable HTTP）：{"url": "http://内网地址/mcp", "headers": {"Authorization": "Bearer ..."}}

配置写在 agent_config.json：
  "mcp": {"servers": {
      "mail": {"command": "python", "args": ["${AGENT_HOME}/mcp_servers/mail_mock.py"],
               "enabled": false, "auto_approve": ["list_*", "read_*", "search_*"]}
  }}
  enabled=true 的服务器启动时自动连接；其余用 /mcp on 名称 连接。

规矩：
  - 工具标了 readOnlyHint，或名字匹配 auto_approve，才算只读、直接执行；其余（发邮件、改数据）每次都请用户确认，
    不分 SAFE_MODE；不交互的单次任务里一律拒绝。规划模式里只放只读工具。
  - 参数定义里数组参数排到整数参数前面（OpenRouter 上部分 Qwen 节点会丢掉跟在整数后面的数组参数）。
  - 只有连上的服务器才把工具发给模型，免得工具太多冲淡小模型的注意力。
"""
import atexit
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL_VERSION = "2025-06-18"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TIMEOUT = 60
RESULT_MAX_CHARS = 10000
_SERVERS = {}            # 名称 → Server（连过的）
_TOOL_INDEX = {}         # agent 里的工具名 → (服务器名, 原工具名)


class McpError(Exception):
    pass


def _client_version():
    try:
        sys.path.insert(0, HERE)
        import version
        return version.VERSION
    except Exception:
        return "0"


def _expand(s):
    s = str(s).replace("${AGENT_HOME}", HERE).replace("$AGENT_HOME", HERE)
    return os.path.expandvars(os.path.expanduser(s))


# ---------------------------------------------------------------------------
# 传输：stdio
# ---------------------------------------------------------------------------
class StdioTransport:
    """子进程的 stdin/stdout，每行一条 JSON-RPC 消息。stderr 收进环形缓冲，出错时带上。"""

    def __init__(self, command, args=None, env=None, cwd=None):
        cmd = _expand(command)
        if cmd.lower() in ("python", "python3", "py"):
            cmd = sys.executable                     # 和 agent 用同一个解释器
        argv = [cmd] + [_expand(a) for a in (args or [])]
        full_env = os.environ.copy()
        full_env.update({k: _expand(v) for k, v in (env or {}).items()})
        full_env.setdefault("PYTHONIOENCODING", "utf-8")
        flags = 0x08000000 if sys.platform == "win32" else 0      # 不弹控制台窗口
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, cwd=_expand(cwd) if cwd else None,
                                         env=full_env, creationflags=flags)
        except OSError as e:
            raise McpError("启动失败：{}（{}）".format(" ".join(argv)[:200], e))
        self._lock = threading.Lock()
        self._cv = threading.Condition()
        self._results = {}
        self._seq = 0
        self.stderr_tail = []
        self.closed = False
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg):
                with self._cv:
                    self._results[msg["id"]] = msg
                    self._cv.notify_all()
        with self._cv:
            self.closed = True
            self._cv.notify_all()

    def _read_err(self):
        for raw in self.proc.stderr:
            self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip())
            del self.stderr_tail[:-20]

    def _send(self, msg):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError as e:
                raise McpError("服务器进程已退出（{}）{}".format(e, self._err_hint()))

    def _err_hint(self):
        return "；stderr：" + " | ".join(self.stderr_tail[-3:]) if self.stderr_tail else ""

    def request(self, method, params=None, timeout=DEFAULT_TIMEOUT):
        with self._lock:
            self._seq += 1
            mid = self._seq
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        end = time.time() + timeout
        with self._cv:
            while mid not in self._results:
                if self.closed:
                    raise McpError("服务器进程已退出{}".format(self._err_hint()))
                left = end - time.time()
                if left <= 0:
                    raise McpError("{} 超过 {} 秒没有响应".format(method, timeout))
                self._cv.wait(min(left, 0.5))
            resp = self._results.pop(mid)
        if "error" in resp:
            e = resp["error"] or {}
            raise McpError("{}：{}".format(e.get("code"), e.get("message")))
        return resp.get("result") or {}

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                                   capture_output=True)
                else:
                    self.proc.kill()


# ---------------------------------------------------------------------------
# 传输：Streamable HTTP
# ---------------------------------------------------------------------------
def _opener_for(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


class HttpTransport:
    """POST 一条 JSON-RPC；服务器回 application/json 或 text/event-stream（SSE），都认。"""

    def __init__(self, url, headers=None):
        self.url = _expand(url)
        self.headers = {k: _expand(v) for k, v in (headers or {}).items()}
        self.session_id = None
        self.protocol = None
        self._seq = 0
        self._opener = _opener_for(self.url)

    def _post(self, msg, timeout):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        h.update(self.headers)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.protocol:
            h["MCP-Protocol-Version"] = self.protocol
        req = urllib.request.Request(self.url, data=json.dumps(msg, ensure_ascii=False).encode("utf-8"),
                                     headers=h, method="POST")
        try:
            return self._opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            hint = "（认证失败，检查 headers 里的令牌）" if e.code in (401, 403) else ""
            raise McpError("HTTP {}{}：{}".format(e.code, hint, body))
        except (urllib.error.URLError, OSError) as e:
            raise McpError("连不上 {}：{}".format(self.url, getattr(e, "reason", e)))

    def request(self, method, params=None, timeout=DEFAULT_TIMEOUT):
        self._seq += 1
        mid = self._seq
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        resp = self._post(msg, timeout)
        sid = resp.headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = sid
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            data = self._read_sse(resp, mid)
        else:
            raw = resp.read().decode("utf-8", "replace")
            try:
                data = json.loads(raw) if raw.strip() else {}
            except ValueError:
                raise McpError("服务器返回的不是 JSON：" + raw[:200])
            if isinstance(data, list):        # 批量响应里挑出自己的
                data = next((d for d in data if isinstance(d, dict) and d.get("id") == mid), {})
        if "error" in data:
            e = data["error"] or {}
            raise McpError("{}：{}".format(e.get("code"), e.get("message")))
        return data.get("result") or {}

    @staticmethod
    def _read_sse(resp, mid):
        buf = []
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                buf.append(line[5:].lstrip())
                continue
            if line == "" and buf:
                try:
                    msg = json.loads("\n".join(buf))
                except ValueError:
                    msg = None
                buf = []
                if isinstance(msg, dict) and msg.get("id") == mid and ("result" in msg or "error" in msg):
                    return msg
        raise McpError("事件流结束了也没收到结果")

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._post(msg, 15).read()
        except McpError:
            pass

    def close(self):
        if not self.session_id:
            return
        h = dict(self.headers, **{"Mcp-Session-Id": self.session_id})
        try:
            self._opener.open(urllib.request.Request(self.url, headers=h, method="DELETE"), timeout=5).read()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 服务器
# ---------------------------------------------------------------------------
class Server:
    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg or {}
        self.transport = None
        self.tools = []
        self.info = {}
        self.error = ""

    @property
    def connected(self):
        return self.transport is not None

    @property
    def timeout(self):
        try:
            return float(self.cfg.get("timeout") or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT

    def target(self):
        if self.cfg.get("url"):
            return _expand(self.cfg["url"])
        return " ".join([str(self.cfg.get("command") or "")] + [_expand(a) for a in self.cfg.get("args") or []])[:160]

    def connect(self):
        self.close()
        if self.cfg.get("url"):
            t = HttpTransport(self.cfg["url"], self.cfg.get("headers"))
        elif self.cfg.get("command"):
            t = StdioTransport(self.cfg["command"], self.cfg.get("args"), self.cfg.get("env"), self.cfg.get("cwd"))
        else:
            raise McpError("配置里要有 command（本地进程）或 url（HTTP）")
        try:
            init = t.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agent_in", "version": _client_version()},
            }, timeout=min(self.timeout, 30))
            if isinstance(t, HttpTransport):
                t.protocol = init.get("protocolVersion") or PROTOCOL_VERSION
            t.notify("notifications/initialized")
            tools, cursor = [], None
            for _ in range(20):
                res = t.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=self.timeout)
                tools += res.get("tools") or []
                cursor = res.get("nextCursor")
                if not cursor:
                    break
        except Exception:
            t.close()
            raise
        allow = self.cfg.get("tools")              # 可选：只接这些工具（glob）
        if allow:
            tools = [x for x in tools if any(fnmatch.fnmatch(x.get("name", ""), p) for p in allow)]
        self.transport = t
        self.info = init.get("serverInfo") or {}
        self.tools = [x for x in tools if isinstance(x, dict) and x.get("name")]
        self.error = ""

    def call(self, tool, arguments):
        if not self.transport:
            raise McpError("没连接")
        return self.transport.request("tools/call", {"name": tool, "arguments": arguments or {}}, timeout=self.timeout)

    def is_readonly(self, tool):
        ann = tool.get("annotations") or {}
        if ann.get("readOnlyHint") is True:
            return True
        return any(fnmatch.fnmatch(tool.get("name", ""), p) for p in self.cfg.get("auto_approve") or [])

    def close(self):
        if self.transport:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------
def configured():
    try:
        sys.path.insert(0, HERE)
        import config
        mcp = config.get("mcp") or {}
    except Exception:
        mcp = {}
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    return servers if isinstance(servers, dict) else {}


def _server(name):
    cfgs = configured()
    if name not in cfgs:
        return None
    srv = _SERVERS.get(name)
    if srv is None:
        srv = _SERVERS[name] = Server(name, cfgs[name])
    else:
        srv.cfg = cfgs[name]
    return srv


def connect(name):
    """连接一个服务器并注册它的工具。返回 (ok, 说明)。"""
    srv = _server(name)
    if srv is None:
        return False, "没有叫 {} 的 MCP 服务器（agent_config.json 的 mcp.servers）".format(name)
    try:
        srv.connect()
    except Exception as e:
        srv.error = str(e)[:300]
        return False, "{} 连接失败：{}".format(name, srv.error)
    _reindex()
    ro = sum(1 for t in srv.tools if srv.is_readonly(t))
    title = srv.info.get("name") or name
    return True, "{} 已连接（{}）：{} 个工具，其中只读 {} 个、会改数据要确认 {} 个".format(
        name, title, len(srv.tools), ro, len(srv.tools) - ro)


def disconnect(name):
    srv = _SERVERS.get(name)
    if not srv or not srv.connected:
        return "{} 没有连接".format(name)
    srv.close()
    _reindex()
    return "{} 已断开".format(name)


def connect_enabled():
    """启动时连接 enabled=true 的服务器。返回 [(ok, 说明)]。"""
    out = []
    for name, cfg in configured().items():
        if isinstance(cfg, dict) and cfg.get("enabled"):
            out.append(connect(name))
    return out


def status():
    rows = []
    for name, cfg in configured().items():
        srv = _SERVERS.get(name) or Server(name, cfg)
        rows.append({"name": name, "target": srv.target(), "connected": srv.connected,
                     "tools": len(srv.tools), "error": srv.error})
    return rows


def close_all():
    for srv in _SERVERS.values():
        srv.close()


atexit.register(close_all)


def _safe_name(server, tool):
    raw = "mcp__{}__{}".format(server, tool)
    name = re.sub(r"[^A-Za-z0-9_-]", "_", raw)
    if len(name) > 64:
        name = name[:55] + "_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    return name


def _reindex():
    _TOOL_INDEX.clear()
    for sname, srv in _SERVERS.items():
        if not srv.connected:
            continue
        for t in srv.tools:
            _TOOL_INDEX[_safe_name(sname, t["name"])] = (sname, t["name"])


def _normalize_schema(schema):
    """保证是 object；数组 / 对象参数排在整数、数字参数前面（绕开部分 Qwen 节点丢参的问题）。"""
    s = dict(schema) if isinstance(schema, dict) else {}
    s.pop("$schema", None)
    s["type"] = "object"
    props = s.get("properties") if isinstance(s.get("properties"), dict) else {}
    rank = {"array": 0, "object": 0, "string": 1, "boolean": 1, "integer": 2, "number": 2}

    def key(item):
        t = item[1].get("type") if isinstance(item[1], dict) else None
        return rank.get(t if isinstance(t, str) else "string", 1)
    s["properties"] = dict(sorted(props.items(), key=key))
    return s


def tool_schemas(plan_mode=False):
    """已连接服务器的工具（OpenAI function 格式）。规划模式只给只读工具。"""
    out = []
    for sname, srv in _SERVERS.items():
        if not srv.connected:
            continue
        for t in srv.tools:
            ro = srv.is_readonly(t)
            if plan_mode and not ro:
                continue
            desc = (t.get("description") or t.get("title") or t["name"]).strip()[:900]
            note = "只读" if ro else ("会改动数据、不可撤销，执行前会请用户确认" if (t.get("annotations") or {}).get(
                "destructiveHint") else "会改动数据，执行前会请用户确认")
            out.append({"type": "function", "function": {
                "name": _safe_name(sname, t["name"]),
                "description": "[MCP {}｜{}] {}".format(sname, note, desc),
                "parameters": _normalize_schema(t.get("inputSchema")),
            }})
    return out


def _format_result(res):
    parts = []
    for c in res.get("content") or []:
        if not isinstance(c, dict):
            continue
        kind = c.get("type")
        if kind == "text":
            parts.append(str(c.get("text") or ""))
        elif kind == "image":
            parts.append("[图片 {}，{} 字节 base64]".format(c.get("mimeType", ""), len(c.get("data") or "")))
        elif kind == "resource":
            r = c.get("resource") or {}
            parts.append(r.get("text") or "[资源 {}]".format(r.get("uri", "")))
        elif kind == "resource_link":
            parts.append("[链接 {} {}]".format(c.get("name", ""), c.get("uri", "")))
    if not parts and res.get("structuredContent") is not None:
        parts.append(json.dumps(res["structuredContent"], ensure_ascii=False, indent=2))
    text = "\n".join(p for p in parts if p).strip() or "(工具没有返回内容)"
    if len(text) > RESULT_MAX_CHARS:
        text = text[:RESULT_MAX_CHARS] + "\n…（结果过长，已截断）"
    return ("Error: " + text) if res.get("isError") else text


def call_tool(agent_name, args, confirm_fn=None, plan_mode=False):
    hit = _TOOL_INDEX.get(agent_name)
    if not hit:
        return "Error: 没有这个 MCP 工具：{}（服务器可能已断开，用户可用 /mcp on 名称 重连）".format(agent_name)
    sname, tname = hit
    srv = _SERVERS.get(sname)
    if not srv or not srv.connected:
        return "Error: MCP 服务器 {} 没有连接".format(sname)
    tool = next((t for t in srv.tools if t.get("name") == tname), {})
    if not srv.is_readonly(tool):
        if plan_mode:
            return "Error: 现在是规划模式（只读），{}.{} 会改动数据，批准方案后再调用".format(sname, tname)
        destructive = (tool.get("annotations") or {}).get("destructiveHint")
        shown = json.dumps(args or {}, ensure_ascii=False)
        if len(shown) > 400:
            shown = shown[:400] + "…"
        prompt = "MCP {}.{} {}，参数：{}。执行吗？".format(
            sname, tname, "会改动数据且不可撤销" if destructive else "会改动数据", shown)
        ok = bool(confirm_fn and confirm_fn(prompt))
        _audit(sname, tname, shown, ok, destructive)
        if not ok:
            return "操作被拒绝：用户没有确认 {}.{}。不要换个方式绕过，按用户意思调整后再问。".format(sname, tname)
    try:
        res = srv.call(tname, args)
    except McpError as e:
        return "Error: MCP {}.{} 调用失败：{}".format(sname, tname, e)
    return _format_result(res)


def _audit(server, tool, detail, approved, destructive):
    try:
        import audit
        audit.log_security("mcp_call", "-", "mcp__{}__{}".format(server, tool), detail[:300],
                           "HIGH" if destructive else "MEDIUM", "confirmed" if approved else "rejected",
                           "yes" if approved else "no", "mcp_write", ["mcp_write"])
    except Exception:
        pass
