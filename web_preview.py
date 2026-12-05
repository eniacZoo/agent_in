#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
固定页面验收。由 preview_page 工具调用，不要在任务里改这个文件。

  python web_preview.py <url> <输出目录> [spec.json]

spec.json：{"actions": [...], "wait_ms": 800}
  - 页面 load 后再等网络空闲（最多 5 秒）和 wait_ms，图表动画画完再截图
  - actions 只在桌面视口执行，执行完再截桌面图；手机视口重新打开页面直接截图
  - 返回标题、可见文字、控制台错误、失败的网络请求（4xx/5xx 与请求失败）、每一步的结果
"""
import json
import os
import sys

STOP = "报告原因并停止。不要安装浏览器，不要另写验收脚本。"
STEP_TIMEOUT = 8000


def edge_missing_message():
    return "本机没有 Edge。" + STOP


def connection_message(url):
    return "页面没打开：{} 先确认服务在听这个端口（本地文件确认路径存在）。{}".format(url, STOP)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.write("\n")


def _looks_like_missing_edge(text):
    low = (text or "").lower()
    return any(s in low for s in (
        "msedge", "channel", "executable doesn't exist", "not found", "找不到",
    ))


def load_spec(path):
    if not path:
        return {"actions": [], "wait_ms": 800}
    try:
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, ValueError):
        return {"actions": [], "wait_ms": 800}
    acts = spec.get("actions") or []
    return {"actions": acts if isinstance(acts, list) else [],
            "wait_ms": max(0, min(int(spec.get("wait_ms", 800) or 0), 10000))}


def settle(page, wait_ms):
    """load 之后等网络空闲（最多 5 秒），再等 wait_ms 给图表和动画。"""
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    if wait_ms:
        page.wait_for_timeout(wait_ms)


def run_step(page, step):
    """执行一步交互。成功返回 None，失败返回错误文字。"""
    if not isinstance(step, dict) or not step:
        return "步骤必须是对象，如 {\"click\": \"text=保存\"}"
    try:
        if "click" in step:
            page.click(str(step["click"]), timeout=STEP_TIMEOUT)
        elif "fill" in step:
            page.fill(str(step["fill"]), str(step.get("value", "")), timeout=STEP_TIMEOUT)
        elif "press" in step:
            sel = step.get("selector")
            if sel:
                page.press(str(sel), str(step["press"]), timeout=STEP_TIMEOUT)
            else:
                page.keyboard.press(str(step["press"]))
        elif "select" in step:
            page.select_option(str(step["select"]), str(step.get("value", "")), timeout=STEP_TIMEOUT)
        elif "check" in step:
            page.check(str(step["check"]), timeout=STEP_TIMEOUT)
        elif "wait_for" in step:
            page.wait_for_selector(str(step["wait_for"]), timeout=STEP_TIMEOUT)
        elif "wait" in step:
            page.wait_for_timeout(max(0, min(int(step["wait"]), 10000)))
        elif "scroll" in step:
            v = step["scroll"]
            if str(v) == "bottom":
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            else:
                page.evaluate("y => window.scrollBy(0, y)", int(v))
        else:
            return "不认识的步骤：{}".format(list(step.keys()))
    except Exception as e:
        msg = str(e).strip().splitlines()
        return (msg[0] if msg else type(e).__name__)[:300]
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except Exception:
        pass
    return None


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
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        emit({
            "ok": False,
            "stop": True,
            "error": "vendor 与解释器不匹配，不要搜索其他 python。{}".format(e),
        })
        return 2
    errors, network, steps = [], [], []
    shots = {}
    title = ""
    excerpt = ""
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="msedge", headless=True)
            except Exception as e:
                msg = edge_missing_message()
                if not _looks_like_missing_edge(str(e)):
                    msg = msg + " " + str(e)[:300]
                emit({"ok": False, "stop": True, "error": msg})
                return 1
            try:
                page = browser.new_page()
                page.on("pageerror", lambda err: errors.append(str(err)[:300]))

                def on_console(msg):
                    if msg.type == "error":
                        errors.append(msg.text[:300])

                def on_response(resp):
                    try:
                        if resp.status >= 400:
                            network.append("{} {} {}".format(resp.status, resp.request.method, resp.url[:200]))
                    except Exception:
                        pass

                def on_failed(req):
                    try:
                        network.append("失败 {} {} {}".format(req.method, req.url[:200], (req.failure or "")[:100]))
                    except Exception:
                        pass

                page.on("console", on_console)
                page.on("response", on_response)
                page.on("requestfailed", on_failed)
                for w, h, name in ((1440, 900, "desktop"), (390, 844, "mobile")):
                    page.set_viewport_size({"width": w, "height": h})
                    try:
                        page.goto(url, wait_until="load", timeout=20000)
                    except Exception as e:
                        emit({
                            "ok": False,
                            "stop": True,
                            "error": connection_message(url) + " " + str(e)[:300],
                        })
                        return 1
                    settle(page, spec["wait_ms"])
                    if name == "desktop":
                        for i, step in enumerate(spec["actions"], 1):
                            err = run_step(page, step)
                            steps.append({"i": i, "action": step, "ok": err is None, "error": err})
                            if err:
                                break
                        if spec["actions"]:
                            settle(page, min(spec["wait_ms"], 1500))
                        try:
                            title = page.title() or ""
                        except Exception:
                            title = ""
                        try:
                            excerpt = (page.inner_text("body") or "")[:3000]
                        except Exception:
                            excerpt = ""
                    path = os.path.join(out, name + ".png")
                    page.screenshot(path=path, full_page=True)
                    shots[name] = path
            finally:
                browser.close()
    except Exception as e:
        emit({
            "ok": False,
            "stop": True,
            "error": connection_message(url) + " " + str(e)[:300],
        })
        return 1
    seen = set()
    network = [x for x in network if not (x in seen or seen.add(x))]
    emit({
        "ok": True,
        "stop": False,
        "title": title,
        "excerpt": excerpt,
        "errors": errors[:20],
        "network": network[:20],
        "steps": steps,
        "shots": shots,
    })
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
