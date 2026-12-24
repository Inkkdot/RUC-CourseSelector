param(
    [string]$Name = "RUC-CourseSelector"
)

$ErrorActionPreference = "Stop"
$Root = Resolve-Path "$PSScriptRoot\.."
Set-Location $Root

Write-Host "准备使用 PyInstaller 打包 Windows 单文件可执行程序..." -ForegroundColor Cyan
uv run --with pyinstaller pyinstaller `
    --onefile `
    --clean `
    --noconfirm `
    --name $Name `
    --add-data "extensions;extensions" `
    --hidden-import "src.gui_ui" `
    --hidden-import "tzdata" `
    main.py

Write-Host "打包完成：dist\$Name.exe" -ForegroundColor Green
Write-Host "提示：未签名单文件 EXE 首次运行可能触发 Windows SmartScreen 提示，属正常现象。" -ForegroundColor Yellow
