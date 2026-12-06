#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
update.py — 增量更新：补丁包 + 本脚本

同一主版本内的修复用补丁发布。补丁包只装改动到的文件，一个版本一个包，按顺序打上。

用法（在程序目录里）：
  python update.py                       显示当前版本；updates/ 里有能接上的补丁就列出并询问是否应用
  python update.py 补丁.zip [补丁.zip …]  应用指定补丁（可以一次给多个，按版本顺序打）
  python update.py --check [补丁.zip …]   只检查能不能打，不改任何文件
  python update.py --rollback            撤销最近一次更新（可以连续撤销）
  python update.py --history             已经打过的更新
选项：
  -y         不再询问，直接应用
  --force    本地改过的文件也覆盖（原文件照样先备份）

补丁包（zip）里有：
  patch.json   清单：product / format / from / to / notes / files
               files 每项：{"path", "action": "add|modify|delete", "sha256", "base_sha256"}
  files/…      新增和修改的文件
文本文件按 LF 归一后再算 sha256，Windows 上 git 检出成 CRLF 不算本地改动。

安全：
  - 当前版本必须等于补丁的 from，补丁内文件的校验值必须对得上，否则一个文件都不动
  - 本地改过的文件默认不覆盖，列出来让你决定（--force 才覆盖）
  - 动手前把要改、要删的文件备份到 backups/；任何一步失败自动回滚
  - 补丁不能碰本机数据：agent_config.json、sessions/、logs/、memory/、usage/、temp/、backups/、updates/
