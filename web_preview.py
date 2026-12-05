#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
固定页面验收。由 preview_page 工具调用，不要在任务里改这个文件。

  python web_preview.py <url> <输出目录> [spec.json]

只用标准库 + 系统里的 Edge（或 Chrome）：无头启动浏览器，通过 DevTools 协议（CDP，WebSocket）驱动。
不依赖 Playwright / greenlet，任何 Python 版本都能跑。

spec.json：{"actions": [...], "wait_ms": 800}
  - 页面 load 后等网络空闲（最多 5 秒）和 wait_ms，图表动画画完再截图
  - actions 只在桌面视口执行，执行完再截桌面图；手机视口重新打开页面直接截图
  - 支持的步骤：click / fill / press / select / check / hover / wait / wait_for / scroll / drag / eval
  - 页面弹出的 alert / confirm / prompt 自动点确定（prompt 填步骤里的 "prompt" 值），并记进 dialogs
  - 返回标题、可见文字、控制台错误、失败的网络请求（4xx/5xx 与请求失败）、每一步的结果
"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STOP = "报告原因并停止。不要安装浏览器，不要另写验收脚本。"
STEP_TIMEOUT = 8.0
NAV_TIMEOUT = 20.0
IDLE_MAX = 5.0
SHOT_MAX_H = 6000
DEFAULT_PROMPT = "自动验收"


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def edge_missing_message():
    return "本机没有 Edge / Chrome（可设环境变量 AGENT_EDGE 指向 msedge.exe）。" + STOP


def connection_message(url):
    return "页面没打开：{} 先确认服务在听这个端口（本地文件确认路径存在）。{}".format(url, STOP)


def load_spec(path):
    if not path:
        return {"actions": [], "wait_ms": 800}
    try:
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, ValueError):
        return {"actions": [], "wait_ms": 800}
    acts = spec.get("actions") or []
    try:
        wait_ms = max(0, min(int(spec.get("wait_ms", 800) or 0), 10000))
    except (TypeError, ValueError):
        wait_ms = 800
    return {"actions": acts if isinstance(acts, list) else [], "wait_ms": wait_ms}


def find_browser():
    sys.path.insert(0, HERE)
    try:
        import web
        return web.find_edge()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 最小 WebSocket 客户端（RFC 6455，只连本机 DevTools）
# ---------------------------------------------------------------------------
class WSClosed(Exception):
    pass


class WebSocket:
    def __init__(self, url, timeout=10.0):
        if not url.startswith("ws://"):
            raise ValueError("只支持 ws:// 地址：" + url)
        rest = url[5:]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET /{} HTTP/1.1\r\nHost: {}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: {}\r\nSec-WebSocket-Version: 13\r\n\r\n").format(path, hostport, key)
        self.sock.sendall(req.encode("ascii"))
        self.buf = bytearray()
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WSClosed("握手时连接被关闭")
            self.buf += chunk
        head, _, rest_bytes = bytes(self.buf).partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise WSClosed("握手失败：" + head[:120].decode("latin-1"))
        self.buf = bytearray(rest_bytes)

    def _read_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise WSClosed("连接被关闭")
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _send_frame(self, opcode, payload):
        n = len(payload)
        head = bytearray([0x80 | opcode])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        key = os.urandom(4)
        head += key
        if n:
            mask = (key * (n // 4 + 1))[:n]
            payload = (int.from_bytes(payload, "big") ^ int.from_bytes(mask, "big")).to_bytes(n, "big")
        self.sock.sendall(bytes(head) + payload)

    def send(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv(self, timeout):
        """收一条完整消息（文本）。超时抛 socket.timeout。"""
        self.sock.settimeout(max(0.01, timeout))
        parts = []
        while True:
            b0, b1 = self._read_exact(2)
            fin, op = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read_exact(8))[0]
            key = self._read_exact(4) if b1 & 0x80 else None
            data = self._read_exact(n) if n else b""
            if key:
                mask = (key * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, "big") ^ int.from_bytes(mask, "big")).to_bytes(n, "big")
            if op == 0x8:
                raise WSClosed("浏览器关闭了连接")
            if op == 0x9:
                self._send_frame(0xA, data)
                continue
            if op == 0xA:
                continue
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self):
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# CDP 会话
# ---------------------------------------------------------------------------
class CDPError(Exception):
    pass


