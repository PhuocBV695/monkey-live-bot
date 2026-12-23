$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
Write-Host "Starting Freqtrade Webserver (Backtest + Download Data + Chart Compare UI)..." -ForegroundColor Cyan
Write-Host "Open FreqUI at: http://127.0.0.1:18088" -ForegroundColor Green
& "$PSScriptRoot\.venv\Scripts\freqtrade.exe" webserver `
  --config "$PSScriptRoot\user_data\config.json" `
  --userdir "$PSScriptRoot\user_data"
