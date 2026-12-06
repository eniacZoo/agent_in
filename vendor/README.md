# vendor/

shell、python 工具和脚本 skill 运行时会把本目录加进 `PYTHONPATH`。agent 核心只用标准库，读 xlsx / docx / pptx / pdf 时才从这里 import。

当前 vendor 原生扩展是 CPython **3.14** win_amd64（2026-10-10 起，同版本轮子替换了原来的 cp311）。请用 Python 3.14 启动 `agent.py`。换别的版本要重装 numpy / pandas / lxml / Pillow / pydantic-core（这五个含原生扩展）。启动时 `envcheck.py` 会检查版本是否匹配。

## 已打入（实测 2026-09-09）

源码约 0.8MB + vendor **~160MB**。办公套件齐：xlsx / docx / pptx / pdf + pandas。数据管理脚手架另带 FastAPI 与免构建前端。

| 包 | 版本 | 约体积 |
|----|------|--------|
| pandas + numpy | 3.0.5 / 2.4.6 | 73MB |
| Pillow | 12.3.0 | 14MB（pptx 依赖） |
| python-docx + lxml | 1.2.0 / 6.1.3 | ~10MB |
| fastapi + uvicorn + starlette + pydantic | 0.142.2 / 0.54.0 / 1.7.0 / 2.13.5 | ~5MB（pydantic-core 为 cp314 win_amd64） |
| pypdf | 6.18.0 | ~2MB |
| python-pptx | 1.0.2 | ~1.2MB |
| openpyxl + et_xmlfile | 3.1.5 | ~1MB |
| XlsxWriter | 3.2.9 | ~0.8MB |

`vendor/web/` 是前端单文件，不进 PYTHONPATH：

| 文件 | 版本 | 约体积 |
|------|------|--------|
| vue.global.prod.js | Vue 3.5.22 | 156KB |
| echarts.min.js | ECharts 5.6.0 | 1.0MB |

脚手架 `skills/templates/webapp/` 启动时把这两份复制到交付项目的 `frontend/vendor/`。字体用系统字体栈，不走 CDN。

## 未打

Playwright（4.0.3 起移除，连同 greenlet、pyee，约 108MB）。`preview_page` 和 `web_fetch render=true` 用标准库直接驱动系统 Edge 的 DevTools 协议，不需要它。不要安装浏览器，也不要自己写 Playwright / CDP 脚本。

本机已有的 WPS / Word / `soffice` / Edge 用 `shell` 调即可。