class Page:
    """一个页面 target：发命令、收事件，顺手记控制台错误、失败请求、弹窗。"""

    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.results = {}
        self.events = []
        self.errors = []
        self.network = []
        self.dialogs = []
        self.inflight = {}
        self.methods = {}
        self.prompt_text = DEFAULT_PROMPT
        self.drag_data = None
        self.last_net = time.time()

    # -- 收发 --
    def send(self, method, params=None):
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params or {}}))
        return self.seq

    def call(self, method, params=None, timeout=15.0):
        mid = self.send(method, params)
        end = time.time() + timeout
        while mid not in self.results:
            left = end - time.time()
            if left <= 0:
                raise CDPError("{} 超时".format(method))
            self._pump_once(left)
        msg = self.results.pop(mid)
        if "error" in msg:
            raise CDPError("{}: {}".format(method, msg["error"].get("message", msg["error"])))
        return msg.get("result") or {}

    def _pump_once(self, timeout):
        try:
            raw = self.ws.recv(timeout)
        except socket.timeout:
            return False
        try:
            msg = json.loads(raw)
        except ValueError:
            return True
        if "id" in msg:
            self.results[msg["id"]] = msg
        else:
            self._on_event(msg.get("method") or "", msg.get("params") or {})
        return True

    def pump(self, seconds):
        end = time.time() + seconds
        while True:
            left = end - time.time()
            if left <= 0:
                return
            self._pump_once(left)

    def wait_event(self, name, timeout):
        for i, (n, p) in enumerate(self.events):
            if n == name:
                del self.events[:i + 1]
                return p
        end = time.time() + timeout
        while time.time() < end:
            before = len(self.events)
            self._pump_once(end - time.time())
            for i in range(before, len(self.events)):
                if self.events[i][0] == name:
                    p = self.events[i][1]
                    del self.events[:i + 1]
                    return p
        return None

    # -- 事件 --
    def _on_event(self, name, p):
        if name in ("Page.loadEventFired", "Input.dragIntercepted", "Page.frameNavigated"):
            self.events.append((name, p))
            if len(self.events) > 50:
                del self.events[:-50]
        if name == "Input.dragIntercepted":
            self.drag_data = p.get("data")
        elif name == "Runtime.consoleAPICalled" and p.get("type") in ("error", "assert"):
            parts = []
            for a in p.get("args") or []:
                v = a.get("value")
                parts.append(str(v) if v is not None else str(a.get("description") or a.get("type") or ""))
            self._add_error(" ".join(parts))
        elif name == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails") or {}
            ex = d.get("exception") or {}
            self._add_error(ex.get("description") or d.get("text") or "Uncaught exception")
        elif name == "Log.entryAdded":
            e = p.get("entry") or {}
            if e.get("level") == "error" and "favicon.ico" not in (e.get("url") or ""):
                self._add_error(e.get("text") or "")
        elif name == "Network.requestWillBeSent":
            rid = p.get("requestId")
            self.inflight[rid] = time.time()
            self.methods[rid] = (p.get("request") or {}).get("method", "GET")
            self.last_net = time.time()
        elif name == "Network.responseReceived":
            r = p.get("response") or {}
            status = int(r.get("status") or 0)
            url = r.get("url") or ""
            if status >= 400 and not url.endswith("/favicon.ico"):
                self._add_net("{} {} {}".format(status, self.methods.get(p.get("requestId"), "GET"), url[:200]))
        elif name in ("Network.loadingFinished", "Network.loadingFailed"):
            rid = p.get("requestId")
            self.inflight.pop(rid, None)
            self.last_net = time.time()
            if name == "Network.loadingFailed" and not p.get("canceled"):
                self._add_net("失败 {} {}".format(self.methods.get(rid, "GET"), (p.get("errorText") or "")[:100]))
        elif name == "Page.javascriptDialogOpening":
            kind = p.get("type") or "alert"
            self.dialogs.append("{}: {}".format(kind, (p.get("message") or "")[:200]))
            params = {"accept": True}
            if kind == "prompt":
                params["promptText"] = self.prompt_text
            self.send("Page.handleJavaScriptDialog", params)

    def _add_error(self, text):
        text = (text or "").strip()[:300]
        if text and text not in self.errors:
            self.errors.append(text)

    def _add_net(self, text):
        if text not in self.network:
            self.network.append(text)

    # -- 常用动作 --
    def evaluate(self, expr, timeout=STEP_TIMEOUT):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                           "awaitPromise": True, "userGesture": True}, timeout=timeout + 2)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            ex = d.get("exception") or {}
            raise CDPError((ex.get("description") or d.get("text") or "JS 出错").splitlines()[0][:300])
        return (r.get("result") or {}).get("value")

    def settle(self, idle_max=IDLE_MAX, extra_ms=0):
        """等网络空闲（连续 0.5 秒没有进行中的请求，最多 idle_max 秒），再等 extra_ms。"""
        end = time.time() + idle_max
        while time.time() < end:
            if not self.inflight and time.time() - self.last_net >= 0.5:
                break
            self._pump_once(0.1)
        if extra_ms:
            self.pump(extra_ms / 1000.0)

    def mouse(self, kind, x, y, buttons=0, button="none", count=0):
        self.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                               "buttons": buttons, "clickCount": count})


