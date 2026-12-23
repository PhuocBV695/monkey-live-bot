$ErrorActionPreference = "SilentlyContinue"
$TaskName = "FreqtradeCryptoBot"

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Unregister-ScheduledTask -TaskName "FreqtradeIPWatcher" -Confirm:$false
$lnkPath = Join-Path ([Environment]::GetFolderPath("Startup")) "FreqtradeCryptoBot.lnk"
if (Test-Path $lnkPath) {
    Remove-Item -Force $lnkPath
}
Write-Host "Da go bo tu khoi dong cung Windows cho Freqtrade." -ForegroundColor Yellow
