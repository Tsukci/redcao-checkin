# Register Windows daily task: RedcaoDailyCheckin (daily 00:05, run if missed)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = Join-Path $projectDir '.venv\Scripts\pythonw.exe'
$script = Join-Path $projectDir 'checkin.py'
if (-not (Test-Path $pythonw)) { throw "Missing $pythonw - create .venv and install requirements.txt first" }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $projectDir
$trigger = New-ScheduledTaskTrigger -Daily -At '00:05'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'RedcaoDailyCheckin' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Daily check-in for mail.redcao.com dashboard via existing Edge session (no MCP quota used)' -Force | Out-Null
Write-Host 'Registered scheduled task RedcaoDailyCheckin: daily 00:05'
Get-ScheduledTask -TaskName 'RedcaoDailyCheckin' | Format-List TaskName, State