# 选择器：CSS，或 text=文字（取包含这段文字的最小可见元素，完全相等优先）
_FIND_JS = r"""
(function(sel){
  function vis(e){ if(!e||!e.getBoundingClientRect) return false;
    const r=e.getBoundingClientRect(), s=getComputedStyle(e);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; }
  let el=null;
  if (sel.slice(0,5)==='text=') {
    const t=sel.slice(5).trim().replace(/^["']|["']$/g,'');
    const all=[...document.querySelectorAll('body *')].filter(vis);
    let c=all.filter(e=>(e.innerText||'').trim()===t);
    if(!c.length) c=all.filter(e=>(e.innerText||'').indexOf(t)>=0);
    c.sort((a,b)=>(a.innerText||'').length-(b.innerText||'').length);
    el=c[0]||null;
  } else {
    const list=[...document.querySelectorAll(sel)];
    el=list.find(vis)||list[0]||null;
  }
  return el;
})
"""


# 页面上可见表单控件的当前值。innerText 不含输入框里的值，不附上的话模型会以为输入框是空的
_FIELDS_JS = r"""
(function(){
  function vis(e){ const r=e.getBoundingClientRect(), s=getComputedStyle(e);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; }
  function clean(s){ return (s || '').replace(/[\s　]+/g, ' ').trim(); }
  function label(e){
    if (e.labels && e.labels.length) return clean(e.labels[0].innerText);
    const a = e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('name') || e.id;
    if (a) return clean(a);
    const tr = e.closest('tr');
    if (tr && tr.cells && tr.cells.length) return clean(tr.cells[0].innerText);
    const p = e.parentElement;
    if (e.tagName !== 'SELECT' && p && p !== document.body) {
      const t = clean(p.innerText); if (t && t.length <= 30) return t;
    }
    return '';
  }
  const out = [];
  for (const e of document.querySelectorAll('input, select, textarea')) {
    if (out.length >= 40) break;
    const t = (e.type || '').toLowerCase();
    if (t === 'hidden' || t === 'file' || t === 'submit' || t === 'button' || !vis(e)) continue;
    let v;
    if (t === 'checkbox' || t === 'radio') v = e.checked ? '已勾选' : '未勾选';
    else if (t === 'password') v = e.value ? '******' : '';
    else if (e.tagName === 'SELECT') v = e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : '';
    else v = e.value;
    out.push((label(e) || e.tagName.toLowerCase()).slice(0, 30) + '=' + String(v).slice(0, 60));
  }
  return out;
})()
"""


def _js_str(s):
    return json.dumps(str(s), ensure_ascii=False)


