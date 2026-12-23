$ErrorActionPreference = "SilentlyContinue"
$TaskName = "FreqtradeCryptoBot"

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Unregister-ScheduledTask -TaskName "FreqtradeIPWatcher" -Confirm:$false
$lnkPath = Join-Path ([Environment]::GetFolderPath("Startup")) "FreqtradeCryptoBot.lnk"
if (Test-Path $lnkPath) {
    Remove-Item -Force $lnkPath
}
Write-Host "Freqtrade auto-start scheduled tasks removed." -ForegroundColor Yellow
