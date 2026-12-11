"""Notice when the pipeline has gone quiet, and offer a one-tap fix.

    python -m run.watchdog              # check, alert if anything is wrong
    python -m run.watchdog --dry-run    # print findings, send nothing
    python -m run.watchdog --force      # alert even when everything is fine

Run it from Task Scheduler an hour or so after the daily batch, and again in
the morning. Each finding becomes an ntfy notification carrying a signed
button; tapping it publishes a command that run.agent_daemon acts on.

WHY A SEPARATE PROCESS FROM daily.py
------------------------------------
The most valuable check is "the batch did not run at all", and a check living
inside the batch cannot make it. daily.py exiting 0 today while settlement had
not run for four days is the same blind spot in miniature: a process reports on
what it did, never on what nobody did.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from shared import alertstate, notify

# Shared with run.doctor, which reads the same `Last Result` field.
from run import taskcodes

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
# `LOGS = DATA / "logs"` lived here and was read by nothing. It is a leftover
# from when checks watched files: check_settlement's docstring records that
# watching data/settled_legs.jsonl reported "Settlement 4.2 days stale" every
# run while settlement was 7.8 hours old, because the SQLite migration had
# superseded the file. Every check now asks the database. A path constant
# pointing at the old world is an invitation to write that check again.
TASK_NAME = "PrizePicks Daily 5PM CT"

# Settlement grades yesterday's board, so a day plus a margin is normal and two
# days is not. 36h catches a miss without paging on a late run.
SETTLE_MAX_H = 36.0
# The board is rewritten by the 5PM batch. Past this it has missed a run.
BOARD_MAX_H = 26.0
# Below this many ParlayAPI credits a full run cannot be completed.
#
# This is NOT a budget guard. The plan carries 1,000,000 credits a month
# against ~24 per run, so exhausting it through normal use is not a thing that
# happens. It stays because "can the NEXT run finish" is a different question
# from "is there budget left": a key that has been revoked, downgraded or
# rate-limited reports a near-zero balance, and this is the check that notices
# before a run produces a partial board and exits 0.
CREDITS_FLOOR = 60
# The account batch runs daily; 30h allows a late run without paging.
ACCOUNT_MAX_H = 30.0


def _age_h(p: Path) -> float | None:
    if not p.exists():
        return None
    return (time.time() - p.stat().st_mtime) / 3600.0


def check_settlement() -> dict | None:
    """Ask the ARCHIVE when it last graded, not a file's mtime.

    This watched data/settled_legs.jsonl, which the SQLite migration
    superseded and nothing writes any more. So it reported "Settlement 4.2 days
    stale" every run while settlement was in fact 7.8 hours old -- a permanent
    false alarm in the layer whose whole job is to be believed. The same
    mistake check_outcomes was already fixed for, left behind in its sibling.

    graded_ts, not outcomes.ingest_ts: an outcome arriving is not the same as a
    leg being graded against it, and the second is what makes a hit rate.
    """
    from shared import db, outcomestore  # noqa: F401 -- registers graded_legs

    row = db.connect().execute(
        "SELECT MAX(graded_ts) AS ts, COUNT(*) AS n FROM graded_legs"
    ).fetchone()
    if not row or not row["n"] or row["ts"] is None:
        return {"issue": "settlement_missing", "action": "settle",
                "title": "Settlement has never run",
                "body": "graded_legs is empty. Nothing is measuring whether "
                        "the picks land."}
    age = (time.time() - row["ts"]) / 3600.0
    if age > SETTLE_MAX_H:
        return {"issue": "settlement_stale", "action": "settle",
                "title": f"Settlement {age/24:.1f} days stale",
                "body": (f"graded_legs last grew {age:.0f}h ago "
                         f"(limit {SETTLE_MAX_H:.0f}h). Without it there is no "
                         f"measured hit rate, so every EV number is unchecked.")}
    return None


def check_board() -> dict | None:
    """Is the board current, from EITHER the scrape or the live bridge.

    board_latest.jsonl is written once a day; the live bridge (the browser
    extension riding a real PrizePicks tab) writes the `board` DB table
    continuously, for whatever the user happens to be browsing, for free.
    Trusting only the file pages you at 10:30AM for a board the bridge has
    genuinely been keeping fresh all morning -- checked live, not assumed:
    measured 2026-09-10, file 4.1h stale while the bridge had written 30
    seconds earlier.
    """
    file_age = _age_h(DATA / "board_latest.jsonl")
    try:
        from shared import boardstore
        live_age = boardstore.live_age_h()
    except Exception:  # noqa: BLE001 -- the file reading must still stand alone
        live_age = None

    candidates = [a for a in (file_age, live_age) if a is not None]
    if not candidates:
        return {"issue": "board_missing", "action": "scan",
                "title": "No board on disk",
                "body": "data/board_latest.jsonl is missing and the live "
                        "bridge has never written a row."}
    age = min(candidates)
    if age > BOARD_MAX_H:
        return {"issue": "board_stale", "action": "scan",
                "title": f"Board {age:.0f}h stale",
                "body": (f"board_latest.jsonl is "
                         f"{'missing' if file_age is None else f'{file_age:.0f}h old'}; "
                         f"the live bridge last wrote "
                         f"{'never' if live_age is None else f'{live_age:.0f}h ago'} "
                         f"(limit {BOARD_MAX_H:.0f}h either way), so the batch "
                         f"has missed at least one run and nobody has had a "
                         f"PrizePicks tab open either.")}
    return None


def check_task_ran() -> dict | None:
    """Did the scheduled task actually fire, and did it succeed?

    The failure nothing else can see: a sleeping machine, a disabled task or a
    reboot leaves no log to be stale-checked, because no process ran to write
    one.
    """
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' "
             f"-ErrorAction Stop | Get-ScheduledTaskInfo; "
             f"@{{last=$t.LastRunTime.ToString('o'); "
             f"result=$t.LastTaskResult}} | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=60)
        info = json.loads(out.stdout.strip())
    except Exception as e:  # noqa: BLE001
        return {"issue": "task_unknown", "action": "none",
                "title": "Cannot read the scheduled task",
                "body": f"{type(e).__name__}: {str(e)[:120]}"}

    last = datetime.datetime.fromisoformat(info["last"])
    if last.tzinfo is not None:
        last = last.astimezone().replace(tzinfo=None)
    age_h = (datetime.datetime.now() - last).total_seconds() / 3600.0
    if age_h > BOARD_MAX_H:
        return {"issue": "task_not_run", "action": "scan",
                "title": f"Batch has not run in {age_h:.0f}h",
                "body": (f"'{TASK_NAME}' last ran {last:%Y-%m-%d %H:%M}. The "
                         f"machine may have been asleep or the task disabled.")}
    rc = info.get("result")
    # "Anything non-zero is a failure" was wrong in the opposite direction to
    # the doctor's old bug: LastTaskResult reports 267009 for a task that is
    # running RIGHT NOW, so a watchdog invoked on demand -- the agent daemon's
    # Re-run button -- while the batch was mid-run fired a high-priority push
    # about a job that was perfectly healthy. Both readers now share taskcodes.
    if rc is not None and rc not in taskcodes.OK:
        killed = rc == taskcodes.TERMINATED
        return {"issue": "task_failed", "action": "scan",
                "title": ("Batch killed mid-run" if killed
                          else f"Batch exited {rc}"),
                "body": (f"'{TASK_NAME}' ran {last:%Y-%m-%d %H:%M} and was "
                         f"{taskcodes.describe(rc)}." if killed else
                         f"'{TASK_NAME}' ran {last:%Y-%m-%d %H:%M} and failed "
                         f"with code {rc}.")}
    return None


def check_credits() -> dict | None:
    """ParlayAPI quota, so a run does not silently produce nothing."""
    try:
        from shared.feeds.parlayapi import ParlayClient
        c = ParlayClient()
        left = getattr(c, "quota_remaining", None)
        if callable(left):
            left = left()
    except Exception as e:  # noqa: BLE001
        return {"issue": "credits_unknown", "action": "none",
                "title": "Cannot read the ParlayAPI quota",
                "body": f"{type(e).__name__}: {str(e)[:120]}"}
    if left is None:
        return None                      # nothing reported; not a finding
    if left < CREDITS_FLOOR:
        return {"issue": "credits_low", "action": "none",
                "title": f"ParlayAPI credits low: {left}",
                "body": (f"{left} credits left, below the {CREDITS_FLOOR} a "
                         f"full run needs. A run will refuse or produce a "
                         f"partial board.")}
    return None


def check_account() -> dict | None:
    """Has the account batch run, and is the entry history still growing?

    Separate from the board checks because it fails differently: the scrape
    dies loudly on DataDome, while this one dies silently when the persistent
    Chrome profile's session expires -- the poll just starts returning 401 and
    nothing writes. Without a check, the first symptom is a Performance page
    that quietly stops moving.
    """
    from shared import accountstore

    try:
        st = accountstore.stats()
    except Exception as e:  # noqa: BLE001
        return {"issue": "account_store_error", "action": "none",
                "title": "Cannot read the account store",
                "body": f"{type(e).__name__}: {str(e)[:120]}"}

    age = st.get("snapshot_age_s")
    if age is None:
        return {"issue": "account_never_polled", "action": "account",
                "title": "The account has never been polled",
                "body": "No balance snapshot exists. Run `pp_account --login` "
                        "once, then the daily job."}

    # THE LEDGER, NOT THE SNAPSHOT.
    #
    # This checked snapshot age alone and reported green for two days while
    # entries and transactions were frozen. Balance snapshots are also written
    # by the LIVE BRIDGE, which needs no signed-in session -- so they stayed
    # fresh while the daily batch exited 2 every morning with NOT SIGNED IN.
    #
    # Entries and transactions come only from that batch. They are the signal
    # that the profile still has a session; the snapshot is not.
    e_age = st.get("entries_age_s")
    if e_age is None:
        return {"issue": "account_no_entries", "action": "account",
                "title": "No entry history",
                "body": "Balances are being captured but no entries exist. "
                        "Run `python -m prediction.pp_account --login` once."}
    if e_age > ACCOUNT_MAX_H * 3600:
        # SAY WHAT THE BATCH ACTUALLY DIED OF, not the cause this branch was
        # written for. On 2026-10-16 it read "Balances are fresh (94h) ... is
        # failing with NOT SIGNED IN. Fix: --login" while both 10-13 failures
        # were a DataDome block on the network -- and the --login it prescribed
        # opens PrizePicks again, which extends that block (docs/USER_GUIDE.md).
        from shared import runlog
        last = next((r for r in runlog.recent(limit=20, job="account_batch")
                     if r.get("status") != runlog.RUNNING), {})
        err = last.get("error") or ""
        if last.get("status") == runlog.FAILED and "SIGNED IN" not in err:
            why = (f"The daily batch's last run failed with: {err[:160]}. "
                   f"Not a sign-in problem, so --login is not the fix")
        else:
            why = ("The daily batch needs a SIGNED-IN Chrome profile and is "
                   "failing with NOT SIGNED IN. Fix: "
                   "python -m prediction.pp_account --login")
        bal = (f"Balances are fresh ({age/3600:.0f}h) because the live "
               f"bridge writes those, but the" if age <= ACCOUNT_MAX_H * 3600
               else f"Balances are stale too ({age/3600:.0f}h), and the")
        return {"issue": "account_ledger_stale", "action": "account",
                "title": f"Entry history {e_age/86400:.1f} days stale",
                "body": (f"{bal} entry ledger is {e_age/3600:.0f}h old (limit "
                         f"{ACCOUNT_MAX_H:.0f}h). {why}.")}
    if age > ACCOUNT_MAX_H * 3600:
        return {"issue": "account_stale", "action": "account",
                "title": f"Account not polled in {age/3600:.0f}h",
                "body": (f"Last balance snapshot {age/3600:.0f}h ago (limit "
                         f"{ACCOUNT_MAX_H:.0f}h). Usually the Chrome profile's "
                         f"PrizePicks session has expired -- the poll returns "
                         f"401 and writes nothing.")}
    return None


# The graded archive is the only thing measuring whether any of this works, and
# it is fed by two jobs that nothing else would notice the absence of. A day
# plus margin is normal (settlement grades yesterday); past this a slate has
# been missed, and a missed slate cannot be recovered from a live feed -- only
# from box scores, which is precisely what stopped running.
OUTCOMES_MAX_H = 36.0


def check_outcomes() -> dict | None:
    """Has anything been graded lately?

    Deliberately asks the DATABASE rather than a file's mtime: settle_outcomes
    is idempotent, so it can run daily, touch nothing, and still leave a fresh
    mtime behind. The question is whether new VALUES arrived.
    """
    from shared import outcomestore

    s = outcomestore.stats()
    if not s["outcomes"]:
        return {"issue": "outcomes_missing", "action": "none",
                "title": "No outcomes recorded",
                "body": "The outcomes table is empty, so nothing is measuring "
                        "whether the board's lines land. Run: "
                        "python -m run.backfill"}
    from shared import db

    row = db.connect().execute(
        "SELECT MAX(ingest_ts) FROM outcomes").fetchone()
    age = (time.time() - (row[0] or 0)) / 3600.0
    if age > OUTCOMES_MAX_H:
        return {"issue": "outcomes_stale", "action": "none",
                "title": f"Outcomes {age/24:.1f} days stale",
                "body": (f"Last graded value {age:.0f}h ago (limit "
                         f"{OUTCOMES_MAX_H:.0f}h). Slates missed here cannot be "
                         f"recovered later from a live feed. Run: "
                         f"python -m run.sync_games && "
                         f"python -m run.settle_outcomes --days 3")}
    return None


def check_identity_conflicts() -> dict | None:
    """Names the resolver refused to place rather than guess.

    Each one is a board row that will never be graded. Not urgent -- nothing is
    wrong, only missing -- so this reports rather than alarms.
    """
    from shared import identity

    # COUNTED FROM THE PRUNED LIST, not identity.stats(), which reads the raw
    # table: stats() ran before conflicts() pruned, so the headline said "2"
    # while the body listed one, and the one it dropped was the one that had
    # been fixed.
    rows = identity.conflicts()
    n = len(rows)
    if not n:
        return None

    # WITH THE SOURCE KEY. Both outstanding conflicts on 2026-09-08 rendered as
    # "Tigers (CFB)" -- the same nine characters twice -- because CFB has three
    # teams called Tigers and the thing that tells them apart is the source's
    # own key. `mizz` is Missouri and `mem` is Memphis, and neither appears in
    # the candidate list the resolver offered.
    who = ", ".join(f"{r['name']} [{r['source_key']}] ({r['league']})"
                    for r in rows[:3])
    # split_player is for a PLAYER. A team conflict is resolved by teaching the
    # crosswalk the abbreviation, which any source carrying both name and abbr
    # does on its next scrape -- suggesting the wrong function sends you to
    # pick among candidates that, for these two, were all wrong.
    kinds = {r["kind"] for r in rows}
    # Teams-only names no player tool at all: the AUB/LSU "Tigers" test never
    # reached this branch until 2026-10-15, because the two used to weld into
    # one team and raise no conflict, so the mixed wording passed unread.
    if kinds == {"player"}:
        how = "Resolve with identity.split_player"
    elif kinds == {"team"}:
        how = ("A team resolves itself once any source supplies its "
               "abbreviation")
    else:
        how = ("A team resolves itself once any source supplies its "
               "abbreviation; a player needs identity.split_player")
    return {"issue": "identity_conflicts", "action": "none",
            "title": f"{n} unresolved identit{'y' if n == 1 else 'ies'}",
            "body": (f"Ambiguous without guessing: {who}. Those rows are "
                     f"never graded. {how}, or ignore -- nothing is wrong, "
                     f"only missing.")}


# Closing lines are collected once a day and CANNOT be recovered later: the
# book consensus for a game that has started is gone, and matched_latest.jsonl
# is overwritten by the next run. Every missed day is a permanent hole in the
# only dataset that can answer whether the books are calibrated.
CLOSING_LINES_MAX_H = 30.0


def check_closing_lines() -> dict | None:
    """Is the book consensus still being retained?

    The failure this exists for is silent and total: linestore REFUSES a quote
    taken after first pitch, so a snapshot job that drifts past the games
    stores nothing at all while exiting 0 every night. Nothing else in the
    system would notice, and the loss is unrecoverable.

    THERE ARE TWO WAYS TO COLLECT NOTHING and this check cannot tell them
    apart, so the body names both. The second one is the 17:00 scan failing to
    refresh matched_latest.jsonl, leaving the on-time 17:10 run to re-read the
    previous day's slate -- what happened on 2026-10-02, when this check was
    the only thing that noticed, 38 hours late. run/snapshot_lines.py now
    records that case as a failed run, so `v_job_health` answers which of the
    two it was.
    """
    from shared import db, linestore

    s = linestore.stats()
    if not s["lines"]:
        return {"issue": "closing_lines_missing", "action": "none",
                "title": "No closing lines retained",
                "body": "closing_lines is empty, so the book consensus is "
                        "still being overwritten daily. Run, BEFORE first "
                        "pitch: python -m run.snapshot_lines"}
    row = db.connect().execute(
        "SELECT MAX(observed_ts) FROM closing_lines").fetchone()
    age = (time.time() - (row[0] or 0)) / 3600.0
    if age > CLOSING_LINES_MAX_H:
        return {"issue": "closing_lines_stale", "action": "none",
                "title": f"Closing lines {age/24:.1f} days stale",
                "body": (f"Last retained {age:.0f}h ago (limit "
                         f"{CLOSING_LINES_MAX_H:.0f}h). A missed day cannot be "
                         f"recovered -- the pre-game consensus is gone once the "
                         f"game starts and matched_latest.jsonl is overwritten. "
                         f"Check the 17:10 'algo - snapshot lines' task runs "
                         f"BEFORE the games -- AND that the 17:00 scan "
                         f"refreshed matched_latest.jsonl at all, which is the "
                         f"other way this goes to zero: "
                         f"python -m run.query --example failures")}
    return None


# Everything check_live_feeds/0 can raise. Declared once because run.pulse must
# know exactly which findings it is entitled to CLEAR: a fast job that resolves
# an issue it never looked at is how two jobs end up flapping one alert between
# them.
#
# `board_stale` is deliberately NOT here even though /api/health now reports
# board age. That issue belongs to check_board, which judges it from
# board_latest.jsonl on a daily cadence; this path reads board.db through the
# app. Two owners for one condition, on two cadences, from two sources, is a
# flap waiting to happen -- the fast job raising what the slow job clears.
FEED_ISSUES = {"live_feed_stalled", "poller_stale", "watchdog_missed",
               "parlayapi_down"}

# AN OUTAGE AT ParlayAPI IS ONE FINDING, NOT FOUR. 2026-10-18 10:54-20:14 the
# feed returned no PrizePicks rows and the live app's sockets went silent on
# 6/6 sports; on 10-19 it timed out or answered 502/503 on 16 polls. Every
# check that reads that feed fired on its own: live_feed_stalled every 30
# minutes, poller_stale, and job_failing ("poll_board failed 72x") -- which
# dispatched the SRE agent three nights running for something no code change
# here can reach. These are the run-log errors that mean "upstream said no".
UPSTREAM_ERROR_RE = re.compile(
    r"ParlayAPI .*(timed out|-> HTTP 5\d\d)"
    r"|poll returned no rows",
)
# Consecutive upstream poll failures before it is called an outage: three
# 10-minute polls, so one blip does not page and a real outage pages inside
# half an hour -- before poller_stale's 45 minutes would have.
UPSTREAM_STREAK = 3


def is_upstream_error(error: str | None) -> bool:
    return bool(error and UPSTREAM_ERROR_RE.search(error))


def check_parlayapi_down(now: float | None = None) -> dict | None:
    """The newest poll_board runs all failed on ParlayAPI's side."""
    import time as _time
    try:
        from shared import db as _db
        rows = _db.connect().execute(
            "SELECT status, error, started_ts FROM runs WHERE job = 'poll_board' "
            "AND status != 'running' ORDER BY started_ts DESC LIMIT 200").fetchall()
    except Exception:  # noqa: BLE001 -- an unreadable run log is not a finding
        return None
    streak = []
    for status, error, ts in rows:
        if status == "failed" and is_upstream_error(error):
            streak.append((error, ts))
        else:
            break
    if len(streak) < UPSTREAM_STREAK:
        return None
    now = now if now is not None else _time.time()
    mins = (now - float(streak[-1][1])) / 60
    latest = (streak[0][0] or "").splitlines()[0][:160]
    return {"issue": "parlayapi_down", "action": "none",
            "title": f"ParlayAPI failing for {mins:.0f} min ({len(streak)} polls)",
            "body": (f"The last {len(streak)} board polls failed on ParlayAPI's "
                     f"side -- latest: {latest}. Nothing here to fix: the live "
                     f"feed and board poller alerts are folded into this one "
                     f"while it lasts, and the SRE agent is not sent. Clears on "
                     f"the next good poll.")}


