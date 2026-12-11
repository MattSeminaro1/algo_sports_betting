# Register the long-running pieces as scheduled tasks so the system comes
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
# DESKTOP before anything runs -- being powered on is not enough.
#
# THE 2026-09-15 OUTAGE, and what is NOT in this file because of it.
# The box rebooted at 09:31 and nobody logged in until 19:14, so everything
# here was dead for ten hours on a machine that was powered on the whole time.
# The live archive has the hole to prove it (data\events\date=2026-09-15), and
# nothing alerted, because a task that never started logs no failure.
#
# phx/board_live was the worst of it and is no longer here at all. It drives no
# browser -- it is Elixir and Bandit, wanting a port and a disk -- so waiting
# for a desktop was never anything but a liability for it. It now runs as a
# real Windows SERVICE under erlsrv, Erlang's own service wrapper, installed by
#   .\deploy\board_live_service.ps1
# which starts it at boot with nobody logged in and hands restart duty to the
# Service Control Manager. Anything else added here that does not need a
# desktop belongs there too, not in this file.

param([switch]$Remove)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Py   = Join-Path $Root ".venv\Scripts\python.exe"
$User = "$env:USERDOMAIN\$env:USERNAME"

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
  # "algo - ui" (prediction.pickem_ui, port 8789) retired 2026-09-16 -- the
  # only UI is phx/board_live (the board_live_board_live service, see
  # deploy/board_live_service.ps1); its Control tab queues agent-daemon work.
  @{ Name = "algo - agent daemon"
     Args = "-m run.agent_daemon"
     Desc = "Runs instructions sent from the phone, commits and pushes" },
  # Grafana on 3000, reading board.db directly through
  # frser-sqlite-datasource. Portable build in .tools/ -- no admin, no Windows
  # service. Dashboards are provisioned from deploy/grafana/, so they live in
  # git rather than only in Grafana's own database.
  @{ Name = "algo - dashboards"
     Args = "-m run.dashboards"
     Desc = "Grafana on 3000: trends, freshness, job drift, tier rates" }
  # NO TRAILING COMMA ON THE LAST ENTRY. `},` followed by comments and then the
  # closing paren is a PowerShell parse error -- "Missing expression after
  # ','" -- and it is silent until someone runs the file. Retiring
  # "algo - stream" on 2026-09-14 left exactly that: the entry was deleted and
  # its comment kept, stranding the previous entry's comma. THIS WHOLE FILE
  # WAS UNRUNNABLE FROM THEN UNTIL 2026-09-15, which is its own small disaster:
  # the fix for the 2026-09-15 outage was to register something, and the
  # installer that registers things would not parse. A parse check now runs in
  # tests/test_install_tasks.py so it cannot happen quietly again.
  #
  # "algo - stream" (run/stream.py, the event-log collector) retired
  # 2026-09-15. Its live-quote role was superseded by BoardLive.ParlaySocket on
  # 2026-09-11, and its DURABLE half by BoardLive.Archive on the same date --
  # which writes venue=board_live in this same event-log directory convention.
  # Between 2026-09-14 and 2026-09-15 the comment here, run\doctor.py and
  # shared\eventlog.py all said that durable half had "no replacement"; all
  # three were wrong, and were corrected on 2026-09-15 after the archive was
  # found holding 284MB for a single day.
  #
  # What genuinely did NOT carry over: RAW capture. BoardLive.Archive subscribes
  # to "board:matched", so it persists rows that MATCHED the PrizePicks board.
  # run/stream.py wrote every tick from every book, matched or not. Backtesting
  # anything the board never listed still needs deliberate new work.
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
  # 10:05, ahead of the 10:30 digest that quotes its closing line. Later would
  # read a fuller archive -- settle_outcomes is 10:20, backfill 10:50 -- but
  # the digest would then quote YESTERDAY's report as today's. A slightly
  # staler read that is actually delivered beats a fresher one nobody sees.
  @{ Name = "algo - analyst"
     Cmd  = Join-Path $Root "run_analyst.cmd"
     At   = "10:05"
     Desc = "Read-only agent: audits the archive for what looks wrong, into the digest" },
  # THE REST OF THE TEAM. Placed by cost and by who they compete with, not by
  # tidiness: the two that read the whole repository (streaming, sre) cost ~$5.83
  # of session quota each and run before working hours, because that quota is
  # shared with the human who owns the box and the failure mode is being locked
  # out of your own editor at 10am. See agents/budget.py.
  #
  # The SRE also fires on a watchdog finding (run/watchdog.py::dispatch_sre).
  # This is the sweep that catches what the finding allowlist does not.
  @{ Name = "algo - agent streaming"
     Cmd  = Join-Path $Root "run_agent.cmd"
     Arg  = "streaming"
     At   = "06:30"
     Desc = "Coverage agent: every board row matched to something that can price it" },
  @{ Name = "algo - agent sre"
     Cmd  = Join-Path $Root "run_agent.cmd"
     Arg  = "sre"
     At   = "07:00"
     Desc = "SRE agent daily sweep; also dispatched by the watchdog on a finding" },
  # AFTER the 10:00-10:50 chain rather than inside it. The PM reads the other
  # agents' reports and the job log, so it is worth strictly more once the
  # morning's work has finished than it is racing it.
  @{ Name = "algo - agent pm"
     Cmd  = Join-Path $Root "run_agent.cmd"
     Arg  = "pm"
     At   = "11:15"
     Desc = "Ranks the backlog from the team's reports; cannot dispatch anyone" },
  # WEEKLY, not daily. Documentation drift accrues over weeks, and a repo-wide
  # pass costs the same $5.83 whether or not anything has changed since
  # yesterday -- six of those a week buys nothing.
  @{ Name = "algo - agent writer"
     Cmd  = Join-Path $Root "run_agent.cmd"
     Arg  = "writer"
     At   = "06:00"
     Weekly = "Sunday"
     Desc = "Keeps documentation honest about the code; prose and docstrings only" },
  # Through a wrapper, so its findings reach data\logs rather than a discarded
  # pipe. The alerts table belongs to another path, so before this the only
  # record of an 18:30 push was the phone that received it.
  @{ Name = "algo - watchdog"
     Cmd  = Join-Path $Root "run_watchdog.cmd"
     At   = "18:30"
     Desc = "Alerts when the batch, settlement or account polling goes quiet" },
  # EVERY 5 MINUTES, and only the live feed -- not the other eleven checks.
  #
  # The watchdog's checks are about daily things (settlement 36h, board 26h,
  # outcomes 36h); running those this often is pure cost, and check_credits
  # makes a network call each time. The live feed is the one failure measured
  # in minutes and the one that is UNRECOVERABLE: a book's quote on a game that
  # has started cannot be bought back at any price.
  #
  # Only safe at this cadence because shared/alertstate.py now suppresses
  # repeats. Before that, this would have meant 288 high-priority pushes a day
  # and you would have stopped reading them -- worse than not checking.
  #
  # Also where the dead man's switch is pinged, so the ping stops when the box
  # does. That is the only signal in this repo that survives the machine dying.
  @{ Name = "algo - pulse"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.pulse"
     At   = "00:02"
     EveryMinutes = 5
     Desc = "Fast live-feed check and dead man's switch ping" },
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
     Desc = "Creates the games dimension -- who plays whom and when -- from MLB's schedule, ParlayAPI for upcoming fixtures in every other league, and ESPN for games already played. Writes no results; nothing can be graded until the fixture exists" },
  # EVERY 30 MINUTES THROUGH THE AFTERNOON, not once. A lineup posted at noon
  # is not final -- scratches happen up to first pitch -- so a single morning
  # fetch would confirm players who are later pulled, which is worse than no
  # confirmation because the push treats it as evidence. Upserted, so
  # re-running only refreshes `updated`.
  # EVERY 10 MINUTES, ALL DAY. The PrizePicks board now comes from ParlayAPI
  # (DataDome blocked the scraper's IP on 2026-10-13), and ParlayAPI collects
  # PrizePicks every 1-5 minutes, so ten is as fresh as the source for a
  # third of the credit budget (~340k/month of 1,000,000; see run/poll_board.py
  # for the arithmetic). Each poll: board -> board.db + pp_line_history,
  # match -> matched_latest.jsonl, snapshot -> closing_lines.
  @{ Name = "algo - poll board"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.poll_board"
     At   = "00:04"
     EveryMinutes = 10
     Desc = "PrizePicks board off ParlayAPI into board.db, line history, match against the books, closing lines -- no request to PrizePicks" },
  @{ Name = "algo - sync lineups"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.sync_lineups"
     At   = "11:00"
     EveryMinutes = 30
     Desc = "Today's confirmed MLB batting orders and probable pitchers, so the live app can tell a scratch from a soft line" },
  @{ Name = "algo - settle outcomes"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.settle_outcomes --days 2"
     At   = "10:20"
     Desc = "Records actual stat values from final MLB box scores -- the ground truth every hit rate is measured against" },
  # 10:35, after settle outcomes: the two write the same `outcomes` table from
  # different sources (mlb_statsapi and espn), and running them apart keeps a
  # failure in one attributable on its own runlog row.
  @{ Name = "algo - settle espn"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.settle_espn --days 2"
     At   = "10:35"
     Desc = "Same, for NFL / CFB / NBA / WNBA / NHL -- the leagues MLB's own API does not cover, so their props can be graded at all" },
  # 10:50, after BOTH settle jobs.
  #
  # WITHOUT THIS THE ARCHIVE STARVES, and it did. `materialize_graded` builds
  # graded_legs by joining `outcomes` to the live `board` table -- but every
  # scrape prunes the board past ~36h, so by 10:20 the next morning the rows
  # the join needs are already gone. Measured 2026-09-26:
  #
  #     slate    graded_legs before    after this backfill
  #     09-23         1,170                  9,155
  #     09-24           277                  6,224
  #     09-25           143                  6,464
  #
  # settle_outcomes wrote 10,255 outcome rows that morning and captured 233
  # legs from them. data/raw still holds the boards, so replaying them
  # recovers what the prune removed. Cheap: 6 snapshots, no network beyond
  # the free schedule and box-score calls both settle jobs already make.
  # PAPER TRADING, in two halves at the two moments they can work.
  #
  # RECORD at 17:25, just after push compare (17:20) and the snapshot (17:10):
  # the report exists, the games have not started, and the entry is therefore a
  # PREDICTION rather than a backtest. That ordering is the whole value -- this
  # archive has produced a correlation lift that backtested beautifully and
  # replicated at r = 0.027, so a record fixed before the outcome existed is
  # worth more than a much larger one that was not.
  #
  # SETTLE at 11:05, after settle_outcomes (10:20), settle_espn (10:35) and
  # backfill (10:50) have written the ground truth. Settling before them finds
  # nothing gradeable and marks good entries "ungradeable" -- which is honest but
  # wastes the slate, since only pending entries are ever revisited.
  @{ Name = "algo - paper record"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.paper --record"
     At   = "17:25"
     Desc = "Records what the report recommended, before the games are played" },
  # THE SIMULATED BETTOR, hourly from 09:00 through the evening.
  #
  # WHY MORE OFTEN THAN THE PUSH. The 17:25 record captures three to six entries
  # a day, so a section needs a fortnight to reach a sample worth reading. The
  # board is rewritten continuously by the websocket and the extension, so an
  # 11am recommendation is a genuinely different one from the 5pm push -- and
  # PrizePicks entries lock at game time, which makes it a real placeable bet
  # rather than a retrospective pick.
  #
  # WHY IT IS NOT max_by(line_edge) IN DISGUISE: the unique index dedupes on the
  # LEG SET, so re-sampling an unchanged recommendation records nothing, and
  # these rows are tagged trigger='auto' and never summed with the push. See the
  # trigger column comment in shared/paperstore.py.
  #
  # ELIXIR ONLY -- the batch report needs a headed Chrome and ~24 ParlayAPI
  # credits per run and would return almost the same answer, since its inputs
  # have not changed.
  @{ Name = "algo - paper auto"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.paper --auto"
     At   = "09:00"
     EveryHours = 1
     Desc = "Simulated bettor: places any +EV entry the live board offers" },
  @{ Name = "algo - paper settle"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.paper --settle"
     At   = "11:05"
     Desc = "Prices yesterday's recommendations against what actually happened" },
  @{ Name = "algo - backfill graded"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.backfill --all-leagues --limit 6"
     At   = "10:50"
     Desc = "Replays the recent raw board snapshots so yesterday's props can still be graded -- the live board is pruned before the settle jobs run, and without this the archive records a few hundred legs a day instead of several thousand" },
  # 17:10, right after the 17:00 scan writes matched_latest.jsonl and while the
  # games are still ahead. linestore REFUSES a quote taken after first pitch,
  # so a run scheduled later stores nothing at all rather than storing
  # something contaminated -- watch the `frozen` count if this ever moves.
  @{ Name = "algo - snapshot lines"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.snapshot_lines"
     At   = "17:10"
     Desc = "Retains the book consensus before the next run overwrites matched_latest.jsonl" },
  # 17:20, ten minutes after snapshot lines and twenty after the batch, so the
  # report exists and the live node has seen the same board.
  #
  # READS THE BATCH'S OWN REPORT rather than re-running it. daily.py exists to
  # PUSH, and a second run either suppresses that notification or sends it
  # twice; the 17:00 run already wrote everything this needs.
  #
  # NO REPORT IS A SKIP, NOT A FAILURE. batch_pickem.daily is not registered
  # here, so "nothing to compare today" is the ordinary state and must not
  # light up the doctor's task check every morning.
  #
  # IT IS NOT "RUN BY HAND", WHICH IS WHAT THIS COMMENT SAID UNTIL 2026-10-03.
  # It is a scheduled task -- "PrizePicks Daily 5PM CT", daily at 17:00 since
  # 2026-09-09 -- registered outside this installer and therefore outside
  # run/doctor.py's EXPECTED_TASKS, which is a different thing from unscheduled.
  # That mattered: on 2026-10-02 the scan died at 17:05:46, this job recorded
  # {"skipped": "no batch report"} with status ok at 17:20, and the stale word
  # "by hand" was the reason nobody expected otherwise. The skip stays a skip
  # -- from here a quiet evening and a dead scan still look identical -- but
  # the scan now opens its own `runs` row (batch_pickem/daily.py's cli()), so
  # the question "did it run and fail" is answered in v_job_health instead of
  # being inferred from this job's silence.
  @{ Name = "algo - push compare"
     Cmd  = Join-Path $Root ".venv\Scripts\python.exe"
     Arg  = "-m run.compare_push --from-report --live --record"
     At   = "17:20"
     Desc = "Diffs what batch_pickem recommended against what the live app would push, leg by leg, into push_comparisons -- counts agreeing while the legs disagree is the failure this catches" },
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

  # TWO TRIGGERS, AND THE SECOND ONE IS THE LESSON FROM 2026-09-15.
  #
  # At-logon alone is not supervision. `algo - agent daemon` was killed that
  # day by a Ctrl-C (exit 0xC000013A), burned its three restarts, and then sat
  # dead for ELEVEN DAYS because the only thing that would start it again was
  # signing in -- and the box had not been signed out. Every check passed the
  # whole time; the daemon simply was not there.
  #
  # So a keepalive repetition fires every 15 minutes forever. With
  # MultipleInstances = IgnoreNew, starting an already-running task is a no-op,
  # which makes this cheap to run constantly and correct to run blindly: the
  # scheduler does not need to know whether the process is alive.
  #
  # The heartbeat in run/agent_daemon.py and check_missing_jobs in
  # run/watchdog.py are the other two layers -- this one restarts it, those two
  # notice if the restart is not working.
  $atLogon = New-ScheduledTaskTrigger -AtLogOn -User $User
  $keepAlive = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(1) `
      -RepetitionInterval (New-TimeSpan -Minutes 15)
  $trigger = @($atLogon, $keepAlive)

  # RestartCount/Interval is the supervision WITHIN a start: the agent daemon
  # replaces itself with execv after patching its own code, and a patch bad
  # enough to fail at import would otherwise leave it dead until someone
  # noticed. The keepalive above is what covers running out of restarts.
  $settings = New-ScheduledTaskSettingsSet `
      -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
      -MultipleInstances IgnoreNew `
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
  if ($j.EveryMinutes) {
    $trigger = New-ScheduledTaskTrigger -Once -At $j.At `
        -RepetitionInterval (New-TimeSpan -Minutes $j.EveryMinutes)
  } elseif ($j.EveryHours) {
    $trigger = New-ScheduledTaskTrigger -Once -At $j.At `
        -RepetitionInterval (New-TimeSpan -Hours $j.EveryHours)
  } elseif ($j.Weekly) {
    # Weekly exists for the writer: a repo-wide documentation pass costs the
    # same whether or not anything changed since yesterday, and drift accrues
    # over weeks. Without this branch a `Weekly` key would fall through to the
    # daily default and be SILENTLY IGNORED -- the job would run, seven times
    # more often than intended, and nothing would say so.
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $j.Weekly -At $j.At
  } else {
    $trigger = New-ScheduledTaskTrigger -Daily -At $j.At
  }
  $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

  try {
    Register-ScheduledTask -TaskName $j.Name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description $j.Desc `
        -Force -ErrorAction Stop | Out-Null
    $cadence = if ($j.EveryMinutes) { "every $($j.EveryMinutes)min from $($j.At)" }
               elseif ($j.EveryHours) { "every $($j.EveryHours)h from $($j.At)" }
               elseif ($j.Weekly) { "weekly $($j.Weekly) $($j.At)" }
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
