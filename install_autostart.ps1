$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$VbsPath = Join-Path $Root "start_bot_hidden.vbs"
$TaskName = "FreqtradeCryptoBot"

try {
    $action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$VbsPath`"" -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -MultipleInstances IgnoreNew

    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Description "Auto-start Freqtrade Futures LightGBM bot silently on Windows logon" `
        -Force | Out-Null

    Write-Output "AUTOSTART_METHOD: TaskScheduler ($TaskName)"

    # Register 5-minute silent public IP watcher (notifies Telegram on IP change)
    $IpTaskName = "FreqtradeIPWatcher"
    $PywExe = Join-Path $Root ".venv\Scripts\pythonw.exe"
    $IpScript = Join-Path $Root "check_ip_notify.py"
    $ipAction = New-ScheduledTaskAction -Execute $PywExe -Argument "`"$IpScript`"" -WorkingDirectory $Root
    $ipTrigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 5)
    $ipLogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $ipSettings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
        -MultipleInstances IgnoreNew

    Register-ScheduledTask `
        -TaskName $IpTaskName `
        -Action $ipAction `
        -Trigger @($ipTrigger, $ipLogonTrigger) `
        -Settings $ipSettings `
        -Description "Check public IPv4 every 5 minutes and alert Telegram if WiFi IP changes for Binance whitelist" `
        -Force | Out-Null

    Write-Output "IP_WATCHER_TASK: TaskScheduler ($IpTaskName, every 5 min)"
} catch {
    Write-Output "TaskScheduler note: $($_.Exception.Message)"
    Write-Output "Falling back to Windows User Startup folder shortcut..."
    $startupDir = [Environment]::GetFolderPath("Startup")
    $lnkPath = Join-Path $startupDir "FreqtradeCryptoBot.lnk"
    $ws = New-Object -ComObject WScript.Shell
    $sc = $ws.CreateShortcut($lnkPath)
    $sc.TargetPath = "wscript.exe"
    $sc.Arguments = "`"$VbsPath`""
    $sc.WorkingDirectory = $Root
    $sc.WindowStyle = 7
    $sc.Save()
    Write-Output "AUTOSTART_METHOD: StartupFolder ($lnkPath)"
}