# What an upstream outage explains, so it is not alerted on separately.
FOLDED_BY_OUTAGE = {"live_feed_stalled", "poller_stale"}


def fold_outage(findings: list[dict],
                outage: dict | None = None) -> list[dict]:
    """Drop what a parlayapi_down finding (in `findings`, or passed as
    `outage`) already explains.

    run.pulse owns parlayapi_down, like every FEED_ISSUES finding; the daily
    watchdog passes check_parlayapi_down() as `outage` only to fold with it,
    so the 18:30 run cannot dispatch the SRE agent on live_feed_stalled
    mid-outage, as it would have on 2026-10-18.

    Callers keep the folded issues in their `present` set, so an alert already
    open is neither re-sent nor announced "Resolved" while the outage lasts.
    Folds only when the POLLER is failing upstream too: the live app's sockets
    going quiet while the REST feed answers is a local fault and must still
    page (and dispatch) on its own.
    """
    if not outage and not any(f["issue"] == "parlayapi_down" for f in findings):
        return findings
    return [f for f in findings if f["issue"] not in FOLDED_BY_OUTAGE]

# THE POLLER IS THE BOARD NOW, and the board check above cannot see it stop.
# run.poll_board refreshes board.db every 10 minutes (DataDome blocked the
# scrape on 2026-10-13), but check_board's limit is BOARD_MAX_H = 26h -- sized
# for a once-a-day scrape -- so a stalled poller would read as healthy for a
# full day while the live app and its shortlist aged. Its own issue, owned by
# run.pulse alone, from its own source (the run log), so it cannot flap
# against board_stale.
POLLER_MAX_S = 45 * 60      # four missed 10-minute polls plus a slow one


