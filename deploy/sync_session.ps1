param(
    [Parameter(Mandatory=$true)][string]$RemoteHost,
    [string]$RemoteDir = "/opt/RUC-CourseSelector",
    [string]$DataDir = "$PSScriptRoot\..\.data",
    [string]$IdentityFile = "$env:USERPROFILE\.ssh\id_rsa"
)

$ErrorActionPreference = "Stop"

$sessionFile = Join-Path $DataDir "query-session.json"
$targetsFile = Join-Path $DataDir "targets.json"

if (-not (Test-Path $sessionFile)) {
    throw "未找到 $sessionFile，请先在本地运行 choose 或 choose --observe-only。"
}

$sshArgs = @()
if ($IdentityFile -and (Test-Path $IdentityFile)) {
    $sshArgs += @("-i", $IdentityFile)
}

Write-Host "同步会话文件至 ${RemoteHost}:${RemoteDir}/.data/ ..."
& ssh @sshArgs $RemoteHost "mkdir -p '$RemoteDir/.data' && chmod 700 '$RemoteDir/.data'"
if ($LASTEXITCODE -ne 0) { throw "远端创建目录失败。" }

if (Test-Path $targetsFile) {
    & scp @sshArgs $targetsFile "${RemoteHost}:${RemoteDir}/.data/targets.json.tmp"
    if ($LASTEXITCODE -ne 0) { throw "上传 targets.json 失败。" }
    & ssh @sshArgs $RemoteHost "chmod 600 '$RemoteDir/.data/targets.json.tmp' && mv '$RemoteDir/.data/targets.json.tmp' '$RemoteDir/.data/targets.json'"
} else {
    Write-Host "未找到 targets.json，仅同步 query-session.json（适用于 observe 只读观测模式）。"
}

& scp @sshArgs $sessionFile "${RemoteHost}:${RemoteDir}/.data/query-session.json.tmp"
if ($LASTEXITCODE -ne 0) { throw "上传 query-session.json 失败。" }
& ssh @sshArgs $RemoteHost "chmod 600 '$RemoteDir/.data/query-session.json.tmp' && mv '$RemoteDir/.data/query-session.json.tmp' '$RemoteDir/.data/query-session.json'"

Write-Host "同步完成。远端 --watch-session 进程将在 5 秒内自动热重载新会话。"
