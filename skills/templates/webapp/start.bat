@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist frontend\vendor\vue.global.prod.js (
  echo 缺少 frontend\vendor\vue.global.prod.js
  echo 请从 agent_in\vendor\web\ 复制 vue.global.prod.js 和 echarts.min.js 到 frontend\vendor\
  exit /b 1
)
rem 依赖：AGENT_VENDOR，没有就用 install.ps1 设置的 AGENT_IN_HOME\vendor
if "%AGENT_VENDOR%"=="" if not "%AGENT_IN_HOME%"=="" set "AGENT_VENDOR=%AGENT_IN_HOME%\vendor"
if "%AGENT_VENDOR%"=="" (
  echo 请先设置 AGENT_VENDOR 为 agent_in\vendor 的绝对路径，或运行 agent_in\install.ps1
  exit /b 1
)
set "PYTHONPATH=%AGENT_VENDOR%;%PYTHONPATH%"
rem 解释器：install.ps1 设置的 AGENT_IN_PYTHON，没有就用 py -3.14
if defined AGENT_IN_PYTHON (set PY="%AGENT_IN_PYTHON%") else (set PY=py -3.14)
%PY% -c "import fastapi, uvicorn" 1>nul 2>nul
if errorlevel 1 (
  echo 当前 Python 加载不了 vendor 里的 fastapi。请用 Python 3.14，并确认 AGENT_VENDOR 指向 agent_in\vendor
  exit /b 1
)
start "data-admin" %PY% -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
echo 等待 http://127.0.0.1:8000/
ping -n 3 127.0.0.1 >nul
start "" http://127.0.0.1:8000/
