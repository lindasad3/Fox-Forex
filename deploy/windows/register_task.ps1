# Registers a Windows scheduled task that runs the agent every hour at :05.
# Run once in PowerShell from the repository folder:
#   powershell -ExecutionPolicy Bypass -File deploy\windows\register_task.ps1
# Remove it with:  Unregister-ScheduledTask -TaskName FoxForexAgent
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$bat = Join-Path $repo "deploy\windows\run_agent.bat"
$start = (Get-Date).Date.AddHours((Get-Date).Hour + 1).AddMinutes(5)
$action = New-ScheduledTaskAction -Execute "`"$bat`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "FoxForexAgent" -Action $action -Trigger $trigger -Settings $settings `
  -Description "Fox-Forex agent - MT5 demo - every hour" -Force | Out-Null
Write-Host "Task FoxForexAgent registered: every hour from $start (log: $repo\state\task.log)"