def locate(page, sel, scroll=True):
    """返回元素中心坐标 (x, y)。找不到或不可见抛 CDPError。"""
    expr = """(function(){ const el=%s(%s); if(!el) return {found:false};
      %s
      const r=el.getBoundingClientRect();
      return {found:true, w:r.width, h:r.height, x:r.left+r.width/2, y:r.top+r.height/2};
    })()""" % (_FIND_JS, _js_str(sel),
               "el.scrollIntoView({block:'center', inline:'center'});" if scroll else "")
    r = page.evaluate(expr) or {}
    if not r.get("found"):
        raise CDPError("找不到元素：{}".format(sel))
    if not r.get("w") or not r.get("h"):
        raise CDPError("元素不可见（宽或高为 0）：{}".format(sel))
    return float(r["x"]), float(r["y"])


def wait_for(page, sel, timeout=STEP_TIMEOUT):
    end = time.time() + timeout
    expr = "(function(){const el=%s(%s); if(!el) return false; const r=el.getBoundingClientRect(); return r.width>0&&r.height>0;})()" % (
        _FIND_JS, _js_str(sel))
    while time.time() < end:
        if page.evaluate(expr):
            return
        page.pump(0.2)
    raise CDPError("等了 {:.0f} 秒没出现：{}".format(timeout, sel))


def click_at(page, x, y):
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y, buttons=1, button="left", count=1)
    page.mouse("mouseReleased", x, y, buttons=0, button="left", count=1)


_KEYS = {
    "enter": (13, "Enter", "Enter", "\r"), "tab": (9, "Tab", "Tab", ""), "escape": (27, "Escape", "Escape", ""),
    "esc": (27, "Escape", "Escape", ""), "backspace": (8, "Backspace", "Backspace", ""),
    "delete": (46, "Delete", "Delete", ""), "space": (32, " ", "Space", " "),
    "arrowup": (38, "ArrowUp", "ArrowUp", ""), "arrowdown": (40, "ArrowDown", "ArrowDown", ""),
    "arrowleft": (37, "ArrowLeft", "ArrowLeft", ""), "arrowright": (39, "ArrowRight", "ArrowRight", ""),
    "home": (36, "Home", "Home", ""), "end": (35, "End", "End", ""),
    "pageup": (33, "PageUp", "PageUp", ""), "pagedown": (34, "PageDown", "PageDown", ""),
}


def press_key(page, key):
    k = str(key)
    spec = _KEYS.get(k.lower())
    if spec:
        code, keyname, codename, text = spec
        down = {"type": "keyDown" if text else "rawKeyDown", "windowsVirtualKeyCode": code,
                "nativeVirtualKeyCode": code, "key": keyname, "code": codename}
        if text:
            down["text"] = text
            down["unmodifiedText"] = text
        page.call("Input.dispatchKeyEvent", down)
        page.call("Input.dispatchKeyEvent", {"type": "keyUp", "windowsVirtualKeyCode": code,
                                             "nativeVirtualKeyCode": code, "key": keyname, "code": codename})
        return
    if len(k) == 1:
        page.call("Input.dispatchKeyEvent", {"type": "char", "text": k, "key": k})
        return
    raise CDPError("不认识的按键：{}（可用 Enter/Tab/Escape/Backspace/Delete/Space/方向键/Home/End/PageUp/PageDown 或单个字符）".format(k))


def focus(page, sel):
    expr = "(function(){const el=%s(%s); if(!el) return false; el.scrollIntoView({block:'center'}); el.focus(); return true;})()" % (
        _FIND_JS, _js_str(sel))
    if not page.evaluate(expr):
        raise CDPError("找不到元素：{}".format(sel))


def fill(page, sel, value):
    expr = """(function(){ const el=%s(%s); if(!el) return 'missing';
      el.scrollIntoView({block:'center'}); el.focus();
      if (el.isContentEditable) { document.execCommand('selectAll', false, null); return 'ok'; }
      if (!('value' in el)) return 'notinput';
      const proto = el.tagName==='TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value');
      if (setter && setter.set) setter.set.call(el, ''); else el.value='';
      el.dispatchEvent(new Event('input', {bubbles:true}));
      return 'ok'; })()""" % (_FIND_JS, _js_str(sel))
    r = page.evaluate(expr)
    if r == "missing":
        raise CDPError("找不到元素：{}".format(sel))
    if r == "notinput":
        raise CDPError("不是输入框：{}".format(sel))
    if value:
        page.call("Input.insertText", {"text": str(value)})
    page.evaluate("(function(){const el=%s(%s); if(el) el.dispatchEvent(new Event('change',{bubbles:true}));})()" % (
        _FIND_JS, _js_str(sel)))