def check_poller(now: float | None = None) -> dict | None:
    """Has run.poll_board stopped finishing? None if it has never run."""
    import time as _time
    try:
        from shared import db as _db
        row = _db.connect().execute(
            "SELECT MAX(ended_ts) FROM runs WHERE job = 'poll_board' "
            "AND status = 'ok'").fetchone()
    except Exception:  # noqa: BLE001 -- an unreadable run log is not a finding
        return None
    last = row[0] if row else None
    if last is None:
        return None
    age = (now if now is not None else _time.time()) - float(last)
    if age <= POLLER_MAX_S:
        return None
    return {"issue": "poller_stale", "action": "none",
            "title": f"Board poller silent {age / 60:.0f} min",
            "body": (f"run.poll_board last finished OK {age / 60:.0f} minutes "
                     f"ago (expected every 10). It is the board's only source "
                     f"while DataDome blocks the scrape, so the live app and "
                     f"the 17:00 report are aging. Check Task Scheduler "
                     f"'algo - poll board' and the runs table for its error; "
                     f"it only runs while this user is logged in.")}

# WHO WATCHES THE WATCHDOG. It runs once a day at 18:30, so it cannot notice
# its own missing run -- and on 2026-10-14 it did miss, with every other daily
# task: the box rebooted at 02:34, the tasks only run while this user is logged
# in, and Task Scheduler did not catch them up at logon (NumberOfMissedRuns 1
# on 16 tasks). Nothing alerted; settlement, sync and the watchdog itself all
# skipped a day silently. check_missing_jobs would have caught the rest, but
# only from inside the run that did not happen. pulse runs every five minutes,
# so it checks the one daily job whose absence nothing else can see.
WATCHDOG_MAX_H = 30.0       # daily at 18:30; a day and a quarter of slack


