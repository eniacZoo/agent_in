"""可编辑数据展示的最小后端（只用 Python 标准库：http.server + sqlite3）。

和 app.py（FastAPI 版）提供同样的接口，前端不用改。vendor 和当前 Python 版本不匹配、
FastAPI 用不了时用这个。复制到交付目录后按业务表扩展，不要从零重写。

已经处理好的坑（改的时候别弄丢）：
  - SQL 占位符按列名生成（insert_row / update_row），不要手数 ?,?,?
  - Windows 上关掉端口复用：旧进程没停时新服务直接报"端口被占用"，不会两个进程同时听一个端口
  - 路径里的中文要 unquote；查询参数用 parse_qs
  - 静态文件限制在 frontend/ 里，不会被 ../ 读到别处
  - 每个请求的异常都返回 JSON 500，并把 traceback 打到控制台

启动：python backend/server.py          （端口默认 8000，环境变量 PORT 可改）
"""
import csv
import io
import json
import mimetypes
import os
import re
import sqlite3
import sys
import traceback
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "app.db"
FRONTEND = ROOT / "frontend"
PORT = int(os.environ.get("PORT", "8000"))

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def insert_row(conn, table, row):
    """按 dict 的键生成列名和占位符，列数和 ? 的个数永远一致。返回新行 id。"""
    cols = list(row)
    sql = "INSERT INTO {} ({}) VALUES ({})".format(table, ", ".join(cols), ", ".join("?" * len(cols)))
    return conn.execute(sql, [row[c] for c in cols]).lastrowid


def update_row(conn, table, row_id, changes):
    if not changes:
        return
    cols = list(changes)
    sql = "UPDATE {} SET {} WHERE id=?".format(table, ", ".join(c + "=?" for c in cols))
    conn.execute(sql, [changes[c] for c in cols] + [row_id])