只用标准库，也不 import 本项目的其他模块：程序本身坏了也能用它来修。
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
PRODUCT = "agent_in"
FORMAT = 1
PROTECTED_FILES = {"agent_config.json", "capability_cache.json", "skills/.trusted.json"}
PROTECTED_DIRS = {"sessions", "logs", "memory", "usage", "temp", "backups", "updates", "bin", ".git"}
_VERSION_RE = re.compile(r'^VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


class UpdateError(Exception):
    """能说清原因的失败；exit_code 2 表示有冲突（本地改过）。"""

    def __init__(self, msg, exit_code=1):
        super().__init__(msg)
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------
def norm_bytes(data):
    """文本文件 CRLF → LF；前 8KB 含 NUL 的当二进制，原样。"""
    if b"\0" in data[:8192]:
        return data
    return data.replace(b"\r\n", b"\n")


def digest(data):
    return hashlib.sha256(norm_bytes(data)).hexdigest()


def file_digest(path):
    with open(path, "rb") as f:
        return digest(f.read())


def read_version_text(text):
    m = _VERSION_RE.search(text or "")
    return m.group(1) if m else None


def current_version(root):
    try:
        with open(os.path.join(root, "version.py"), encoding="utf-8") as f:
            return read_version_text(f.read())
    except OSError:
        return None


def version_key(v):
    out = []
    for part in str(v).split("."):
        m = re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    return tuple(out)


def check_rel(path):
    """补丁里的路径：相对、不出程序目录、不碰本机数据。返回正斜杠形式。"""
    p = str(path or "").replace("\\", "/")
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise UpdateError(f"补丁里有非法路径：{path!r}")
    parts = p.split("/")
    if any(x in ("", ".", "..") for x in parts):
        raise UpdateError(f"补丁里有非法路径：{path!r}")
    if p in PROTECTED_FILES or parts[0] in PROTECTED_DIRS:
        raise UpdateError(f"补丁不能改动本机数据：{p}")
    return p


def _abs(root, rel):
    return os.path.join(root, *rel.split("/"))


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 补丁包
# ---------------------------------------------------------------------------
class Patch:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        try:
            self.zf = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as e:
            raise UpdateError(f"打不开补丁包 {self.name}：{e}")
        try:
            meta = json.loads(self.zf.read("patch.json").decode("utf-8"))
        except KeyError:
            raise UpdateError(f"{self.name} 里没有 patch.json，不是 agent_in 补丁包")
        except ValueError as e:
            raise UpdateError(f"{self.name} 的 patch.json 不是合法 JSON：{e}")
        if meta.get("product") != PRODUCT:
            raise UpdateError(f"{self.name} 不是 agent_in 的补丁包")
        if int(meta.get("format") or 0) > FORMAT:
            raise UpdateError(f"{self.name} 的格式比本脚本新。先把补丁包里的 files/update.py 拷出来替换本脚本再试")
        self.meta = meta
        self.from_v = str(meta.get("from") or "")
        self.to_v = str(meta.get("to") or "")
        if not self.from_v or not self.to_v:
            raise UpdateError(f"{self.name} 缺少 from / to 版本")
        self.notes = [str(x) for x in (meta.get("notes") or [])]
        self.files = []
        seen = set()
        for e in meta.get("files") or []:
            action = e.get("action")
            if action not in ("add", "modify", "delete"):
                raise UpdateError(f"{self.name} 里有未知动作：{action!r}")
            rel = check_rel(e.get("path"))
            if rel in seen:
                raise UpdateError(f"{self.name} 里 {rel} 出现了两次")
            seen.add(rel)
            self.files.append({"path": rel, "action": action,
                               "sha256": e.get("sha256"), "base_sha256": e.get("base_sha256")})

    def data(self, rel):
        try:
            return self.zf.read("files/" + rel)
        except KeyError:
            raise UpdateError(f"补丁包缺少文件：{rel}")

    def verify_integrity(self):
        """补丁包本身完整：每个要写入的文件校验值都对得上。"""
        for e in self.files:
            if e["action"] in ("add", "modify"):
                if not e.get("sha256") or digest(self.data(e["path"])) != e["sha256"]:
                    raise UpdateError(f"补丁包 {self.name} 已损坏：{e['path']} 校验值不对。请重新拷贝补丁包")

    def counts(self):
        c = {"add": 0, "modify": 0, "delete": 0}
        for e in self.files:
            c[e["action"]] += 1
        return c

    def close(self):
        try:
            self.zf.close()
        except Exception:
            pass


def find_conflicts(patch, root):
    """本地状态和补丁预期不符的文件：[(path, 原因)]。已经是新内容的文件不算冲突（可重复执行）。"""
    out = []
    for e in patch.files:
        dst = _abs(root, e["path"])
        exists = os.path.isfile(dst)
        if e["action"] == "add":
            if exists and file_digest(dst) != e["sha256"]:
                out.append((e["path"], "本地已有同名文件，内容不同"))
        elif e["action"] == "modify":
            if not exists:
                out.append((e["path"], "本地缺少这个文件"))
            else:
                d = file_digest(dst)
                if d not in (e.get("base_sha256"), e.get("sha256")):
                    out.append((e["path"], "本地改过"))
        else:
            if exists and file_digest(dst) != e.get("base_sha256"):
                out.append((e["path"], "本地改过，补丁要删除它"))
    return out


# ---------------------------------------------------------------------------
# 备份 / 回滚
# ---------------------------------------------------------------------------
def _history_path(root):
    return os.path.join(root, "backups", "history.json")


def load_history(root):
    try:
        with open(_history_path(root), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_history(root, items):
    os.makedirs(os.path.join(root, "backups"), exist_ok=True)
    tmp = _history_path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _history_path(root))


def restore(record, root):
    """按备份记录还原：改过/删掉的文件拷回去，新增的文件删掉。"""
    bdir = os.path.join(root, record["backup"])
    for rel in record.get("saved", []):
        src = _abs(os.path.join(bdir, "files"), rel)
        dst = _abs(root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    for rel in record.get("created", []):
        p = _abs(root, rel)
        if os.path.isfile(p):
            os.remove(p)


def _write_atomic(dst, data):
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".update-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dst)


def _verify_applied(patch, root):
    for e in patch.files:
        dst = _abs(root, e["path"])
        if e["action"] == "delete":
            if os.path.exists(dst):
                raise UpdateError(f"{e['path']} 没有删掉")
            continue
        if file_digest(dst) != e["sha256"]:
            raise UpdateError(f"{e['path']} 写入后校验不对")
        if dst.endswith(".py"):
            with open(dst, "rb") as f:
                src = f.read()
            try:
                compile(src, dst, "exec")
            except SyntaxError as ex:
                raise UpdateError(f"{e['path']} 有语法错误：{ex}")
    got = current_version(root)
    if got != patch.to_v:
        raise UpdateError(f"更新后 version.py 是 {got}，应为 {patch.to_v}")


def apply_patch(patch, root, force=False):
    """打一个补丁。成功返回备份记录；失败抛 UpdateError（已自动回滚）。"""
    cur = current_version(root)
    if cur is None:
        raise UpdateError("找不到 version.py，认不出当前版本。4.0.0 之前的版本请整包重装后再用补丁")
    if cur != patch.from_v:
        if version_key(cur) >= version_key(patch.to_v):
            raise UpdateError(f"当前已是 {cur}，不需要补丁 {patch.name}（{patch.from_v} → {patch.to_v}）")
        raise UpdateError(f"补丁 {patch.name} 要求从 {patch.from_v} 升级，当前是 {cur}。"
                          f"请先打 {cur} → {patch.from_v} 之间的补丁")
    patch.verify_integrity()
    conflicts = find_conflicts(patch, root)
    if conflicts and not force:
        lines = "\n".join(f"  - {p}：{why}" for p, why in conflicts)
        raise UpdateError(f"这些文件和补丁预期的不一致，没有动任何文件：\n{lines}\n"
                          "确认要覆盖（原文件会先备份）就加 --force", exit_code=2)

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_rel = f"backups/{patch.from_v}_to_{patch.to_v}_{stamp}"
    bdir = _abs(root, backup_rel)
    record = {"from": patch.from_v, "to": patch.to_v, "patch": patch.name, "applied_at": _now(),
              "backup": backup_rel, "saved": [], "created": []}
    for e in patch.files:
        dst = _abs(root, e["path"])
        if os.path.isfile(dst):
            keep = _abs(os.path.join(bdir, "files"), e["path"])
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            shutil.copy2(dst, keep)
            record["saved"].append(e["path"])
        elif e["action"] == "add":
            record["created"].append(e["path"])
    os.makedirs(bdir, exist_ok=True)
    with open(os.path.join(bdir, "backup.json"), "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)

    try:
        for e in patch.files:
            dst = _abs(root, e["path"])
            if e["action"] == "delete":
                if os.path.isfile(dst):
                    os.remove(dst)
            else:
                _write_atomic(dst, patch.data(e["path"]))
        _verify_applied(patch, root)
        _prune_empty_dirs(root, [e["path"] for e in patch.files if e["action"] == "delete"])
    except Exception as ex:
        try:
            restore(record, root)
        except Exception as ex2:
            raise UpdateError(f"更新失败：{ex}；自动回滚也失败：{ex2}。备份在 {backup_rel}，请手动拷回")
        raise UpdateError(f"更新失败，已自动回滚：{ex}")

    hist = load_history(root)
    hist.append(record)
    save_history(root, hist)
    return record


def _prune_empty_dirs(root, deleted):
    """删除文件后留下的空目录（以及里面只剩的 __pycache__）一并删掉，只往上清到程序目录为止。"""
    top = os.path.abspath(root)
    dirs = sorted({os.path.dirname(_abs(root, p)) for p in deleted}, key=len, reverse=True)
    for d in dirs:
        while os.path.abspath(d).startswith(top + os.sep):
            try:
                names = os.listdir(d)
            except OSError:
                break
            if names == ["__pycache__"]:
                shutil.rmtree(os.path.join(d, "__pycache__"), ignore_errors=True)
                names = []
            if names:
                break
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


def rollback(root):
    hist = load_history(root)
    if not hist:
        raise UpdateError("没有可以撤销的更新")
    record = hist[-1]
    cur = current_version(root)
    if cur != record["to"]:
        raise UpdateError(f"最近一次更新是 {record['from']} → {record['to']}，但当前是 {cur}，不自动撤销。"
                          f"备份在 {record['backup']}")
    restore(record, root)
    got = current_version(root)
    if got != record["from"]:
        raise UpdateError(f"撤销后版本是 {got}，应为 {record['from']}。备份在 {record['backup']}")
    hist.pop()
    save_history(root, hist)
    return record


# ---------------------------------------------------------------------------
# 补丁链
# ---------------------------------------------------------------------------
def build_chain(patches, start):
    """从 start 版本开始，按 from → to 接成一条链。接不上的补丁放进 skipped。"""
    by_from = {}
    for p in patches:
        by_from.setdefault(p.from_v, []).append(p)
    chain, cur, used = [], start, set()
    while cur in by_from:
        cands = sorted(by_from[cur], key=lambda p: version_key(p.to_v), reverse=True)
        p = cands[0]
        if id(p) in used:
            break
        chain.append(p)
        used.add(id(p))
        cur = p.to_v
    skipped = [p for p in patches if id(p) not in used]
    return chain, skipped


def scan_dir(root):
    d = os.path.join(root, "updates")
    if not os.path.isdir(d):
        return []
    out = []
    for name in sorted(os.listdir(d)):
        if name.lower().endswith(".zip"):
            try:
                out.append(Patch(os.path.join(d, name)))
            except UpdateError as e:
                print(f"  跳过 {name}：{e}")
    return out


def _describe(p):
    c = p.counts()
    head = f"  {p.from_v} → {p.to_v}  {p.name}  （修改 {c['modify']}、新增 {c['add']}、删除 {c['delete']}）"
    notes = "".join(f"\n      · {n}" for n in p.notes)
    return head + notes


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="update.py", description="agent_in 增量更新（补丁包 + 脚本）")
    ap.add_argument("patches", nargs="*", help="补丁包路径；不给就看 updates/ 目录")
    ap.add_argument("--check", action="store_true", help="只检查，不改文件")
    ap.add_argument("--rollback", action="store_true", help="撤销最近一次更新")
    ap.add_argument("--history", action="store_true", help="已打过的更新")
    ap.add_argument("-y", "--yes", action="store_true", help="不询问，直接应用")
    ap.add_argument("--force", action="store_true", help="本地改过的文件也覆盖（先备份）")
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)

    try:
        if args.history:
            hist = load_history(root)
            print(f"当前版本：{current_version(root) or '未知'}")
            if not hist:
                print("还没有打过补丁")
            for r in hist:
                print(f"  {r['applied_at']}  {r['from']} → {r['to']}  {r['patch']}  备份 {r['backup']}")
            return 0

        if args.rollback:
            r = rollback(root)
            print(f"已撤销 {r['from']} → {r['to']}，当前版本 {current_version(root)}")
            return 0

        cur = current_version(root)
        print(f"当前版本：{cur or '未知（找不到 version.py）'}")
        patches = [Patch(p) for p in args.patches] if args.patches else scan_dir(root)
        if not patches:
            print("没有补丁。把补丁包放进 updates/ 目录，或者直接 python update.py 补丁.zip")
            return 0
        if cur is None:
            raise UpdateError("认不出当前版本。4.0.0 之前的版本请整包重装后再用补丁")
        chain, skipped = build_chain(patches, cur)
        for p in skipped:
            why = "已经打过" if version_key(p.to_v) <= version_key(cur) else f"接不上（要求从 {p.from_v} 开始）"
            print(f"  跳过 {p.name}：{why}")
        if not chain:
            print("没有能接上当前版本的补丁")
            return 1 if args.patches else 0
        print("将依次应用：")
        for p in chain:
            print(_describe(p))

        if args.check:
            first = chain[0]
            first.verify_integrity()
            conflicts = find_conflicts(first, root)
            for p in chain[1:]:
                p.verify_integrity()
            if conflicts:
                print("这些文件和补丁预期的不一致（应用时需要 --force）：")
                for path, why in conflicts:
                    print(f"  - {path}：{why}")
                return 2
            print("检查通过：可以应用。")
            return 0

        if not args.yes:
            try:
                ans = input("先关掉正在运行的 agent。确认应用？[y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = ""
            if ans not in ("y", "yes"):
                print("已取消，没有改动任何文件")
                return 0

        for p in chain:
            r = apply_patch(p, root, force=args.force)
            c = p.counts()
            print(f"已更新到 {p.to_v}：修改 {c['modify']}、新增 {c['add']}、删除 {c['delete']} 个文件。备份在 {r['backup']}")
        print("撤销最近一次更新：python update.py --rollback")
        return 0
    except UpdateError as e:
        print(f"[更新未完成] {e}")
        return e.exit_code


if __name__ == "__main__":
    sys.exit(main())
