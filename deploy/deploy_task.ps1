# What the elevated task `algo - deploy board_live` runs. Never call this by
# hand from a normal shell; run `python -m run.deploy`, which checks the code
# first and then starts the task (see run/deploy.py).
#
# WHY A TASK. board_live_service.ps1 must run elevated (it registers a Windows
# service), and every agent and scheduled job here runs as this user at
# "Limited". A task registered ONCE with "Run with highest privileges"
# (deploy/register_deploy_task.ps1) can be started by this same user without a
# UAC prompt -- that is how an agent deploys. The task runs this file and
# nothing else, so what the privilege buys is exactly one script.
#
# IT RECORDS ITS OWN RESULT in data/deploy_last.json, because the caller is not
# elevated and cannot read the task's exit code reliably. And if the deploy
# fails after the service was stopped (board_live_service.ps1 stops BEFORE it
# builds), it tries to start the service again: a failed deploy should leave
# the old build running, not nothing.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path $Root "data\logs"
$Result = Join-Path $Root "data\deploy_last.json"
New-Item -ItemType Directory -Force $Logs | Out-Null
$Log = Join-Path $Logs ("deploy_" + (Get-Date -Format "yyyy-MM") + ".log")

$started = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$head = (& git -C $Root rev-parse --short HEAD) 2>$null
$exit = 0
$err = ""
Start-Transcript -Path $Log -Append | Out-Null
try {
  "RUN START $(Get-Date) head=$head"
  & (Join-Path $PSScriptRoot "board_live_service.ps1")
} catch {
  $exit = 1
  $err = $_.Exception.Message
  "DEPLOY FAILED: $err"
  # By DISPLAY name: erlsrv registers the Windows service under a generated
  # name (board_live_board01dd...) whose display name is board_live_board_live.
  $svc = Get-Service -ErrorAction SilentlyContinue |
         Where-Object { $_.DisplayName -eq "board_live_board_live" } |
         Select-Object -First 1
  if ($svc -and $svc.Status -ne "Running") {
    try { Start-Service -Name $svc.Name; "restarted the existing service" }
    catch { "could not restart the service: $($_.Exception.Message)" }
  }
} finally {
  "RUN END $(Get-Date) (exit $exit)"
  Stop-Transcript | Out-Null
  @{ started = $started; ended = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds();
     exit = $exit; error = $err; head = $head } |
    ConvertTo-Json | Set-Content -Path $Result -Encoding utf8
}
exit $exit