def init_db():
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS records (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                amount REAL,
                note TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS edit_log (
                id INTEGER PRIMARY KEY,
                record_id INTEGER NOT NULL,
                field TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                ts TEXT NOT NULL
            );
            """
        )
        if conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0:
            now = datetime.now().isoformat(timespec="seconds")
            for name, cat, amount in (("示例甲", "A", 12.5), ("示例乙", "B", 3), ("示例丙", "A", 20)):
                insert_row(conn, "records", {"name": name, "category": cat, "amount": amount, "note": "可编辑",
                                             "raw_text": "原文" + name[-1], "updated_at": now})


# ---------------------------------------------------------------------------
# 接口：每个函数收 (query, body, *路径参数)，返回 (状态码, 对象)；返回 Raw 就原样发出
# ---------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Raw:
    def __init__(self, body, content_type, filename=None):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.content_type = content_type
        self.filename = filename


EDITABLE = ("name", "category", "amount", "note")
SORTABLE = ("id", "name", "category", "amount")


def _int(q, key, default, lo=None, hi=None):
    try:
        v = int(q.get(key, default))
    except (TypeError, ValueError):
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def list_records(q, body):
    sort = q.get("sort", "id")
    sort = sort if sort in SORTABLE else "id"
    order = "DESC" if q.get("desc") in ("1", "true") else "ASC"
    page = _int(q, "page", 1, lo=1)
    size = _int(q, "size", 20, lo=1, hi=200)
    where, args = [], []
    if q.get("q"):
        where.append("(name LIKE ? OR note LIKE ?)")
        args += ["%" + q["q"] + "%"] * 2
    if q.get("category"):
        where.append("category = ?")
        args.append(q["category"])
    sql = "SELECT * FROM records" + (" WHERE " + " AND ".join(where) if where else "")
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM ({})".format(sql), args).fetchone()[0]
        rows = conn.execute(sql + " ORDER BY {} {} LIMIT ? OFFSET ?".format(sort, order),
                            args + [size, (page - 1) * size]).fetchall()
        cats = [r[0] for r in conn.execute("SELECT DISTINCT category FROM records ORDER BY category")]
    return 200, {"total": total, "categories": cats, "items": [dict(r) for r in rows]}


def get_record(q, body, rid):
    with connect() as conn:
        row = conn.execute("SELECT * FROM records WHERE id=?", (int(rid),)).fetchone()
        if row is None:
            raise ApiError(404, "记录不存在")
        logs = conn.execute("SELECT * FROM edit_log WHERE record_id=? ORDER BY id DESC LIMIT 20",
                            (int(rid),)).fetchall()
    return 200, {"record": dict(row), "logs": [dict(r) for r in logs]}


def patch_record(q, body, rid):
    if not isinstance(body, dict):
        raise ApiError(400, "需要 JSON 对象")
    if not str(body.get("name", "")).strip():
        raise ApiError(400, "name 不能为空")
    amount = body.get("amount")
    if amount not in (None, ""):
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            raise ApiError(400, "amount 必须是数字")
    else:
        amount = None
    new = {"name": str(body.get("name")).strip(), "category": str(body.get("category") or ""),
           "amount": amount, "note": str(body.get("note") or "")}
    now = datetime.now().isoformat(timespec="seconds")
    with connect() as conn:
        old = conn.execute("SELECT * FROM records WHERE id=?", (int(rid),)).fetchone()
        if old is None:
            raise ApiError(404, "记录不存在")
        changes = {}
        for field in EDITABLE:
            if str(old[field]) != str(new[field]):
                insert_row(conn, "edit_log", {"record_id": int(rid), "field": field,
                                              "old_value": "" if old[field] is None else str(old[field]),
                                              "new_value": "" if new[field] is None else str(new[field]), "ts": now})
                changes[field] = new[field]
        if changes:
            changes["updated_at"] = now
            update_row(conn, "records", int(rid), changes)
    return get_record(q, body, rid)


def stats(q, body):
    with connect() as conn:
        rows = conn.execute("SELECT category, ROUND(SUM(amount), 2) AS total, COUNT(*) AS n "
                            "FROM records GROUP BY category ORDER BY category").fetchall()
    return 200, {"by_category": [dict(r) for r in rows]}


def export_csv(q, body):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "name", "category", "amount", "note", "raw_text"])
    with connect() as conn:
        for r in conn.execute("SELECT id, name, category, amount, note, raw_text FROM records ORDER BY id"):
            w.writerow(list(r))
    return 200, Raw("\ufeff" + buf.getvalue(), "text/csv; charset=utf-8", "records.csv")


ROUTES = [
    ("GET", r"/api/records", list_records),
    ("GET", r"/api/records/(\d+)", get_record),
    ("PATCH", r"/api/records/(\d+)", patch_record),
    ("GET", r"/api/stats", stats),
    ("GET", r"/api/export", export_csv),
]
ROUTES = [(m, re.compile("^" + p + "$"), fn) for m, p, fn in ROUTES]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "data-admin"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.command, fmt % args))

    def _send(self, status, body, content_type, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return None
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ApiError(400, "请求体不是合法 JSON")

    def _dispatch(self, method):
        parts = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parts.path)            # 中文路径参数
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        try:
            if path.startswith("/api/"):
                for m, rx, fn in ROUTES:
                    hit = rx.match(path)
                    if hit and m == method:
                        status, obj = fn(query, self._body() if method in ("POST", "PUT", "PATCH") else None,
                                         *hit.groups())
                        if isinstance(obj, Raw):
                            extra = {}
                            if obj.filename:
                                extra["Content-Disposition"] = "attachment; filename*=UTF-8''" + \
                                    urllib.parse.quote(obj.filename)
                            self._send(status, obj.body, obj.content_type, extra)
                        else:
                            self._json(status, obj)
                        return
                raise ApiError(404, "没有这个接口：{} {}".format(method, path))
            if method not in ("GET", "HEAD"):
                raise ApiError(405, "静态文件只支持 GET")
            self._static(path)
        except ApiError as e:
            self._json(e.status, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 — 任何错误都回 JSON，并在控制台留 traceback
            traceback.print_exc()
            self._json(500, {"error": "{}: {}".format(type(e).__name__, e)})

    def _static(self, path):
        rel = path.lstrip("/") or "index.html"
        target = (FRONTEND / rel).resolve()
        try:
            target.relative_to(FRONTEND.resolve())
        except ValueError:
            raise ApiError(403, "禁止访问")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            raise ApiError(404, "文件不存在：" + rel)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # Windows 上开着会让新旧两个进程同时听同一个端口


def main():
    init_db()
    try:
        srv = Server(("127.0.0.1", PORT), Handler)
    except OSError as e:
        print("端口 {} 已被占用（{}）。先停掉旧服务再启动；在 agent 里用 job 工具 "
              "{{\"action\": \"port\", \"port\": {}, \"kill\": true}}。".format(PORT, e, PORT), file=sys.stderr)
        sys.exit(2)
    print("服务已启动：http://127.0.0.1:{}/  数据库：{}".format(PORT, DB_PATH), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
