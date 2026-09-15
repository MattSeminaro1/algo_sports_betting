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
$TsUrl = "https://mattspc.tail16be59.ts.net"

# NO COLONS IN TASK NAMES. Task Scheduler treats ':' as a namespace separator
# and rejects the name with a bare "The parameter is incorrect" -- which says
# nothing about the name and sent this on a long detour through settings and
# principals. Every task below used to be "algo: something" and every
# registration silently failed.
$Tasks = @(
  # "algo - bridge" (prediction.pickem_bridge, port 8788) retired 2026-09-15 --
  # superseded by BoardLive.Relay (phx/board_live), which the extension now
  # dials into on the same port with zero JS changes. See
  # phx/board_live's Docs tab ("BoardLive.Relay") for the full writeup.
  @{ Name = "algo - ui"
     Args = "-m prediction.pickem_ui --host $Bind --auth --url-base $TsUrl"
     Desc = "Slip monitor / ops UI, tailnet only" },
  @{ Name = "algo - agent daemon"
     Args = "-m run.agent_daemon"
     Desc = "Runs instructions sent from the phone, commits and pushes" },
  # Datasette over the archive. Replaced a hand-rolled /analytics page that did
  # a worse job of the same thing. Binds to localhost -- Datasette ships no
  # authentication, so reach it the way the rest of this box is reached:
  #   tailscale serve --bg --https=8443 http://127.0.0.1:8790
  @{ Name = "algo - explore"
     Args = "-m run.explore"
     Desc = "Datasette on 8790: browse, facet, query and export the archive" },
  # Grafana on 3000, reading board.db directly through
  # frser-sqlite-datasource. Portable build in .tools/ -- no admin, no Windows
  # service. Dashboards are provisioned from deploy/grafana/, so they live in
  # git rather than only in Grafana's own database.
  @{ Name = "algo - dashboards"
     Args = "-m run.dashboards"
     Desc = "Grafana on 3000: trends, freshness, job drift, tier rates" },
  # The event-log collector. A SERVICE, not a job: player-prop tick history is
  # write-once-or-lose-forever -- ParlayAPI sells no historical props at any
  # price -- so an hour not captured is an hour that never existed. It ran
  # unsupervised until now, which is why `run.doctor` had it at "unsupervised,
  # 41.6h" while every other feed was checked.
  #
  # `--sports auto` re-reads the board each start, so a league coming into
  # season is picked up on the next restart rather than needing an edit here.
  # NOT through a .cmd wrapper, unlike the one-shot jobs. Task Scheduler kills
  # the process it launched, and a wrapper's python is a GRANDCHILD -- measured
  # 2026-09-07, Stop-ScheduledTask returned, the task went to Ready, and the
  # collector kept running unsupervised. A service has to stay killable by the
  # thing that started it, so it logs itself via --log instead.
  @{ Name = "algo - stream"
     Args = "-u -m run.stream --sports auto --log"
     Desc = "ParlayAPI websocket collector: every quote into the event log" }
)

# Scheduled one-shot jobs, as opposed to the long-running services above.
# 8AM CT for the audit because books post player props on the MORNING of the
# game -- auditing the night before measures a board they have not priced yet
# and reports gaps that are really just timing.
$Jobs = @(
  @{ Name = "algo - coverage audit 8AM CT"
     Cmd  = Join-Path $Root "run_coverage_audit.cmd"
     At   = "08:00"
     Desc = "Studies ParlayAPI sports/markets against the board, maps what it can, tests, pushes, notifies" },
  @{ Name = "algo - account batch"
     Cmd  = Join-Path $Root "run_account.cmd"
     At   = "09:00"
     Desc = "Balances, entries, two live ledger months, then mine wagers" },
  # Through a wrapper, so its findings reach data\logs rather than a discarded
  # pipe. The alerts table belongs to another path, so before this the only
  # record of an 18:30 push was the phone that received it.
  @{ Name = "algo - watchdog"
     Cmd  = Join-Path $Root "run_watchdog.cmd"
     At   = "18:30"
     Desc = "Alerts when the batch, settlement or account polling goes quiet" },
  # 03:00 local, which is safely past the 19:00-local UTC date rollover the
  # event log partitions on, so yesterday's partitions are long closed.
  # Measured 14.5x on the real archive: this job is the difference between
  # six months of stream fitting in 512GB and needing 2TB.
  @{ Name = "algo - compact events"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.compact_events"
     At   = "03:00"
     Desc = "Gzips finished event-log partitions after verifying each copy" },
  # 10:00, comfortably after every West Coast game has ended (a 22:10 Pacific
  # start finishes around 01:30 local) and before the 17:00 board scrape, so
  # each day's board finds its games already there to link to. Ordered: games
  # must exist before outcomes can attach to them.
  @{ Name = "algo - sync games"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.sync_games --days 4"
     At   = "10:00"
     Desc = "Creates the games dimension from MLB's schedule; the only source that knows home from away" },
  @{ Name = "algo - settle outcomes"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.settle_outcomes --days 2"
     At   = "10:20"
     Desc = "Records actual stat values from final box scores -- the ground truth every hit rate is measured against" },
  # 17:10, right after the 17:00 scan writes matched_latest.jsonl and while the
  # games are still ahead. linestore REFUSES a quote taken after first pitch,
  # so a run scheduled later stores nothing at all rather than storing
  # something contaminated -- watch the `frozen` count if this ever moves.
  @{ Name = "algo - snapshot lines"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.snapshot_lines"
     At   = "17:10"
     Desc = "Retains the book consensus before the next run overwrites matched_latest.jsonl" },
  # 10:30, right after settlement, so the numbers are the freshest they will be
  # all day. Reports what the archive learned and whether the machine is well;
  # it never says "place this bet" -- that is run.alerts, which stays off until
  # a rule backtests. A digest you can trust to be boring is one you keep
  # reading, and the day it says something surprising you will believe it.
  @{ Name = "algo - digest"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.digest --push"
     At   = "10:30"
     Desc = "Daily push: archive growth, tier rates, job health, anything wrong" },
  # 04:00, after compaction and before anything writes. No-ops with a clear
  # message until "backup_path" is set in config.local.json, so registering it
  # ahead of having a drive costs nothing.
  #
  # data/raw is the most irreplaceable thing on this machine: each file is one
  # scrape of a board that no longer exists, and PrizePicks serves no history.
  # board.db is merely painful -- run.backfill rebuilds it from raw.
  @{ Name = "algo - backup"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.backup"
     At   = "04:00"
     Desc = "Verified copy of raw payloads, the event log and the database" },
  # HOURLY, not daily. A metric sampled once a day is not a trend, it is a
  # sequence of unrelated points -- you cannot see the shape of a failure in
  # it. ~20ms per sample against indexed counts; a year is a few megabytes for
  # the ability to see that the archive flatlined on Tuesday.
  @{ Name = "algo - sample metrics"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.sample_metrics --quiet"
     At   = "00:05"
     EveryHours = 1
     Desc = "Hourly time-series sample: archive growth, freshness, failures" }
)

