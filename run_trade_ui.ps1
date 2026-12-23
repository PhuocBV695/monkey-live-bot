$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
Write-Host "Syncing Binance internet time..." -ForegroundColor Yellow
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\sync_binance_time.py"
Write-Host "Starting Freqtrade (Binance USD-M Futures Isolated Adaptive 1.8x-4.5x Dynamic15mAdaptiveStrategy + FreqUI)..." -ForegroundColor Cyan
Write-Host "Open FreqUI at: http://127.0.0.1:18088" -ForegroundColor Green
& "$PSScriptRoot\.venv\Scripts\freqtrade.exe" trade `
  --config "$PSScriptRoot\user_data\config.json" `
  --strategy Dynamic15mAdaptiveStrategy `
  --userdir "$PSScriptRoot\user_data"
