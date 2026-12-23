$ErrorActionPreference = "SilentlyContinue"
$Root = $PSScriptRoot
$PidFile = Join-Path $Root "user_data\logs\bot_background.pid"

# Stop watchdog launcher first so it does not respawn freqtrade
if (Test-Path $PidFile) {
    $launcherPid = (Get-Content $PidFile | Select-Object -First 1)
    if ($launcherPid) {
        Stop-Process -Id $launcherPid -Force
    }
    Remove-Item -Force $PidFile
}

# Stop any freqtrade process running from this workspace
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match "freqtrade|python") -and ($_.CommandLine -match [regex]::Escape($Root)) -and ($_.CommandLine -match "freqtrade")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
}

Write-Host "Freqtrade background bot stopped." -ForegroundColor Yellow
