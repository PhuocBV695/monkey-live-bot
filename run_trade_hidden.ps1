$ErrorActionPreference = "Continue"
try { [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'Normal' } catch {}
$Root = $PSScriptRoot
Set-Location $Root

$LogDir = Join-Path $Root "user_data\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "bot_background.log"
$PidFile = Join-Path $LogDir "bot_background.pid"

# Prevent duplicate launcher instances
if (Test-Path $PidFile) {
    $oldPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
        exit 0
    }
}
$PID | Set-Content -Path $PidFile -Encoding ASCII

$FtExe = Join-Path $Root ".venv\Scripts\freqtrade.exe"
$PyExe = Join-Path $Root ".venv\Scripts\python.exe"
$SyncScript = Join-Path $Root "sync_binance_time.py"
$ConfigPath = Join-Path $Root "user_data\config.json"
$UserDir = Join-Path $Root "user_data"

while ($true) {
    # Prevent launcher log from growing unbounded
    if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt 5MB)) {
        Remove-Item -Force $LogFile -ErrorAction SilentlyContinue
    }
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $LogFile -Value "[$ts] Syncing Binance internet time before starting Freqtrade..."
    & $PyExe $SyncScript *>> $LogFile
    Add-Content -Path $LogFile -Value "[$ts] Starting Freqtrade (Dynamic15mAdaptiveStrategy - Cont5 1.8x-4.5x)..."
    & $FtExe trade `
        --config $ConfigPath `
        --strategy Dynamic15mAdaptiveStrategy `
        --userdir $UserDir `
        --logfile (Join-Path $LogDir "freqtrade.log") *>> $LogFile
    $code = $LASTEXITCODE
    $ts2 = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $LogFile -Value "[$ts2] Freqtrade exited with code $code. Restarting in 15s..."
    Start-Sleep -Seconds 15
}
