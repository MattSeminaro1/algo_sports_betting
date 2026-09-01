# Register the three long-running pieces as scheduled tasks so the system comes
# back on its own after a reboot.
#
#   .\install_tasks.ps1            # create/update the tasks
#   .\install_tasks.ps1 -Remove    # delete them
#
# INTERACTIVE, NOT "WHETHER USER IS LOGGED ON OR NOT".
# Every task here runs -LogonType Interactive under your own account. The daily
# scrape drives a HEADED Chrome to clear DataDome, and a headless-looking visit
# poisons .browser_profile for the next real run -- run_daily.cmd says the same
# thing for the same reason. A task set to run whether or not you are logged on
# gets session 0, which has no desktop, so Chrome cannot draw and the scrape
# fails in a way that looks like a bot check.
#
# The trade: these start at LOGON, not at boot. The machine must reach the
# desktop before anything runs.

param([switch]$Remove)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Py   = Join-Path $Root ".venv\Scripts\python.exe"
$User = "$env:USERDOMAIN\$env:USERNAME"

# Behind `tailscale serve`, which terminates TLS on the tailnet and proxies to
# loopback -- so the bind is 127.0.0.1 and the LAN cannot reach the port at all.
# --auth is not redundant: the bind now looks private, so auth-by-bind-address
# would switch off on the one path that is remotely reachable.
# Requires `tailscale serve --bg 8789` once; it persists across reboots.
$Bind  = "127.0.0.1"
$TsUrl = "https://desktop-p53n379.tail16be59.ts.net"

$Tasks = @(
  @{ Name = "algo: bridge"
     Args = "-m prediction.pickem_bridge"
     Desc = "PrizePicks capture bridge on 127.0.0.1:8788" },
  @{ Name = "algo: ui"
     Args = "-m prediction.pickem_ui --host $Bind --auth --url-base $TsUrl"
     Desc = "Slip monitor / ops UI, tailnet only" },
  @{ Name = "algo: agent daemon"
     Args = "-m run.agent_daemon"
     Desc = "Runs instructions sent from the phone, commits and pushes" }
)

if ($Remove) {
  foreach ($t in $Tasks) {
    if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
      Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false
      "removed $($t.Name)"
    }
  }
  return
}

if (-not (Test-Path $Py)) { throw "no venv python at $Py" }

foreach ($t in $Tasks) {
  $action = New-ScheduledTaskAction -Execute $Py -Argument $t.Args -WorkingDirectory $Root
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
  # RestartCount/Interval is the supervision: the agent daemon replaces itself
  # with execv after patching its own code, and a patch bad enough to fail at
  # import would otherwise leave it dead until someone noticed.
  $settings = New-ScheduledTaskSettingsSet `
      -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
      -ExecutionTimeLimit (New-TimeSpan -Days 0)
  $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

  Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
      -Settings $settings -Principal $principal -Description $t.Desc -Force | Out-Null
  "registered $($t.Name)"
}

""
"Start them now without logging out:"
foreach ($t in $Tasks) { "  Start-ScheduledTask -TaskName '$($t.Name)'" }
""
"The 5PM batch task is untouched -- it already exists as 'PrizePicks Daily 5PM CT'."
"Add the watchdog too if you want alerts when the batch goes quiet:"
"  see run/watchdog.py --setup, then schedule 'python -m run.watchdog' at 18:30"