def check_watchdog_ran(now: float | None = None) -> dict | None:
    """Has the daily watchdog started in the last 30 hours? None if never."""
    import time as _time
    try:
        from shared import db as _db
        row = _db.connect().execute(
            "SELECT MAX(started_ts) FROM runs WHERE job = 'watchdog'").fetchone()
    except Exception:  # noqa: BLE001 -- an unreadable run log is not a finding
        return None
    last = row[0] if row else None
    if last is None:
        return None
    age_h = ((now if now is not None else _time.time()) - float(last)) / 3600.0
    if age_h <= WATCHDOG_MAX_H:
        return None
    return {"issue": "watchdog_missed", "action": "none",
            "title": f"Daily watchdog has not run in {age_h:.0f}h",
            "body": (f"run.watchdog last started {age_h:.0f} hours ago "
                     f"(daily at 18:30), so nothing has checked settlement, "
                     f"sync or the other daily jobs since. The usual cause is "
                     f"a reboot: these tasks run only while this user is "
                     f"logged in, and missed runs are not caught up at logon. "
                     f"Run `python -m run.watchdog`, then Start-ScheduledTask "
                     f"any daily task whose LastRunTime is a day old.")}

# board_live's own health endpoint. Loopback, because that is where it binds.
HEALTH_URL = "http://127.0.0.1:4000/api/health"
HEALTH_TIMEOUT_S = 5.0


