@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if "%PORT%"=="" set "PORT=8000"

if not exist frontend\vendor\vue.global.prod.js (
  echo 缺少 frontend\vendor\vue.global.prod.js
  echo 请从 agent_in\vendor\web\ 复制 vue.global.prod.js 和 echarts.min.js 到 frontend\vendor\
  exit /b 1
)

rem 解释器：install.ps1 设置的 AGENT_IN_PYTHON → py -3.14 → py → python
set "PY="
if defined AGENT_IN_PYTHON if exist "%AGENT_IN_PYTHON%" set PY="%AGENT_IN_PYTHON%"
if not defined PY (
  py -3.14 -c "1" 1>nul 2>nul && set "PY=py -3.14"
)
if not defined PY (
  where py 1>nul 2>nul && set "PY=py"
)
if not defined PY (
  where python 1>nul 2>nul && set "PY=python"
)
if not defined PY (
  echo 找不到 Python。请安装 Python 3.10 以上，或运行 agent_in\install.ps1
  exit /b 1
)

rem 端口被占用就先提示（旧服务没停时请求可能落到旧进程上）
netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul
if not errorlevel 1 (
  echo 端口 %PORT% 已有程序在监听。请先关掉旧服务窗口，或 set PORT=其他端口 后再运行本脚本。
  exit /b 1
)

rem 依赖：AGENT_VENDOR，没有就用 install.ps1 设置的 AGENT_IN_HOME\vendor
if "%AGENT_VENDOR%"=="" if not "%AGENT_IN_HOME%"=="" set "AGENT_VENDOR=%AGENT_IN_HOME%\vendor"
if not "%AGENT_VENDOR%"=="" set "PYTHONPATH=%AGENT_VENDOR%;%PYTHONPATH%"

rem 能加载 vendor 里的 FastAPI 就用 FastAPI 版；否则用只依赖标准库的 backend\server.py
%PY% -c "import fastapi, uvicorn" 1>nul 2>nul
if errorlevel 1 (
  echo 使用标准库后端 backend\server.py
  start "data-admin" %PY% backend\server.py
) else (
  echo 使用 FastAPI 后端 backend\app.py
  start "data-admin" %PY% -m uvicorn backend.app:app --host 127.0.0.1 --port %PORT%
)
echo 等待 http://127.0.0.1:%PORT%/
ping -n 3 127.0.0.1 >nul
start "" http://127.0.0.1:%PORT%/
