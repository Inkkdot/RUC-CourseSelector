@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0\.."

where uv >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 uv，请先安装 uv：
    echo   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [1/2] 首次运行，正在同步依赖环境...
    uv sync
    if errorlevel 1 (
        pause
        exit /b 1
    )
)

echo [2/2] 正在启动本地 Web 控制台（仅绑定 127.0.0.1:18080）...
uv run --no-sync main.py gui --open
pause