def _board_live_health() -> dict | None:
    """What board_live says about its own sockets, or None if it has no news.

    THE ABSENCE OF A REPLY IS ALSO AN ANSWER, and it is the important one: a
    process cannot report that it is not running. An unreachable endpoint means
    the app is down, which is the failure that cost ten hours on 2026-09-15 and
    which no amount of self-reporting inside that app could ever have raised.

    Returns None when everything is fine AND when the reading is inconclusive,
    so the archive-mtime check below still gets its say. This is a fast, sharp
    signal layered over a slow, certain one -- not a replacement for it.
    """
    import json as _json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=HEALTH_TIMEOUT_S) as r:
            body = _json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 503 ONLY. That is this endpoint deliberately saying "reachable, and
        # every socket is silent". Any other status means something else is
        # answering -- most likely an older build with no /api/health at all,
        # which 404s. Treating a 404 as a dead feed would fire a high-priority
        # alert every time a release lagged the checker by one deploy, which is
        # a false alarm manufactured by the monitoring itself. Inconclusive
        # falls through to the archive-mtime check, which needs no cooperation
        # from the app.
        if e.code != 503:
            return None
        try:
            body = _json.loads(e.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {"issue": "live_feed_stalled", "action": "board_live",
                    "title": "Live feed reported unhealthy",
                    "body": "board_live returned 503 from its health endpoint "
                            "but the response body could not be read."}
    except Exception:  # noqa: BLE001 -- connection refused, timeout, DNS, all the same
        # NOT a finding on its own. The service restarts on failure and a
        # reading taken mid-restart would page about a system that is already
        # fixing itself. Falling through to the archive check means a genuine
        # outage is still caught, just by the slower path -- and check_services
        # in run.doctor probes the port for the same reason.
        return None

    status = body.get("status")
    if status == "ok":
        return None

    silent = [s["sport"] for s in body.get("sports", []) if not s.get("streaming?")]
    total = body.get("sports_total") or len(silent)
    return {"issue": "live_feed_stalled", "action": "board_live",
            "title": f"Live feed silent on {len(silent)}/{total} sports",
            "body": (f"board_live reports no recent frames for: "
                     f"{', '.join(silent)}. The upstream heartbeats every 30s, "
                     f"so silence here is a dead link rather than a thin slate. "
                     f"Ticks not captured cannot be backfilled.")}


def check_live_feeds() -> dict | None:
    """Has a supervised event-log venue gone quiet?

    THE GAP NOTHING WATCHED. On 2026-09-15 the box rebooted at 09:31 and
    board_live -- the live book feed and the only thing writing the durable
    archive -- stayed dead until 19:33, because it was started by hand and no
    human was there to retype `mix phx.server`. Ten hours, unrecoverable (a
    tick not captured is gone), and EVERY check here passed throughout: the
    board file was yesterday's and fresh enough, the tasks that did run exited
    0, and no job failed because no job ran. The 18:30 watchdog said one thing
    that night, about unresolved identities.

    run.doctor has judged venue freshness for a while, but the doctor only
    speaks when asked. This is the same reading on the schedule that pushes.

    Cadence and the late/supervised distinction both come from
    shared.eventlog.VENUE_CADENCE, so an UNSUPERVISED venue -- one nothing is
    configured to drive -- can never raise this. Silence there is a
    configuration gap, not a fault, and paging about it every evening is how a
    check teaches you to swipe it away.
    """
    from shared import eventlog

    # ASK THE APP FIRST. It knows something the filesystem cannot: how long
    # since a FRAME arrived. The upstream heartbeats every 30s, so frames come
    # whether or not a single game is on the board -- which makes their absence
    # unambiguous, where an absence of matched rows is just a thin slate.
    #
    # That is the difference between finding out in ~2 minutes and finding out
    # in 2 hours, and the archive mtime below is why it used to be 2 hours.
    verdict = _board_live_health()
    if verdict:
        return verdict

    late = [v for v in eventlog.venue_freshness() if v["late"]]
    if not late:
        return None

    # A venue whose partitions hold nothing readable is infinitely old, and
    # "silent infh" is not a reading anyone can act on -- the same wording
    # guard run.doctor's check_streams already carries.
    def age(v) -> str:
        return "unreadable" if not v.get("readable", True) else f"{v['age_h']:.1f}h"

    worst = max(late, key=lambda v: v.get("age_h") or 0.0)
    who = ", ".join(f"{v['venue']} {age(v)}" for v in late)
    # board_live is the one with a restart button, because it is the one that
    # is a long-running process rather than a scheduled pass.
    action = "board_live" if any(v["venue"] == "board_live" for v in late) else "none"
    return {"issue": "live_feed_stalled", "action": action,
            "title": f"{worst['venue']} feed silent {age(worst)}",
            "body": (f"Supervised venue(s) past twice their interval: {who}. "
                     f"Ticks not captured cannot be backfilled -- the book "
                     f"quotes for a game that has started are gone. Usually "
                     f"the process died with the machine and nothing brought "
                     f"it back: check `Get-Service board_live_board_live`.")}


def check_orphan_runs() -> dict | None:
    """Jobs that started and never reported an end.

    Each is a process killed mid-flight -- a reboot, a closed lid, an OOM.
    Nothing else in the system sees them: the job never got far enough to
    fail, so no error was logged and no output was produced to be missing.
    The orphan row is the only trace.
    """
    from shared import runlog

    # Threshold from runlog.ORPHAN_MIN_AGE_S (still three hours), so this
    # check, the digest, v_job_health and Grafana cannot drift apart on what
    # counts as an orphan.
    stuck = runlog.orphans()
    if not stuck:
        return None
    jobs = ", ".join(sorted({r["job"] for r in stuck}))
    return {"issue": "orphan_runs", "action": "none",
            "title": f"{len(stuck)} job run(s) never finished",
            "body": (f"Started and never reported an end: {jobs}. Usually the "
                     f"machine slept or rebooted mid-run. Check the box stays "
                     f"awake (Settings > Power > sleep: Never).")}


# Jobs that must have reported in recently, and how long is too long. An
# ABSENT job is invisible to every other check here: check_orphan_runs needs a
# run that started, check_job_failures needs a run that failed, and a job that
# simply never fires does neither. That gap is not hypothetical -- `agent
# daemon` was killed on 2026-09-15 and its at-logon trigger never re-fired, so
# it was dead for eleven days while every check on this page passed.
#
# Only jobs with a known cadence belong here, because the alert is "this should
# have happened and did not" and a job with no schedule cannot be late. The
# windows are deliberately loose: roughly one and a half missed runs, so a
# single slow night is not an alert and two in a row is.
EXPECTED_JOBS = {
    "coverage_audit": 36.0,   # daily, 8:00 CT
    "analyst": 36.0,          # daily, 10:00 CT
    "agent_daemon": 2.0,      # heartbeats every 10 min while listening
    "sync_games": 36.0,       # daily, 10:00
    "settle_outcomes": 36.0,  # daily, 10:20
    "backfill": 36.0,         # daily, 10:50
    # settle_espn grades NFL/CFB/NBA/WNBA/NHL and was in no check until it
    # skipped 2026-10-14 with everything else (see check_watchdog_ran).
    "settle_espn": 36.0,      # daily, 10:35
}


# WHICH FINDINGS THE SRE AGENT IS DISPATCHED FOR.
#
# An allowlist, because the default for "let an agent rewrite main unattended"
# should be no. A finding qualifies only if CODE IS A PLAUSIBLE CAUSE, which is
# a different question from whether the finding matters:
#
#   job_failing       a job exits non-zero repeatedly -- the canonical case
#   orphan_runs       started and never finished: a crash, a leak, a deadlock
#   metrics_flatlined every job green and a number stopped moving, which is
#                     almost always a silent logic fault
#   identity_conflicts two records claiming one player; the resolver's problem
#
# `job_missing` WAS IN THIS LIST AND IS NOT ANY MORE, on the SRE agent's own
# argument during its first live run, which is better than the reasoning that
# put it there. A job that is absent because no scheduled task exists can never
# be fixed by a code change, so the finding never clears -- and a finding that
# never clears, in a set that dispatches on every cooldown lapse, is a run every
# seven days forever to be told the same thing. The cost of listing a job in
# EXPECTED_JOBS would have been a permanent unattended loop. Absent jobs still
# alert; they just do not summon an agent that cannot help.
#
# STILL ABSENT, and each for a reason rather than an oversight:
#
#   board_stale, board_missing   the scrape needs a headed Chrome for DataDome.
#                                No code change makes a browser appear, and a
#                                scrape broken by code surfaces as job_failing
#                                anyway, which IS dispatched.
#   credits_low, credits_unknown a quota. Patching around it is the exact
#                                failure the brief calls out, and it clears on a
#                                billing cycle rather than on anything the agent
#                                could do.
#   job_missing, task_not_run    Task Scheduler. Cannot clear without a human
#                                registering a task, so dispatching means a run
#                                every cooldown lapse forever. This is the rule
#                                the rest of the list is filtered by.
#   jobs_declined                a job ran and REFUSED, because a precondition
#                                it does not own was unmet -- the coverage
#                                audit on somebody's uncommitted working tree.
#                                No code change clears that, and the only code
#                                change available is removing the guard, which
#                                is the one thing an unattended agent must
#                                never be pointed at. Same rule as job_missing.
#   account_ledger_stale,        polling freshness against an upstream. The
#   account_stale,               phone `rerun` button fixes these in seconds and
#   account_never_polled,        the daily job already retries; account_store_
#   account_no_entries           error IS dispatched, because it names a fault.
# TWO CONDITIONS, BOTH REQUIRED. Code must be a plausible cause, AND the
# finding must be able to clear -- the second is the SRE agent's own rule,
# earned when it pointed out that `job_missing` can never clear without a human
# and would therefore dispatch a run every cooldown lapse forever.
SRE_DISPATCH_ISSUES = frozenset({
    # Code is the likeliest cause and the finding clears when it is fixed.
    "job_failing",
    "orphan_runs",
    "metrics_flatlined",
    "identity_conflicts",
    "account_store_error",     # names an exception outright
    # Freshness of something this repo produces. Usually a late upstream, which
    # the brief requires the agent to report rather than patch -- but a capture
    # path that has genuinely broken looks identical from here, and only reading
    # the code tells them apart. All clear on the next successful run.
    "settlement_missing", "settlement_stale",
    "outcomes_missing", "outcomes_stale",
    "closing_lines_missing", "closing_lines_stale",
    # A socket that stops and does not come back. The pulse task and a service
    # restart handle the transient case; a reconnect path that cannot recover
    # is this repo's bug, and run/watchdog.py cannot tell which from outside.
    "live_feed_stalled",
    # The check itself could not read Task Scheduler. That is as likely to be
    # this module's PowerShell parsing as it is the scheduler.
    "task_unknown",
    # Commits to phx/board_live waiting past DEPLOY_GRACE_H although run.pulse
    # auto-deploys after 30 quiet minutes: run.deploy refused (a failing mix
    # test, a prod compile error) or the deploy failed. Clears on the next
    # good deploy, which the SRE can run itself (`python -m run.deploy`). The
    # one cause it cannot clear -- the elevated task never registered -- is a
    # separate issue, deploy_unregistered, and is not here.
    "deploy_stale",
})

# Where the watchdog leaves findings for the agent. A FILE rather than an
# argument so the handoff is inspectable after the fact -- "what was it told"
# is the first question about any unattended commit -- and so a crash between
# the two processes loses nothing.
SRE_INBOX = ROOT / "data" / "agents" / "sre_inbox.json"


def sre_autofix_enabled() -> bool:
    """Is the SRE agent allowed to act on findings by itself?

    ON by default, which is a deliberate posture and not an accident: the repo
    owner asked for an agent that fixes failures without being asked, and the
    rails that make that defensible already exist and are not in this file --
    agents/fence.py reverts anything outside the agent's scope, the full test
    suite must stay green, and the attempt is parked on a branch when either
    gate fails. NOT pricing: that boundary came off on 2026-09-29, and what
    guards those files now is agents/runner.py paging the operator after the
    commit lands, not a revert before it does.

    Set `sre_autofix: false` in config.local.json, or SRE_AUTOFIX=0, to stop it
    dispatching while leaving every alert and every other check untouched.
    """
    env = os.environ.get("SRE_AUTOFIX")
    if env is not None:
        return env.strip().lower() not in ("0", "false", "no", "off")
    try:
        from shared import config

        return bool(config._load_local().get("sre_autofix", True))
    except Exception:  # noqa: BLE001 -- a missing config must not disable it
        return True


def dispatch_sre(findings: list[dict], dry_run: bool = False) -> dict | None:
    """Hand the actionable findings to the SRE agent, once, in the background.

    ONE RUN FOR THE WHOLE BATCH, not one per finding. Three findings on one
    night are usually three symptoms of one cause, and an agent that sees all of
    them has a chance of noticing that; three agents each seeing one will write
    three unrelated patches and two of them will be wrong.

    DETACHED, because a privileged run can take twenty-five minutes and the
    watchdog is a one-shot job whose own runlog row should record the time it
    spent checking, not the time an agent spent thinking. The agent opens its
    own row under `sre`.

    Called only for findings whose alert actually SENT -- the caller passes the
    post-suppression list, so shared/alertstate.py's cooldown is also the
    agent's cooldown and a recurring finding does not trigger a run a night.
    """
    actionable = [f for f in findings if f["issue"] in SRE_DISPATCH_ISSUES]
    if not actionable:
        return None
    if not sre_autofix_enabled():
        print(f"  {len(actionable)} finding(s) the SRE could act on; autofix is "
              f"OFF (sre_autofix / SRE_AUTOFIX)")
        return None

    payload = {
        "written_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "source": "the watchdog",
        "host": socket.gethostname(),
        "findings": [{"issue": f["issue"], "title": f["title"],
                      "body": f.get("body", "")} for f in actionable],
    }
    if dry_run:
        print(f"  [dry] would dispatch the SRE agent for: "
              f"{', '.join(f['issue'] for f in actionable)}")
        return payload

    SRE_INBOX.parent.mkdir(parents=True, exist_ok=True)
    SRE_INBOX.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    exe = ROOT / ".venv" / "Scripts" / "python.exe"
    try:
        # DETACHED_PROCESS so the agent outlives this task. Without it Task
        # Scheduler reaps the child when the watchdog exits, and the run dies
        # partway through -- which with a patch half-applied is the worst
        # available outcome.
        creation = getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            [str(exe) if exe.exists() else sys.executable, "-m", "agents",
             "run", "sre"],
            cwd=str(ROOT), creationflags=creation,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001 -- never fail the watchdog over this
        print(f"  could not dispatch the SRE agent: {type(e).__name__}: {e}",
              file=sys.stderr)
        return None

    print(f"  dispatched the SRE agent for {len(actionable)} finding(s): "
          f"{', '.join(f['issue'] for f in actionable)}")
    return payload


def check_missing_jobs() -> dict | None:
    """A job that should have run and did not -- including never at all.

    The distinction from every other check here is that there is nothing to
    look at: no failure, no orphan row, no error in a log. The evidence is an
    absence, so it has to be checked for deliberately against a list of what is
    expected.
    """
    from shared import runlog

    now = time.time()
    late = []
    for job, max_h in sorted(EXPECTED_JOBS.items()):
        row = runlog.last(job)
        if row is None:
            late.append(f"{job} (never)")
            continue
        age_h = (now - (row.get("started_ts") or 0)) / 3600.0
        if age_h > max_h:
            late.append(f"{job} ({age_h:.0f}h ago, expected within {max_h:.0f}h)")
    if not late:
        return None
    return {"issue": "job_missing", "action": "none",
            "title": f"{len(late)} scheduled job(s) have not run",
            "body": ("Not a failure -- these did not run at all, which no "
                     "other check sees: " + "; ".join(late) + ". Check Task "
                     "Scheduler; an at-logon task does not re-fire after the "
                     "process is killed.")}


def check_job_failures() -> dict | None:
    """A job failing repeatedly, which a single-run check would miss.

    `failures` counts status='failed' only, so a job that DECLINED to act does
    not reach here -- see check_jobs_declined below, and runlog.Run.decline for
    why the two are different alarms. Both of this check's firings on 2026-10-02
    and 2026-10-04 were the coverage audit's dirty-tree guard refusing to commit
    over a human's uncommitted work, which is not a fault and is not fixable by
    the SRE agent this check dispatches.
    """
    bad = [s for s in _failure_counts(days=3.0)
           if s["runs"] >= 2 and s["local"] >= 2]
    if not bad:
        return None
    worst = max(bad, key=lambda s: s["local"])
    return {"issue": "job_failing", "action": "none",
            "title": f"{worst['job']} failed {worst['local']}x in 3 days",
            "body": (f"{len(bad)} job(s) failing repeatedly. See: "
                     f"python -m run.query --example failures")}


def _failure_counts(days: float) -> list[dict]:
    """Per job: runs, failures this repo owns (`local`), and upstream ones.

    UPSTREAM ERRORS (is_upstream_error) are counted apart because
    check_job_failures dispatches the SRE agent: 2026-10-18 to 10-20 it sent
    one three nights running for "poll_board failed 72x", every failure a
    ParlayAPI timeout, 5xx or empty poll. check_upstream_failing reports
    those instead, without a dispatch.
    """
    from shared import db as _db

    since = time.time() - days * 86400
    out: dict[str, dict] = {}
    for job, status, error in _db.connect().execute(
            "SELECT job, status, error FROM runs WHERE started_ts >= ? "
            "ORDER BY started_ts", (since,)):
        d = out.setdefault(job, {"job": job, "runs": 0, "local": 0,
                                 "upstream": 0, "last_upstream": None})
        d["runs"] += 1
        if status != "failed":
            continue
        if is_upstream_error(error):
            d["upstream"] += 1
            d["last_upstream"] = error
        else:
            d["local"] += 1
    return list(out.values())


def check_upstream_failing() -> dict | None:
    """The daily summary of what check_job_failures no longer counts.

    NOT in SRE_DISPATCH_ISSUES: an agent cannot fix ParlayAPI, and its brief
    already says to report an upstream fault rather than patch around it.
    Same 2-in-3-days threshold, so reclassifying cannot make anything quieter
    than it was; what changes is that it says "upstream" and sends nobody.
    """
    bad = [s for s in _failure_counts(days=3.0) if s["upstream"] >= 2]
    if not bad:
        return None
    worst = max(bad, key=lambda s: s["upstream"])
    latest = (worst["last_upstream"] or "").splitlines()[0][:160]
    return {"issue": "upstream_failing", "action": "none",
            "title": (f"ParlayAPI errors: {worst['job']} {worst['upstream']}x "
                      f"in 3 days"),
            "body": (f"Upstream, not this repo -- timeouts, 5xx or empty polls "
                     f"from ParlayAPI. Latest: {latest}. Nothing to fix here; "
                     f"if it persists, check ParlayAPI's status.")}


def check_jobs_declined() -> dict | None:
    """A job that keeps refusing to run, which no failure check sees any more.

    THE COST OF GIVING A DECLINE ITS OWN STATUS is that nothing counts it. One
    decline is a Tuesday -- somebody had uncommitted work when the 8AM audit
    fired. Two in three days is a precondition nobody has cleared, and the job
    has silently done nothing for days while v_job_health reported no failures
    and the last run as recent. That is the shape of every outage this repo has
    had to learn twice (see runlog.Run.decline), so the word is cheap only if
    the repetition is loud.

    SAME THRESHOLD AS check_job_failures -- 2 in 3 days -- deliberately, so the
    reclassification cannot make a recurring problem quieter than it was before
    it had a word. What changes is who is told: this is NOT in
    SRE_DISPATCH_ISSUES, because an unmet precondition the job does not own is
    not a code bug and an agent cannot clear it. It is the `job_missing` rule
    applied to a job that runs and refuses.
    """
    from shared import runlog

    stuck = [s for s in runlog.summary(days=3.0)
             if (s.get("declined") or 0) >= 2]
    if not stuck:
        return None
    worst = max(stuck, key=lambda s: s["declined"])
    # The most recent DECLINE, not the most recent run. runlog.last() returned
    # whichever row was newest, and on 2026-10-12 that was coverage_audit's ok
    # run after two declines -- so the push read "Most recent reason: ?" for
    # the one finding whose whole job is to say what to clear.
    last = next((r for r in runlog.recent(limit=50, job=worst["job"])
                 if r.get("status") == "declined"), {})
    return {"issue": "jobs_declined", "action": "none",
            "title": (f"{worst['job']} declined to run "
                      f"{worst['declined']}x in 3 days"),
            "body": ("Not a failure -- the job ran and refused, because "
                     "something it does not control was not ready. Nothing "
                     "else counts these. Most recent reason: "
                     f"{(last.get('error') or '?')[:200]}. See: python -m "
                     "run.query --example declined")}


# Counts that should only ever rise. A flat line means the pipeline stopped
# while every job kept exiting 0 -- which is exactly what happened when the
# graded archive silently went to zero for two days.
GROWTH_METRICS = ("graded_legs", "outcomes", "closing_lines")
FLATLINE_H = 48.0


def check_flatlined() -> dict | None:
    """Has anything stopped growing?

    The slow failure no other check sees. Every job runs, every job succeeds,
    and a number quietly stops moving. Staleness checks miss it because the
    files are being written; failure checks miss it because nothing failed.
    Only the shape over time shows it.
    """
    from shared import metrics

    stalled = [n for n in GROWTH_METRICS
               if metrics.flatlined(n, hours=FLATLINE_H)]
    if not stalled:
        return None
    return {"issue": "metrics_flatlined", "action": "none",
            "title": f"{', '.join(stalled)} has not moved in "
                     f"{FLATLINE_H/24:.0f} days",
            "body": (f"These only ever grow, so a flat line means the pipeline "
                     f"stopped while the jobs kept reporting ok. Check "
                     f"python -m run.query --example job_health, and the "
                     f"Archive growth panel in Grafana.")}


# THE LIVE APP RUNS A BUILD, NOT THE CODE. board_live is a release installed as
# a Windows service (deploy/board_live_service.ps1, elevated), so a commit to
# phx/board_live changes nothing live until someone redeploys. On 2026-10-15
# the service was still the 10-07 21:33 build, 12 lib/ commits behind:
# Underdog and Sleeper still priced as sportsbooks, the 10-11 market aliases
# missing, and that evening's goblin fix undeployed. The streaming agent had
# written exactly that at 06:30 -- into a report file no alert reads. Since
# the same evening run.pulse auto-deploys (run/deploy.py) after 30 quiet
# minutes, so this firing at 6 hours means auto-deploy is blocked or broken,
# and the SRE is dispatched for it (operator, 2026-10-15: "let agents deploy").
DEPLOY_GRACE_H = 6.0
BOARD_LIVE = ROOT / "phx" / "board_live"
RELEASE_STAMP = BOARD_LIVE / "_build" / "prod" / "rel" / "board_live" / \
    "releases" / "start_erl.data"
DEPLOY_PATHS = ("phx/board_live/lib", "phx/board_live/config",
                "phx/board_live/mix.exs", "phx/board_live/mix.lock")


def _git_commits_since(ts: float) -> list[tuple[float, str]]:
    """(commit time, subject) of commits after `ts` touching DEPLOY_PATHS."""
    out = subprocess.run(
        ["git", "log", f"--since=@{int(ts)}", "--format=%ct %s", "--",
         *DEPLOY_PATHS], cwd=str(ROOT), capture_output=True, text=True,
        timeout=30, check=True).stdout
    rows = []
    for line in out.splitlines():
        stamp, _, subject = line.partition(" ")
        if stamp.isdigit() and int(stamp) > ts:
            rows.append((float(stamp), subject))
    return rows


def check_deploy_stale(now: float | None = None,
                       stamp: Path | None = None) -> dict | None:
    """Is the running board_live build older than its committed code?

    None when there is no release to compare (never deployed) or git cannot
    be asked -- an unanswerable question is not a finding."""
    stamp = stamp or RELEASE_STAMP
    if not stamp.exists():
        return None
    built = stamp.stat().st_mtime
    try:
        pending = _git_commits_since(built)
    except Exception:  # noqa: BLE001 -- no git, no finding
        return None
    if not pending:
        return None
    now = now if now is not None else time.time()
    oldest = min(t for t, _ in pending)
    waited_h = (now - oldest) / 3600
    if waited_h < DEPLOY_GRACE_H:
        return None
    built_at = datetime.datetime.fromtimestamp(built).strftime("%m-%d %H:%M")
    from run import deploy
    if not deploy.task_registered():
        return {"issue": "deploy_unregistered", "action": "none",
                "title": f"Live app is {len(pending)} commit(s) behind; "
                         f"auto-deploy is not set up",
                "body": (f"board_live is still the {built_at} build. Agents "
                         f"and the pulse deploy through the elevated task "
                         f"'{deploy.TASK_NAME}', which is not registered. "
                         f"Once, from an ELEVATED PowerShell: "
                         f".\\deploy\\register_deploy_task.ps1")}
    return {"issue": "deploy_stale", "action": "none",
            "title": f"Live app is {len(pending)} commit(s) behind its code",
            "body": (f"board_live is still the {built_at} build; "
                     f"{len(pending)} commit(s) to phx/board_live since, the "
                     f"oldest {waited_h / 24:.1f} days ago (latest: "
                     f"{max(pending)[1][:90]}). run.pulse auto-deploys after "
                     f"30 quiet minutes, so this means it could not: see "
                     f"data/deploy_blocked.json and data/logs/deploy_*.log, "
                     f"or register the task once, ELEVATED: "
                     f".\\deploy\\register_deploy_task.ps1. Deploy now with: "
                     f"python -m run.deploy")}


CHECKS = (check_task_ran, check_board, check_settlement, check_credits,
          check_account, check_outcomes, check_identity_conflicts,
          check_closing_lines, check_live_feeds, check_orphan_runs,
          check_job_failures, check_upstream_failing, check_jobs_declined,
          check_missing_jobs, check_flatlined, check_deploy_stale)


def run_checks() -> list[dict]:
    found = []
    for fn in CHECKS:
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001 -- one bad check must not hide the rest
            r = {"issue": f"{fn.__name__}_error", "action": "none",
                 "title": f"{fn.__name__} raised",
                 "body": f"{type(e).__name__}: {str(e)[:140]}"}
        if r:
            found.append(r)
    return found


def alert(f: dict, dry: bool = False) -> bool:
    actions = []
    if f["action"] != "none":
        # Two buttons: fix it, or fix it and let the agent patch code if the
        # plain re-run fails again. Both are signed, single-use and expire.
        #
        # An unconfigured secret costs the BUTTONS, never the ALERT. Losing the
        # notification because the convenience half is unset would turn a setup
        # gap into exactly the silence this whole module exists to break.
        try:
            actions = [
                {"label": "Re-run",
                 "command": notify.make_command("rerun", f["issue"],
                                                target=f["action"])},
                {"label": "Auto-fix",
                 "command": notify.make_command("autofix", f["issue"],
                                                target=f["action"])},
            ]
        except RuntimeError as e:
            print(f"  (no action buttons: {e})")
            f = {**f, "body": f["body"] + "\n\n[no fix button: "
                                          "run `python -m run.watchdog --setup`]"}
    if dry:
        print(f"  [dry] {f['title']}")
        print(f"        {f['body']}")
        print(f"        buttons: {[a['label'] for a in actions] or 'none'}")
        return True
    return notify.push(f["title"], f["body"], actions=actions,
                       priority="high", tags="rotating_light")


def setup() -> None:
    """Generate the command topic and signing secret into config.local.json.

    Both are random. The topic is unguessable because ntfy.sh has no access
    control and a memorable name would be a public inbox for the daemon; the
    secret is what actually authorises a command, and never leaves this file.
    """
    import secrets as _s

    from shared.config import _load_local
    cfg_path = ROOT / "config.local.json"
    cfg = _load_local()
    made = []
    if not cfg.get("ntfy_command_topic"):
        cfg["ntfy_command_topic"] = "algo-cmd-" + _s.token_urlsafe(18)
        made.append("ntfy_command_topic")
    if not cfg.get("ntfy_command_secret"):
        cfg["ntfy_command_secret"] = _s.token_urlsafe(32)
        made.append("ntfy_command_secret")
    if not made:
        print("already configured; delete the keys to regenerate")
        return
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"wrote {', '.join(made)} to config.local.json (gitignored)")
    print()
    print("Do NOT subscribe your phone to the command topic -- it is the "
          "daemon's inbox, not a feed.")
    print("Alerts keep arriving on the existing ntfy_topic as before.")


