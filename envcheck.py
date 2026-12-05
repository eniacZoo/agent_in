#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
envcheck.py — 本机环境自检（叶子模块，仅 stdlib）

启动时查一次，结果写进系统提示，让模型一开始就知道哪些工具在这台机器上不能用、该换什么，
不用自己花十几轮去排查 Python 版本、找别的解释器、或者自己写浏览器脚本。

查三件事：
  1. vendor/ 原生扩展（.pyd/.so）的 CPython 版本和当前解释器是否一致
  2. 有没有 Edge / Chrome（preview_page、web_fetch render=true 要用）
  3. 有没有 node（写完 .js 自动做语法检查）
"""
import os
import re
import shutil
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(_HERE, "vendor")
_ABI = re.compile(r"\.cp(\d)(\d+)-[^.]+\.(pyd|so)$", re.I)
_CACHE = {}


def vendor_abi(vendor=VENDOR):
    """返回 (vendor 编译用的版本 "3.14" 或 None, 含原生扩展的顶层包名列表)。"""
    versions = {}
    native = set()
    if not os.path.isdir(vendor):
        return None, []
    for top in os.listdir(vendor):
        d = os.path.join(vendor, top)
        if not os.path.isdir(d) or top.endswith(".dist-info") or top.startswith("__"):
            continue
        for dirpath, _dirs, files in os.walk(d):
            hit = False
            for fn in files:
                m = _ABI.search(fn)
                if m:
                    v = "{}.{}".format(m.group(1), m.group(2))
                    versions[v] = versions.get(v, 0) + 1
                    hit = True
            if hit:
                native.add(top)
                break
    if not versions:
        return None, sorted(native)
    return max(versions, key=versions.get), sorted(native)


def find_browser():
    try:
        import web
        return web.find_edge()
    except Exception:
        return None


def check(refresh=False):
    """返回 dict：python, vendor_version, vendor_ok, native_pkgs, browser, node。结果缓存。"""
    if _CACHE and not refresh:
        return dict(_CACHE)
    cur = "{}.{}".format(sys.version_info[0], sys.version_info[1])
    vver, native = vendor_abi()
    info = {
        "python": cur,
        "python_exe": sys.executable or "",
        "vendor_version": vver,
        "vendor_ok": (vver is None or vver == cur),
        "native_pkgs": native,
        "browser": find_browser(),
        "node": shutil.which("node") or "",
    }
    _CACHE.clear()
    _CACHE.update(info)
    return dict(info)


def warnings(info=None):
    """给终端看的一行一条的提醒（没问题返回 []）。"""
    info = info or check()
    out = []
    if not info["vendor_ok"]:
        out.append("vendor/ 是按 Python {} 编译的，当前是 Python {}：读 docx/pptx、FastAPI/pydantic、"
                   "pandas/numpy 等原生扩展包用不了。建议用 Python {} 启动。".format(
                       info["vendor_version"], info["python"], info["vendor_version"]))
    if not info["browser"]:
        out.append("没找到 Edge/Chrome：preview_page 和 web_fetch render=true 不可用（可设 AGENT_EDGE 指定路径）。")
    return out


def prompt_section(info=None):
    """系统提示里的「本机环境」一节。"""
    info = info or check()
    lines = ["", "", "## 本机环境（程序启动时自动检测，以此为准，不要再花轮次去排查）"]
    lines.append("- Python {}（{}）".format(info["python"], info["python_exe"]))
    if info["vendor_ok"]:
        lines.append("- vendor/ 与当前 Python 匹配，openpyxl、python-docx、python-pptx、FastAPI 等包都能用。")
    else:
        pk = "、".join(info["native_pkgs"][:12]) or "原生扩展"
        lines.append(
            "- vendor/ 是按 Python {} 编译的，与当前 Python {} 不匹配：含原生扩展的包（{}）import 会失败，"
            "所以 read_file 读 docx/pptx、FastAPI/pydantic、pandas/numpy 都不可用；openpyxl 等纯 Python 包照常可用。"
            "不要去找别的 Python、不要 pip、不要改 PYTHONPATH 绕开。要写后端就用 skills/templates/webapp/backend/server.py"
            "（标准库 http.server + sqlite3，接口和 FastAPI 版一样；前端的 vue/echarts 照样从 vendor/web 复制）。".format(
                info["vendor_version"], info["python"], pk))
    if info["browser"]:
        lines.append("- 浏览器：{}。preview_page（截图、点击、填表、拖拽、执行 JS）和 web_fetch render=true 可用。"
                     .format(info["browser"]))
    else:
        lines.append("- 没有 Edge/Chrome：preview_page、web_fetch render=true 不可用。验收靠接口测试和 node --check 等语法检查，"
                     "并如实告诉用户页面没有在浏览器里验过。")
    if info["node"]:
        lines.append("- node 可用：写完 .js 会自动做语法检查；也可以 node --check 文件。")
    return "\n".join(lines)