def select(page, sel, value):
    expr = """(function(){ const el=%s(%s); if(!el) return 'missing';
      if (el.tagName!=='SELECT') return 'notselect';
      const v=%s; let opt=[...el.options].find(o=>o.value===v) || [...el.options].find(o=>o.text.trim()===v)
        || [...el.options].find(o=>o.text.indexOf(v)>=0);
      if(!opt) return 'nooption:'+[...el.options].slice(0,15).map(o=>o.text.trim()).join(' / ');
      el.value=opt.value;
      el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));
      return 'ok'; })()""" % (_FIND_JS, _js_str(sel), _js_str(value))
    r = page.evaluate(expr) or ""
    if r == "missing":
        raise CDPError("找不到元素：{}".format(sel))
    if r == "notselect":
        raise CDPError("不是下拉框 <select>：{}（自绘下拉请用 click 点开再点选项）".format(sel))
    if r.startswith("nooption:"):
        raise CDPError("下拉框里没有「{}」。现有选项：{}".format(value, r[9:]))


def drag(page, src, dst):
    """把 src 拖到 dst。HTML5 拖放走浏览器的拖放拦截通道；鼠标事件实现的拖拽（pointer 库）走真实鼠标移动。"""
    sx, sy = locate(page, src)
    page.drag_data = None
    page.call("Input.setInterceptDrags", {"enabled": True})
    try:
        page.mouse("mouseMoved", sx, sy)
        page.mouse("mousePressed", sx, sy, buttons=1, button="left", count=1)
        for i in range(1, 4):
            page.mouse("mouseMoved", sx + 4 * i, sy + 4 * i, buttons=1, button="left")
        page.pump(0.3)
        data = page.drag_data
        dx, dy = locate(page, dst)
        if data:
            for kind in ("dragEnter", "dragOver"):
                page.call("Input.dispatchDragEvent", {"type": kind, "x": dx, "y": dy, "data": data})
                page.pump(0.05)
            page.call("Input.dispatchDragEvent", {"type": "drop", "x": dx, "y": dy, "data": data})
            page.mouse("mouseReleased", dx, dy, buttons=0, button="left", count=1)
            return "HTML5 拖放"
        steps = 8
        for i in range(1, steps + 1):
            page.mouse("mouseMoved", sx + (dx - sx) * i / steps, sy + (dy - sy) * i / steps, buttons=1, button="left")
            page.pump(0.02)
        page.mouse("mouseReleased", dx, dy, buttons=0, button="left", count=1)
        return "鼠标拖动"
    finally:
        try:
            page.call("Input.setInterceptDrags", {"enabled": False})
        except Exception:
            pass


def run_step(page, step):
    """执行一步。返回 (error 或 None, value 或 None)。"""
    if not isinstance(step, dict) or not step:
        return "步骤必须是对象，如 {\"click\": \"text=保存\"}", None
    if "prompt" in step:
        page.prompt_text = str(step.get("prompt"))
    value = None
    try:
        if "click" in step:
            x, y = locate(page, str(step["click"]))
            click_at(page, x, y)
        elif "fill" in step:
            fill(page, str(step["fill"]), step.get("value", ""))
        elif "press" in step:
            if step.get("selector"):
                focus(page, str(step["selector"]))
            press_key(page, step["press"])
        elif "select" in step:
            select(page, str(step["select"]), str(step.get("value", "")))
        elif "check" in step:
            sel = str(step["check"])
            checked = page.evaluate("(function(){const el=%s(%s); return el ? !!el.checked : null;})()" % (
                _FIND_JS, _js_str(sel)))
            if checked is None:
                raise CDPError("找不到元素：{}".format(sel))
            if not checked:
                x, y = locate(page, sel)
                click_at(page, x, y)
        elif "hover" in step:
            x, y = locate(page, str(step["hover"]))
            page.mouse("mouseMoved", x, y)
        elif "wait_for" in step:
            wait_for(page, str(step["wait_for"]))
        elif "wait" in step:
            page.pump(max(0, min(int(step["wait"]), 10000)) / 1000.0)
        elif "scroll" in step:
            v = step["scroll"]
            if str(v) == "bottom":
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif str(v) == "top":
                page.evaluate("window.scrollTo(0, 0)")
            else:
                page.evaluate("window.scrollBy(0, %d)" % int(v))
        elif "drag" in step:
            to = step.get("to")
            if not to:
                raise CDPError("drag 需要 to：{\"drag\": 源选择器, \"to\": 目标选择器}")
            value = drag(page, str(step["drag"]), str(to))
        elif "eval" in step:
            v = page.evaluate(str(step["eval"]))
            value = v if isinstance(v, (int, float, bool)) or v is None else json.dumps(v, ensure_ascii=False)[:1500]
            if isinstance(v, str):
                value = v[:1500]
        else:
            return "不认识的步骤：{}".format(list(step.keys())), None
    except CDPError as e:
        return str(e)[:300], None
    except (ValueError, TypeError) as e:
        return "参数不对：{}".format(e)[:300], None
    page.settle(idle_max=3.0, extra_ms=150)
    return None, value