def main() -> None:
    ap = argparse.ArgumentParser(description="watch the batch pipeline")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--setup", action="store_true",
                    help="generate the command topic and signing secret")
    ap.add_argument("--force", action="store_true",
                    help="send an all-clear even when nothing is wrong")
    args = ap.parse_args()

    if args.setup:
        return setup()

    # A dry run is somebody at a keyboard; recording it would make the run log
    # claim the watchdog fired nightly when it was only ever previewed.
    if args.dry_run:
        return _main(args)

    from shared import runlog

    with runlog.track("watchdog") as rec:
        findings = _main(args, rec)

    # OUTSIDE the `with`, deliberately. Exit 1 means FOUND SOMETHING -- it is a
    # report, not a crash (see _NONZERO_IS_A_REPORT in run/doctor.py and the
    # comment in run_watchdog.cmd). Raised inside the context manager it would
    # be recorded as a failed run, so the one job whose purpose is noticing
    # breakage would look permanently broken itself, and check_job_failures
    # would then alert on the watchdog every night for doing its job.
    if findings:
        raise SystemExit(1)


def _main(args, rec=None):
    found = run_checks()
    if rec:
        rec.update(findings=len(found),
                   issues=",".join(sorted(f["issue"] for f in found)) or None)

    # WHAT STOPPED BEING WRONG, said once. Computed before anything else is
    # pushed so a run that both fixes one thing and finds another reports both,
    # and so a --dry-run cannot silently consume the resolution.
    present = {f["issue"] for f in found}
    if not args.dry_run:
        for r in alertstate.take_resolved(present):
            if not r["announce"]:
                continue
            notify.push(
                f"Resolved: {r['issue']}",
                f"Clear after {r['lasted_s'] / 3600:.1f}h "
                f"({r['sent_count']} alert(s)). Nothing to do.",
                priority="low", tags="white_check_mark")
            print(f"  resolved: {r['issue']}")

    if not found:
        print("all checks pass")
        if args.force:
            alert({"issue": "ok", "action": "none", "title": "All clear",
                   "body": "board fresh, settlement current, batch ran, "
                           "credits fine."}, args.dry_run)
        return []

    print(f"{len(found)} finding(s):")
    sent: list[dict] = []
    # During a ParlayAPI outage the live-feed finding is a symptom; folding it
    # here as well as in run.pulse keeps it from dispatching the SRE agent.
    for f in fold_outage(found, check_parlayapi_down()):
        # SUPPRESSION IS THE POINT, not a nicety. Without it this pushes every
        # finding at high priority on every run, which at one run a day already
        # produced eleven consecutive nights of identical identity_conflicts
        # pushes -- and is the only reason the feed check cannot simply be run
        # every few minutes.
        send, why = alertstate.should_send(f["issue"])
        print(f"  {f['issue']}: {f['title']}  [{why}]")
        if send:
            if alertstate.is_escalated(f["issue"]):
                f = {**f, "title": "STILL BROKEN: " + f["title"]}
            alert(f, args.dry_run)
        if not args.dry_run:
            alertstate.record_seen(f["issue"], send)
        if send:
            sent.append(f)

    # THE SRE AGENT ACTS ON WHAT WAS WORTH TELLING A HUMAN ABOUT, and on nothing
    # else. Passing `sent` rather than `found` means shared/alertstate.py's
    # cooldown is also the agent's: a finding that has been suppressed for the
    # next six days does not buy six unattended code changes. It also means the
    # agent never runs for something quiet enough not to page anyone.
    dispatch_sre(sent, dry_run=args.dry_run)
    return found


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
