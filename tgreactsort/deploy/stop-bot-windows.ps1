# 安全停止 Windows 背景執行中的 Telegram 機器人
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $projectDir 'bot-service.pid'

if (-not (Test-Path $pidFile)) {
    Write-Host 'Telegram 機器人未執行（找不到 bot-service.pid）。'
    exit 0
}

$targetPid = (Get-Content $pidFile -Raw).Trim()
if ($targetPid -notmatch '^\d+$') {
    Write-Host 'PID 檔格式異常，未執行停止動作。'
    exit 1
}

$proc = Get-CimInstance Win32_Process -Filter "ProcessId = $targetPid" -ErrorAction SilentlyContinue
if ($null -ne $proc -and $proc.CommandLine -like '*telegram_bot.py*') {
    Stop-Process -Id ([int]$targetPid) -ErrorAction Stop
    Remove-Item $pidFile -ErrorAction SilentlyContinue
    Write-Host "已安全停止 Telegram 機器人（PID: $targetPid）。"
} else {
    Write-Host '目標程序已不在執行，清除殘留 PID 檔。'
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}