# ---------------------------------------------------------------------------
# 浏览器
# ---------------------------------------------------------------------------
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(url, method="GET", timeout=5):
    req = urllib.request.Request(url, method=method)
    with _NO_PROXY.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def sweep_stale_profiles(max_age=3600):
    """删掉上次没删干净的临时 profile（浏览器退出慢时 rmtree 会失败），只动一小时以前的。"""
    root = tempfile.gettempdir()
    now = time.time()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if not (name.startswith("agentin_cdp_") or name.startswith("agentin_edge_")):
            continue
        p = os.path.join(root, name)
        try:
            if now - os.path.getmtime(p) > max_age:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def launch(exe, profile):
    sweep_stale_profiles()
    args = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", "--disable-background-networking",
            "--disable-component-update", "--mute-audio", "--hide-scrollbars", "--log-level=3",
            "--remote-debugging-port=0", "--remote-allow-origins=*", "--window-size=1440,900",
            "--user-data-dir=" + profile, "about:blank"]
    flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, creationflags=flags)
    # Edge 的 msedge.exe 常常只是启动器：把活交给真正的浏览器进程后自己就以 0 退出，所以不看它的退出码，
    # 只等调试端口文件（第一行端口，第二行浏览器级 WebSocket 路径）。
    port_file = os.path.join(profile, "DevToolsActivePort")
    end = time.time() + 20
    port = None
    browser_path = ""
    while time.time() < end:
        try:
            with open(port_file, encoding="utf-8") as f:
                first = f.readline().strip()
                browser_path = f.readline().strip()
            if first.isdigit():
                port = int(first)
                break
        except OSError:
            pass
        time.sleep(0.1)
    if not port:
        raise CDPError("浏览器 20 秒内没有打开调试端口")
    proc.browser_ws = "ws://127.0.0.1:%d%s" % (port, browser_path) if browser_path else ""
    ws_url = None
    end = time.time() + 10
    while time.time() < end and not ws_url:
        try:
            for t in _http_json("http://127.0.0.1:%d/json/list" % port):
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    ws_url = t["webSocketDebuggerUrl"]
                    break
            if not ws_url:
                t = _http_json("http://127.0.0.1:%d/json/new?about:blank" % port, method="PUT")
                ws_url = t.get("webSocketDebuggerUrl")
        except (OSError, ValueError):
            time.sleep(0.2)
    if not ws_url:
        raise CDPError("拿不到页面的调试地址")
    return proc, ws_url


def _kill_by_profile(profile):
    """兜底：按命令行里的临时 profile 目录结束残留的浏览器进程（只会命中本次启动的那一组）。"""
    if sys.platform != "win32":
        return
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
              "$_.CommandLine.Contains('%s') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
              "-ErrorAction SilentlyContinue }") % profile.replace("'", "''")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=20, creationflags=0x08000000)
    except Exception:
        pass


