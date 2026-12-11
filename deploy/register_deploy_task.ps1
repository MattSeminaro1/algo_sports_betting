# ONE-TIME, ELEVATED: register the task that lets agents deploy board_live.
#
#   .\deploy\register_deploy_task.ps1           # register (or replace)
#   .\deploy\register_deploy_task.ps1 -Remove   # unregister
#
# Registers `algo - deploy board_live`: no trigger, run on demand, as THIS
# user with "Run with highest privileges", running deploy\deploy_task.ps1 and
# nothing else. Afterwards this user can start it from a normal shell
# (`schtasks /run`), which is what `python -m run.deploy` does -- so an agent,
# the pulse's auto-deploy, or you can ship board_live without a UAC prompt.
#
# WHAT THAT GRANTS: whoever can commit to this repo can, by committing, have
# deploy\board_live_service.ps1 run elevated. run.deploy will not start the
# task unless phx/board_live is committed and its tests and a prod compile
# pass, but those are gates on the code, not on who wrote it. Decided by the
# operator on 2026-10-15 ("let agents deploy"). -Remove takes it back.
#
# Separate from install_tasks.ps1 on purpose: that one registers the regular
# schedule at Limited and must not grow an elevated task by accident.

param([switch]$Remove)
$ErrorActionPreference = "Stop"
$TaskName = "algo - deploy board_live"

if (-not ([Security.Principal.WindowsPrincipal] `
          [Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw "must run elevated -- a highest-privileges task needs admin to register"
}

if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  "removed $TaskName"
  return
}

$Script = Join-Path $PSScriptRoot "deploy_task.ps1"
if (-not (Test-Path $Script)) { throw "missing $Script" }
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Script`"" `
  -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
# Interactive: runs only while this user is logged on, like every other task
# here, and needs no stored password.
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive `
  -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal `
  -Settings $settings -Description ("Builds and restarts the board_live " +
  "service. Started by python -m run.deploy; see deploy/deploy_task.ps1.") `
  -Force | Out-Null
"registered '$TaskName' for $user (highest privileges, on demand)"
"test it from a NORMAL shell:  .venv\Scripts\python.exe -m run.deploy"
