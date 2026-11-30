# Registers a Windows scheduled task that runs the GTM daily autopilot every morning.
# Run it yourself in PowerShell when you want the schedule; this project never registers it
# on its own. Remove it again with:  Unregister-ScheduledTask -TaskName "SpyneGTM Daily" -Confirm:$false
param(
    [string]$Time = "08:00",
    [string]$Project = (Resolve-Path "$PSScriptRoot\..").Path,
    [string]$Extra = "--local-crm"
)
$gtm = Join-Path $Project ".venv\Scripts\gtm.exe"
$log = Join-Path $Project "data\digests\daily.log"
$action = New-ScheduledTaskAction -Execute "cmd.exe" `
    -Argument "/c `"`"$gtm`" daily run $Extra >> `"$log`" 2>&1`"" -WorkingDirectory $Project
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3)
Register-ScheduledTask -TaskName "SpyneGTM Daily" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Spyne GTM demo: find, audit, score, watch, draft, digest (no real email is sent)"
Write-Host "Scheduled daily at $Time. Digest files: $Project\data\digests"