if ($Remove) {
  foreach ($t in ($Tasks + $Jobs)) {
    if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
      Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false
      "removed $($t.Name)"
    }
  }
  return
}

if (-not (Test-Path $Py)) { throw "no venv python at $Py" }

$failed = @()

foreach ($t in $Tasks) {
  # A service may name a .cmd wrapper instead of running python directly, to
  # get its stdout into data\logs. Task Scheduler gives a bare python.exe
  # action no console and no redirection, so everything the process says is
  # written to a discarded pipe -- which for the collector meant its
  # subscription changes and refusal messages were unreadable.
  $exe = if ($t.Cmd) { $t.Cmd } else { $Py }
  $action = New-ScheduledTaskAction -Execute $exe -Argument $t.Args -WorkingDirectory $Root
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
  # RestartCount/Interval is the supervision: the agent daemon replaces itself
  # with execv after patching its own code, and a patch bad enough to fail at
  # import would otherwise leave it dead until someone noticed.
  $settings = New-ScheduledTaskSettingsSet `
      -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
      -ExecutionTimeLimit (New-TimeSpan -Days 0)
  $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

  # -ErrorAction Stop, and the success line printed only AFTER it returns.
  # Without it Register-ScheduledTask failed non-terminating, the loop carried
  # on, and the script reported "registered" for six tasks none of which
  # existed. A installer that lies about success is worse than one that fails.
  try {
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description $t.Desc `
        -Force -ErrorAction Stop | Out-Null
    "registered $($t.Name)"
  } catch {
    $failed += "$($t.Name): $($_.Exception.Message)"
    "FAILED   $($t.Name): $($_.Exception.Message)"
  }
}

foreach ($j in $Jobs) {
  $action = if ($j.Arg) {
    New-ScheduledTaskAction -Execute $j.Cmd -Argument $j.Arg -WorkingDirectory $Root
  } else {
    New-ScheduledTaskAction -Execute $j.Cmd -WorkingDirectory $Root
  }
  # StartWhenAvailable so a missed run (asleep, powered off) fires on the next
  # wake rather than being skipped -- the same setting the 5PM batch uses, and
  # the reason a missed morning self-heals.
  $settings = New-ScheduledTaskSettingsSet `
      -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -StartWhenAvailable -WakeToRun `
      -ExecutionTimeLimit (New-TimeSpan -Hours 2)
  # Most jobs are daily. A few need to sample more often than that -- a metric
  # taken once a day cannot show a trend, only a sequence of unrelated points.
  if ($j.EveryHours) {
    $trigger = New-ScheduledTaskTrigger -Once -At $j.At `
        -RepetitionInterval (New-TimeSpan -Hours $j.EveryHours)
  } else {
    $trigger = New-ScheduledTaskTrigger -Daily -At $j.At
  }
  $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

  try {
    Register-ScheduledTask -TaskName $j.Name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description $j.Desc `
        -Force -ErrorAction Stop | Out-Null
    $cadence = if ($j.EveryHours) { "every $($j.EveryHours)h from $($j.At)" }
               else { "daily $($j.At)" }
    "registered $($j.Name)  ($cadence)"
  } catch {
    $failed += "$($j.Name): $($_.Exception.Message)"
    "FAILED   $($j.Name): $($_.Exception.Message)"
  }
}

""
# Verify against Task Scheduler rather than trusting the loop above. The whole
# reason the 8AM audit never ran is that six "registered" lines were printed
# for tasks that did not exist.
$live = @(Get-ScheduledTask -ErrorAction SilentlyContinue |
          Where-Object { $_.TaskName -like 'algo - *' })
"VERIFIED: $($live.Count) of $($Tasks.Count + $Jobs.Count) tasks exist in Task Scheduler"
foreach ($l in $live) { "   $($l.TaskName)" }
if ($failed) {
  ""
  "FAILURES:"
  foreach ($f in $failed) { "   $f" }
  throw "$($failed.Count) task(s) failed to register"
}

""
"Start the services now without logging out:"
foreach ($t in $Tasks) { "  Start-ScheduledTask -TaskName '$($t.Name)'" }
""
"The 5PM scan is untouched -- it already exists as 'PrizePicks Daily 5PM CT'."
""
"NOTE: the mapping audit only results in a CODE CHANGE while"
"'algo: agent daemon' is running. Without it the audit still runs and queues"
"the work; it simply waits."