def shutdown(proc, profile):
    bws = getattr(proc, "browser_ws", "") if proc else ""
    closed = False
    if bws:
        try:
            w = WebSocket(bws, timeout=3)
            w.send(json.dumps({"id": 1, "method": "Browser.close", "params": {}}))
            try:
                w.recv(2)
            except Exception:
                pass
            w.close()
            closed = True
        except Exception:
            pass
    if proc is not None and not closed:
        _kill_by_profile(profile)
    if proc and proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    for _ in range(30):
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            break
        time.sleep(0.2)


def open_url(page, url, w, h, mobile, wait_ms):
    page.call("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1,
                                                     "mobile": mobile})
    page.events.clear()
    page.call("Page.navigate", {"url": "about:blank"})
    page.wait_event("Page.loadEventFired", 3)
    page.pump(0.05)
    page.events.clear()
    page.inflight.clear()
    r = page.call("Page.navigate", {"url": url}, timeout=NAV_TIMEOUT)
    if r.get("errorText"):
        raise CDPError("{} {}".format(connection_message(url), r["errorText"]))
    if page.wait_event("Page.loadEventFired", NAV_TIMEOUT) is None:
        raise CDPError("{} 页面 {} 秒没加载完".format(connection_message(url), int(NAV_TIMEOUT)))
    page.settle(extra_ms=wait_ms)


def screenshot(page, path, width):
    m = page.call("Page.getLayoutMetrics")
    size = m.get("cssContentSize") or m.get("contentSize") or {}
    h = int(min(max(size.get("height") or 0, 100), SHOT_MAX_H))
    r = page.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True,
                                             "clip": {"x": 0, "y": 0, "width": width, "height": h, "scale": 1}},
                  timeout=30)
    with open(path, "wb") as f:
        f.write(base64.b64decode(r.get("data") or ""))


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")    # 管道里默认是系统代码页（GBK），结果统一按 UTF-8 输出
    except Exception:
        pass
    if len(argv) < 3:
        emit({"ok": False, "stop": True, "error": "preview 参数不足。" + STOP})
        return 2
    url, out = argv[1], argv[2]
    spec = load_spec(argv[3] if len(argv) > 3 else None)
    os.makedirs(out, exist_ok=True)
    exe = find_browser()
    if not exe:
        emit({"ok": False, "stop": True, "error": edge_missing_message()})
        return 1
    profile = tempfile.mkdtemp(prefix="agentin_cdp_")
    proc = None
    ws = None
    steps, shots = [], {}
    title, excerpt = "", ""
    fields = []
    page = None
    try:
        proc, ws_url = launch(exe, profile)
        ws = WebSocket(ws_url)
        page = Page(ws)
        for dom in ("Page", "Runtime", "Network", "Log"):
            page.call(dom + ".enable")
        for w, h, name in ((1440, 900, "desktop"), (390, 844, "mobile")):
            open_url(page, url, w, h, name == "mobile", spec["wait_ms"])
            if name == "desktop":
                for i, step in enumerate(spec["actions"], 1):
                    err, value = run_step(page, step)
                    item = {"i": i, "action": step, "ok": err is None, "error": err}
                    if value is not None:
                        item["value"] = value
                    steps.append(item)
                    if err:
                        break
                if spec["actions"]:
                    page.settle(extra_ms=min(spec["wait_ms"], 1500))
                try:
                    title = page.evaluate("document.title") or ""
                    excerpt = page.evaluate("document.body ? document.body.innerText.slice(0, 3000) : ''") or ""
                    fields = page.evaluate(_FIELDS_JS) or []
                except CDPError:
                    pass
            path = os.path.join(out, name + ".png")
            screenshot(page, path, w)
            shots[name] = path
    except (CDPError, WSClosed, OSError) as e:
        msg = str(e)
        if "页面没打开" not in msg:
            msg = connection_message(url) + " " + msg[:300]
        emit({"ok": False, "stop": True, "error": msg,
              "errors": (page.errors[:20] if page else []), "steps": steps})
        return 1
    finally:
        if ws:
            ws.close()
        shutdown(proc, profile)
    emit({
        "ok": True,
        "stop": False,
        "engine": "cdp",
        "title": title,
        "excerpt": excerpt,
        "fields": fields,
        "errors": page.errors[:20],
        "network": page.network[:20],
        "dialogs": page.dialogs[:10],
        "steps": steps,
        "shots": shots,
    })
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
