#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web.py — 读网页与搜索（只用标准库；web_fetch / web_search 工具的实现）

- fetch(url)：GET，跟随重定向，gzip/deflate，按响应头 → <meta> → utf-8 → gb18030 判断编码，
  走系统代理（urllib 会读 Windows 的 IE/系统代理设置，内网代理也能用）
- html_to_text(html, base)：网页 → 可读文本。保留标题层级、段落、列表、表格行、代码块，链接编号列在文末；
  跳过 script/style/nav/footer 等。有 <main>/<article> 时只取正文区域
- render(url)：用系统 Edge 无头模式执行页面里的 JavaScript，取渲染后的 DOM（不需要 vendor）
- search(query)：配置了搜索 API（Brave / Tavily / 自建 SearXNG）就用 API；否则 Bing 网页兜底，
  按相关性过滤，结果不相关就如实报告。内网离线时快速失败
"""
import base64
import gzip
import html as htmlmod
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
TIMEOUT = 20
MAX_BYTES = 10 * 1024 * 1024
MAX_LINKS = 80


class WebError(Exception):
    pass


# ---------------------------------------------------------------------------
# 抓取
# ---------------------------------------------------------------------------
def _decompress(data, encoding):
    enc = (encoding or "").lower()
    try:
        if "gzip" in enc:
            return gzip.decompress(data)
        if "deflate" in enc:
            try:
                return zlib.decompress(data)
            except zlib.error:
                return zlib.decompress(data, -zlib.MAX_WBITS)
    except (OSError, zlib.error, EOFError):
        return data
    return data


def fetch(url, timeout=TIMEOUT, max_bytes=MAX_BYTES, accept=None, method="GET", data=None):
    """返回 dict：url（最终地址）、status、content_type、headers、data（bytes）、truncated。"""
    if not re.match(r"^https?://", url or "", re.I):
        raise WebError("只支持 http:// 或 https:// 地址")
    headers = {
        "User-Agent": UA,
        "Accept": accept or "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    req = urllib.request.Request(url, headers=headers, method=method, data=data)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp = e
        status = e.code
    except urllib.error.URLError as e:
        raise WebError(f"连不上 {urllib.parse.urlsplit(url).netloc}：{e.reason}")
    except (TimeoutError, OSError) as e:
        raise WebError(f"连不上 {urllib.parse.urlsplit(url).netloc}：{e}")
    try:
        raw = resp.read(max_bytes + 1)
    except Exception as e:
        raise WebError(f"读取响应失败：{e}")
    finally:
        try:
            resp.close()
        except Exception:
            pass
    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    hdrs = resp.headers
    body = _decompress(raw, hdrs.get("Content-Encoding"))
    return {
        "url": resp.geturl() if hasattr(resp, "geturl") else url,
        "status": status,
        "content_type": (hdrs.get("Content-Type") or "").strip(),
        "headers": dict(hdrs.items()),
        "data": body,
        "truncated": truncated,
    }


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.I)


def _norm_charset(cs):
    cs = (cs or "").strip().strip("\"'").lower()
    if cs in ("gb2312", "gbk", "gb_2312-80", "x-gbk", "cp936"):
        return "gb18030"
    return cs


def decode(data, content_type=""):
    """bytes → (text, charset)。"""
    m = re.search(r"charset\s*=\s*([^\s;]+)", content_type or "", re.I)
    candidates = []
    if m:
        candidates.append(_norm_charset(m.group(1)))
    m2 = _META_CHARSET.search(data[:8192])
    if m2:
        candidates.append(_norm_charset(m2.group(1).decode("ascii", "ignore")))
    candidates += ["utf-8", "gb18030"]
    for cs in candidates:
        if not cs:
            continue
        try:
            return data.decode(cs), cs
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace"), "utf-8?"


def kind_of(content_type, url=""):
    ct = (content_type or "").lower()
    path = urllib.parse.urlsplit(url).path.lower()
    if "html" in ct:
        return "html"
    if "json" in ct:
        return "json"
    if ct.startswith("text/") or "xml" in ct or "javascript" in ct:
        return "text"
    if not ct and path.endswith((".html", ".htm", "/")):
        return "html"
    return "binary"


# ---------------------------------------------------------------------------
# HTML → 文本
# ---------------------------------------------------------------------------
_SKIP = {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "head", "object", "select", "button"}
_CHROME = {"nav", "footer", "aside", "form"}
_BLOCK = {"p", "div", "section", "article", "main", "header", "ul", "ol", "dl", "dt", "dd", "table",
          "thead", "tbody", "tfoot", "figure", "figcaption", "blockquote", "hr", "address", "details", "summary"}
_HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _Extractor(HTMLParser):
    def __init__(self, base_url, skip_chrome=True, main_only=False):
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.skip_chrome = skip_chrome
        self.main_only = main_only     # 只输出正文区域（<main>、role=main、唯一的 <article>）里的内容
        self.main_tag = None
        self.main_level = 0
        self.out = []
        self.skip_depth = 0
        self.chrome_depth = 0
        self.title = ""
        self.in_title = False
        self.pre = 0
        self.links = []
        self.link_index = {}
        self.cur_link = None
        self.cur_link_text = []
        self.row = None
        self.cell = None
        self.list_depth = 0
        self.main_seen = False

    # -- 输出 --
    def _nl(self, n=1):
        tail = "".join(self.out[-3:])
        have = len(tail) - len(tail.rstrip("\n"))
        if self.out and have < n:
            self.out.append("\n" * (n - have))

    def _emit(self, text):
        if self.cell is not None:
            self.cell.append(text)
        else:
            self.out.append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
            return
        if tag in _SKIP:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if self.main_only:
            if self.main_level:
                if tag == self.main_tag:
                    self.main_level += 1
            elif tag == "main" or a.get("role") == "main" or (tag == "article" and self.main_only == "article"):
                self.main_tag, self.main_level = tag, 1
                return
            else:
                return
        if tag in _CHROME and self.skip_chrome:
            self.chrome_depth += 1
            return
        if self.chrome_depth:
            return
        if tag in ("main", "article"):
            self.main_seen = True
        if tag in _HEAD:
            self._nl(2)
            self._emit("#" * _HEAD[tag] + " ")
        elif tag == "br":
            self._emit("\n")
        elif tag in ("ul", "ol"):
            self.list_depth += 1
            self._nl()
        elif tag == "li":
            self._nl()
            self._emit("  " * max(self.list_depth - 1, 0) + "- ")
        elif tag == "tr":
            self._nl()
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "pre":
            self._nl(2)
            self._emit("```\n")
            self.pre += 1
        elif tag == "blockquote":
            self._nl(2)
            self._emit("> ")
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href and not href.startswith(("javascript:", "#", "mailto:", "tel:")):
                self.cur_link = urllib.parse.urljoin(self.base, href)
                self.cur_link_text = []
        elif tag == "img":
            alt = (a.get("alt") or "").strip()
            if alt:
                self._emit(f"[图：{alt}]")
        elif tag in _BLOCK:
            self._nl(2 if tag in ("p", "table", "section", "article") else 1)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
            return
        if tag in _SKIP:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if self.main_only:
            if not self.main_level:
                return
            if tag == self.main_tag:
                self.main_level -= 1
                if not self.main_level:
                    self._nl(2)
                    return
        if tag in _CHROME and self.skip_chrome:
            if self.chrome_depth:
                self.chrome_depth -= 1
            return
        if self.chrome_depth:
            return
        if tag in _HEAD:
            self._nl(2)
        elif tag in ("ul", "ol"):
            self.list_depth = max(self.list_depth - 1, 0)
            self._nl()
        elif tag in ("td", "th"):
            if self.row is not None and self.cell is not None:
                self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "tr":
            if self.row:
                self.out.append("| " + " | ".join(self.row) + " |")
                self._nl()
            self.row = None
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self._nl()
            self._emit("```")
            self._nl(2)
        elif tag == "a" and self.cur_link:
            text = re.sub(r"\s+", " ", "".join(self.cur_link_text)).strip()
            url = self.cur_link
            self.cur_link = None
            if text and len(self.links) < MAX_LINKS:
                n = self.link_index.get(url)
                if n is None:
                    self.links.append((text, url))
                    n = len(self.links)
                    self.link_index[url] = n
                self._emit(f"[{n}]")
        elif tag in _BLOCK:
            self._nl(2 if tag in ("p", "table") else 1)

    def handle_data(self, data):
        if self.in_title:
            self.title += data
            return
        if self.skip_depth or self.chrome_depth:
            return
        if self.main_only and not self.main_level:
            return
        if self.pre:
            self._emit(data)
            return
        text = re.sub(r"\s+", " ", data)
        if not text.strip():
            if self.out and not self.out[-1].endswith((" ", "\n")):
                self._emit(" ")
            return
        if self.cur_link is not None:
            self.cur_link_text.append(text)
        self._emit(text)


def _main_mode(html):
    """页面标了正文区域就只取正文：<main> 或 role=main → True；只有唯一一个 <article> → "article"。"""
    if re.search(r"<main\b|role\s*=\s*[\"']main[\"']", html, re.I):
        return True
    if len(re.findall(r"<article\b", html, re.I)) == 1:
        return "article"
    return False


def _clean(text):
    lines = [ln.rstrip() for ln in text.split("\n")]
    out, blank = [], 0
    for ln in lines:
        s = ln.strip()
        if not s:
            blank += 1
            if blank <= 1:
                out.append("")
            continue
        blank = 0
        out.append(ln if ln.startswith(("  ", "|")) else s)
    return "\n".join(out).strip()


def html_to_text(html, base_url=""):
    """→ (title, text, links)。links 为 [(文字, 绝对地址)]，正文里用 [n] 标出。"""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = htmlmod.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
    mode = _main_mode(html)
    p = _Extractor(base_url, skip_chrome=True, main_only=mode)
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    text = _clean("".join(p.out))
    # 正文太少才放宽：页面明确标了正文区域时，只有几乎为空才回退到整页
    if len(text) < (40 if mode else 200):
        # 正文太少：可能内容都在 nav/aside 里，放宽再取一次
        p2 = _Extractor(base_url, skip_chrome=False)
        try:
            p2.feed(html)
            p2.close()
        except Exception:
            pass
        text2 = _clean("".join(p2.out))
        if len(text2) > len(text):
            text, p = text2, p2
    return title or p.title.strip(), text, p.links


# ---------------------------------------------------------------------------
# 用系统 Edge 渲染 JavaScript 页面
# ---------------------------------------------------------------------------
def find_edge():
    env = os.environ.get("AGENT_EDGE")
    if env and os.path.isfile(env):
        return env
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.isfile(p):
                return p
    for name in ("msedge", "microsoft-edge", "chromium", "google-chrome", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    return None


def render(url, wait_ms=6000, timeout=60):
    """Edge 无头模式执行页面脚本后导出 DOM。返回 (html, error)。

    先走 DevTools 协议（和 preview_page 同一个引擎，等网络空闲再取 DOM）；
    不行再退回 --dump-dom。有些 Edge 版本的 msedge.exe 只是启动器，--dump-dom 拿不到任何输出。"""
    edge = find_edge()
    if not edge:
        return None, "本机找不到 Edge，不能渲染脚本页面"
    html, err = _render_cdp(edge, url, wait_ms)
    if html is not None:
        return html, None
    if err and err.startswith("Edge 也打不开"):
        return None, err
    html2, err2 = _render_dump_dom(edge, url, wait_ms, timeout)
    if html2 is not None:
        return html2, None
    return None, err2 or err


_ERR_CODE = re.compile(r"\b(ERR_[A-Z_]{4,})\b")


def _error_page(out):
    """Edge 自己的错误页（无法访问此页面）：id="main-frame-error"，正文带 ERR_XXX。是就返回说明。"""
    code = _ERR_CODE.search(out)
    if code and ('id="main-frame-error"' in out or len(re.sub(r"<[^>]+>", "", out)) < 3000):
        return f"Edge 也打不开这个页面（{code.group(1)}）"
    return None


def _render_cdp(edge, url, wait_ms):
    try:
        import web_preview as wp
    except Exception as e:
        return None, f"渲染引擎加载失败：{e}"
    profile = tempfile.mkdtemp(prefix="agentin_cdp_")
    proc = ws = None
    try:
        proc, ws_url = wp.launch(edge, profile)
        ws = wp.WebSocket(ws_url)
        page = wp.Page(ws)
        for dom in ("Page", "Runtime", "Network"):
            page.call(dom + ".enable")
        page.call("Network.setUserAgentOverride", {"userAgent": UA})
        try:
            wp.open_url(page, url, 1366, 900, False, min(int(wait_ms), 2500))
        except wp.CDPError as e:
            m = _ERR_CODE.search(str(e))
            if m:
                return None, f"Edge 也打不开这个页面（{m.group(1)}）"
            return None, str(e)[:300]
        out = page.evaluate("document.documentElement ? document.documentElement.outerHTML : ''") or ""
        if not out.strip():
            return None, "Edge 没有输出页面"
        bad = _error_page(out)
        return (None, bad) if bad else (out, None)
    except Exception as e:
        return None, f"Edge 渲染失败：{str(e)[:200]}"
    finally:
        if ws:
            ws.close()
        wp.shutdown(proc, profile)


def _render_dump_dom(edge, url, wait_ms, timeout):
    profile = tempfile.mkdtemp(prefix="agentin_edge_")
    cmd = [edge, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--disable-sync", "--log-level=3", "--mute-audio",
           f"--user-data-dir={profile}", f"--virtual-time-budget={int(wait_ms)}",
           f"--user-agent={UA}", "--dump-dom", url]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"Edge 渲染超过 {timeout} 秒"
    except OSError as e:
        return None, f"Edge 启动失败：{e}"
    finally:
        shutil.rmtree(profile, ignore_errors=True)
        if os.path.exists(profile):          # 启动器把活交给了别的进程，它还占着 profile
            try:
                import web_preview as wp
                wp._kill_by_profile(profile)
            except Exception:
                pass
            shutil.rmtree(profile, ignore_errors=True)
    out = p.stdout.decode("utf-8", "replace")
    if not out.strip():
        err = p.stderr.decode("utf-8", "replace").strip()[:300]
        return None, "Edge 没有输出页面" + (f"：{err}" if err else "")
    bad = _error_page(out)
    return (None, bad) if bad else (out, None)


# ---------------------------------------------------------------------------
# 搜索
# ---------------------------------------------------------------------------
class _ResultParser(HTMLParser):
    """通用结果解析：遇到 start(tag, attrs) 为真的元素开一条结果，取其中第一个链接与后续文字。"""

    def __init__(self, is_start, is_snippet, title_tags=("h2", "h3")):
        super().__init__(convert_charrefs=True)
        self.is_start, self.is_snippet = is_start, is_snippet
        self.title_tags = title_tags
        self.in_title_tag = 0
        self.results = []
        self.cur = None
        self.depth = 0
        self.in_a = False
        self.in_snip = 0
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
            return
        if self.cur is None and self.is_start(tag, a):
            self.cur = {"title": "", "url": "", "snippet": "", "_tag": tag}
            self.depth = 1
            return
        if self.cur is None:
            return
        if tag == self.cur["_tag"]:
            self.depth += 1
        if tag in self.title_tags:
            self.in_title_tag += 1
        if tag == "a" and a.get("href") and (self.in_title_tag or not self.title_tags):
            if not self.cur["url"]:
                self.cur["url"] = a["href"]
                self.in_a = True
        if self.is_snippet(tag, a):
            self.in_snip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(self.skip - 1, 0)
            return
        if self.cur is None:
            return
        if tag == "a":
            self.in_a = False
        if tag in self.title_tags and self.in_title_tag:
            self.in_title_tag -= 1
        if self.in_snip and tag in ("p", "div", "a", "span"):
            self.in_snip = max(self.in_snip - 1, 0)
        if tag == self.cur["_tag"]:
            self.depth -= 1
            if self.depth <= 0:
                if self.cur["url"] and self.cur["title"].strip():
                    self.results.append(self.cur)
                self.cur = None

    def handle_data(self, data):
        if self.cur is None or self.skip:
            return
        if self.in_a and len(self.cur["title"]) < 200:
            self.cur["title"] += data
        elif self.in_snip and len(self.cur["snippet"]) < 400:
            self.cur["snippet"] += data


def _bing_target(href):
    """Bing 跳转链接 /ck/a?...&u=a1<base64> → 真实地址。"""
    if "bing.com/ck/a" not in href:
        return href
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
    u = (q.get("u") or [""])[0]
    if u.startswith("a1"):
        s = u[2:]
        try:
            return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", "replace")
        except Exception:
            return href
    return href


def parse_bing(html):
    p = _ResultParser(lambda t, a: t == "li" and "b_algo" in (a.get("class") or ""),
                      lambda t, a: (t == "p") or "b_lineclamp" in (a.get("class") or ""),
                      title_tags=("h2",))
    p.feed(html)
    return [{"title": x["title"], "url": _bing_target(x["url"]), "snippet": x["snippet"]} for x in p.results]


def _search_bing(query, n):
    last = None
    for host in ("www.bing.com", "cn.bing.com"):
        url = f"https://{host}/search?" + urllib.parse.urlencode({"q": query, "count": max(n, 10)})
        try:
            r = fetch(url, timeout=15)
        except WebError as e:
            last = e
            continue
        res = parse_bing(decode(r["data"], r["content_type"])[0])
        if res:
            return res
    if last:
        raise last
    return []


def _search_searxng(query, n, base):
    url = base.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    r = fetch(url, timeout=15, accept="application/json")
    try:
        data = json.loads(decode(r["data"], r["content_type"])[0])
    except ValueError:
        raise WebError("SearXNG 没有返回 JSON（检查实例是否开启 json 格式）")
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
            for x in data.get("results", [])]


def _search_brave(query, n, key):
    """Brave Search API：GET /res/v1/web/search，请求头 X-Subscription-Token。"""
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": query, "count": min(n, 20)})
    req = urllib.request.Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                               "X-Subscription-Token": key, "User-Agent": UA})
    data = _json_request(req, "Brave")
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("description", "")}
            for x in (data.get("web") or {}).get("results", [])]


def _search_tavily(query, n, key):
    """Tavily：POST /search，JSON 请求体。"""
    body = json.dumps({"api_key": key, "query": query, "max_results": min(n, 20)}).encode("utf-8")
    req = urllib.request.Request("https://api.tavily.com/search", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                                          "User-Agent": UA})
    data = _json_request(req, "Tavily")
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
            for x in data.get("results", [])]


def _json_request(req, name):
    try:
        resp = urllib.request.urlopen(req, timeout=20)
        raw = _decompress(resp.read(MAX_BYTES), resp.headers.get("Content-Encoding"))
    except urllib.error.HTTPError as e:
        detail = e.read()[:200].decode("utf-8", "replace")
        if e.code in (401, 403):
            raise WebError(f"{name} 拒绝了 API key（{e.code}）：{detail}")
        raise WebError(f"{name} 返回 HTTP {e.code}：{detail}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise WebError(f"连不上 {name}：{getattr(e, 'reason', e)}")
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise WebError(f"{name} 没有返回 JSON")


_STOP = {"the", "a", "an", "of", "to", "in", "for", "and", "or", "on", "with", "how", "what", "is", "are",
         "whats", "what's", "new", "vs", "about", "from", "by", "的", "了", "和", "是", "在", "怎么", "如何"}


def _tokens(text):
    s = (text or "").lower()
    words = set(re.findall(r"[a-z0-9][a-z0-9.+#_\-]*", s)) - _STOP
    words = {w for w in words if not re.fullmatch(r"[\d.,]+", w)}     # 年份、数字不算相关性
    grams = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(run) == 1:
            grams.add(run)
        grams.update(run[i:i + 2] for i in range(len(run) - 1))
    return {w for w in words | grams if w not in _STOP}


def relevant(query, results):
    """去掉和查询毫无关系的结果。查询词 ≤2 个时至少命中 1 个，更多时至少命中 2 个。"""
    q = _tokens(query)
    if not q:
        return results
    need = 1 if len(q) <= 2 else 2
    out = []
    for x in results:
        hit = q & _tokens(" ".join((x.get("title", ""), x.get("snippet", ""), x.get("url", ""))))
        if len(hit) >= need:
            out.append(x)
    return out


def search(query, n=8, engine="auto", searxng_url="", brave_api_key="", tavily_api_key=""):
    """→ (engine_used, results)。results 为 [{"title","url","snippet"}]。全部失败抛 WebError。

    auto：配置了哪个搜索 API 就先用哪个（Brave → Tavily → SearXNG），都没配才用 Bing。
    Bing 是网页抓取，对脚本请求常给出不稳定的结果，所以按相关性过滤；全被过滤就如实报告。
    DuckDuckGo、百度对脚本请求要人机验证，不接入。"""
    configured = [e for e, v in (("brave", brave_api_key), ("tavily", tavily_api_key), ("searxng", searxng_url)) if v]
    if engine in (None, "", "auto"):
        order = configured + ["bing"]
    else:
        order = [engine]
    errors = []
    for eng in order:
        try:
            if eng == "brave":
                if not brave_api_key:
                    raise WebError("没有配置 web.brave_api_key")
                res = _search_brave(query, n, brave_api_key)
            elif eng == "tavily":
                if not tavily_api_key:
                    raise WebError("没有配置 web.tavily_api_key")
                res = _search_tavily(query, n, tavily_api_key)
            elif eng == "searxng":
                if not searxng_url:
                    raise WebError("没有配置 web.searxng_url")
                res = _search_searxng(query, n, searxng_url)
            elif eng == "bing":
                res = relevant(query, _search_bing(query, max(n, 10)))
                if not res:
                    raise WebError("Bing 返回的结果和查询不相关（它对脚本访问常给出不稳定的结果）")
            else:
                raise WebError(f"不认识的搜索引擎 {eng!r}")
        except WebError as e:
            errors.append(f"{eng}：{e}")
            continue
        clean, seen = [], set()
        for x in res:
            u = (x.get("url") or "").strip()
            t = re.sub(r"\s+", " ", x.get("title") or "").strip()
            if not u.startswith("http") or u in seen or not t:
                continue
            seen.add(u)
            clean.append({"title": t, "url": u, "snippet": re.sub(r"\s+", " ", x.get("snippet") or "").strip()})
        if clean:
            return eng, clean[:n]
        errors.append(f"{eng}：没有结果")
    hint = ("可以直接用 web_fetch 打开已知的官方网站或文档；要稳定的搜索，在 agent_config.json 的 web 里配置 "
            "brave_api_key、tavily_api_key 或自建的 searxng_url。内网离线时搜索不可用，请用户给网址")
    raise WebError("搜索没有可用结果（" + "；".join(errors) + "）。" + hint)
