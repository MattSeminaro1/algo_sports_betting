"""The checks that exist to catch everything else, and were not catching.

Three defects, all the same shape: a check that reports on a proxy rather than
on the thing.

  - check_scheduled_tasks compared task NAMES and never read Last Result, so
    "15/15 registered" was reported while tasks sat on non-zero results.
  - check_raw_snapshots globbed `.json`, missing every `.json.gz`, and counted
    7 of 58 -- the same glob bug that made run.backfill replay a fraction of
    the history.
  - watchdog.check_settlement watched data/settled_legs.jsonl, which the SQLite
    migration superseded, so it reported "4.2 days stale" permanently while
    settlement was 7.8 hours old.

A false alarm and a false reassurance are the same bug wearing different signs.
"""

import csv
import io
import json
import time

import pytest

from run import doctor, watchdog
from shared import db, outcomestore  # noqa: F401


def fake_schtasks(rows):
    """A `schtasks /query /fo csv /v` document with the columns we read."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["TaskName", "Last Result", "Status"])
    w.writeheader()
    for name, rc in rows:
        w.writerow({"TaskName": "\\" + name, "Last Result": str(rc),
                    "Status": "Ready"})
    return buf.getvalue()


class _Done:
    def __init__(self, stdout):
        self.stdout = stdout


@pytest.fixture()
def schtasks(monkeypatch):
    def install(rows):
        monkeypatch.setattr(
            doctor.subprocess, "run",
            lambda *a, **k: _Done(fake_schtasks(rows)))
    return install


# ------------------------------------------------------- scheduled tasks

def test_a_registered_task_that_failed_is_not_healthy(schtasks):
    """The defect. Every task present, one failing every run, reported ok."""
    rows = [(t, 0) for t in doctor.EXPECTED_TASKS]
    rows[0] = (doctor.EXPECTED_TASKS[0], 1)
    schtasks(rows)

    c = doctor.check_scheduled_tasks()
    assert c.status != doctor.OK
    assert "FAILED" in c.detail
    assert doctor.EXPECTED_TASKS[0] in c.detail


def test_all_green_is_reported_green(schtasks):
    schtasks([(t, 0) for t in doctor.EXPECTED_TASKS])
    assert doctor.check_scheduled_tasks().status == doctor.OK


def test_running_and_not_yet_run_are_not_failures(schtasks):
    """267009 is 'currently running'; 267011 is 'has not run yet'."""
    rows = [(t, 0) for t in doctor.EXPECTED_TASKS]
    rows[0] = (doctor.EXPECTED_TASKS[0], 267009)
    rows[1] = (doctor.EXPECTED_TASKS[1], 267011)
    schtasks(rows)
    assert doctor.check_scheduled_tasks().status == doctor.OK


def test_a_task_killed_at_its_time_limit_is_a_failure(schtasks):
    """267014 sat on the OK list under Microsoft's label for it, "terminated by
    the user". Unattended, the thing that terminates a task is its PT2H
    ExecutionTimeLimit. On 2026-09-07 six jobs hung from ~03:39 and were killed
    two hours after each start, none wrote a log line, and this check reported
    10/10 registered with only the backup failure named.
    """
    rows = [(t, 0) for t in doctor.EXPECTED_TASKS]
    rows[0] = (doctor.EXPECTED_TASKS[0], 267014)
    schtasks(rows)

    c = doctor.check_scheduled_tasks()
    assert c.status != doctor.OK
    assert doctor.EXPECTED_TASKS[0] in c.detail
    # Named, not numbered -- "rc=267014" reads as a code the job returned.
    assert "267014" not in c.detail
    assert "killed mid-run" in c.detail


def test_the_watchdog_exiting_nonzero_is_a_report_not_a_crash(schtasks):
    """It returns 1 when it FINDS something. Flagging that would cry wolf
    every time the watchdog did its job."""
    rows = [(t, 0) for t in doctor.EXPECTED_TASKS]
    rows[doctor.EXPECTED_TASKS.index("algo - watchdog")] = ("algo - watchdog", 1)
    schtasks(rows)
    assert doctor.check_scheduled_tasks().status == doctor.OK


@pytest.mark.parametrize("rc", [267014, -1073741510, 2])
def test_the_reporting_job_is_excused_its_one_code_and_not_every_code(
        schtasks, rc):
    """The hole this check exists to close, reopened one job over.

    `algo - watchdog` was skipped by NAME before its result was read, so the
    skip covered a kill and a crash as well as the by-design rc=1. It carries
    the same PT2H limit as every other batch job: hang it on a socket or the
    SQLite lock, the scheduler kills it at 2h, and the one process whose job is
    to notice silence goes silent while the doctor reports 10/10.
    """
    rows = [(t, 0) for t in doctor.EXPECTED_TASKS]
    rows[doctor.EXPECTED_TASKS.index("algo - watchdog")] = ("algo - watchdog", rc)
    schtasks(rows)

    c = doctor.check_scheduled_tasks()
    assert c.status != doctor.OK
    assert "algo - watchdog" in c.detail


def test_a_missing_task_is_still_caught(schtasks):
    schtasks([(t, 0) for t in doctor.EXPECTED_TASKS[1:]])
    c = doctor.check_scheduled_tasks()
    assert c.status != doctor.OK and "missing" in c.detail


def test_unparseable_output_does_not_hide_a_missing_task(monkeypatch):
    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **k: _Done("not,a,valid\ncsv document"))
    c = doctor.check_scheduled_tasks()
    assert "missing" in c.detail


# ------------------------------------------------------------- collector

class TestTheCollectorIsJudgedPerSocket:
    """check_streams asks whether the VENUE wrote recently, and all 34
    subscriptions share the venue "parlayapi" -- so one busy sport masks every
    silent one. Measured 2026-09-07: 16 of 24 sockets producing while cs2 and
    nba alone kept the venue's age at seconds."""

    def _window(self, total, stalled, age_s=60.0):
        from shared import db, metrics
        db.connect()
        ts = time.time() - age_s
        metrics.record("stream_sports", float(total), ts=ts)
        metrics.record("stream_stalled_sports", float(stalled), ts=ts)

    def test_all_carrying_is_ok(self):
        self._window(34, 0)
        assert doctor.check_collector().status == doctor.OK

    def test_a_few_quiet_sockets_are_not_a_fault(self):
        """Sports go out of season and slates end; that is not a failure."""
        self._window(34, 4)
        assert doctor.check_collector().status == doctor.OK

    def test_most_of_the_feed_dark_is_reported(self):
        self._window(34, 30)
        c = doctor.check_collector()
        assert c.status != doctor.OK and "4/34" in c.detail

    def test_a_stale_window_says_the_collector_stopped_reporting(self):
        """The window roller is a task inside the collector. If it stops, the
        numbers freeze at their last good value -- which is exactly how a dead
        feed looked healthy before any of this existed."""
        self._window(34, 0, age_s=7200.0)
        c = doctor.check_collector()
        assert c.status != doctor.OK and "STALE" in c.detail


# ------------------------------------------------- watchdog: the same field

@pytest.fixture()
def task_info(monkeypatch):
    """`Get-ScheduledTaskInfo | ConvertTo-Json`, as check_task_ran reads it."""
    def install(rc, ago_h=1.0):
        import datetime as _dt
        last = _dt.datetime.now() - _dt.timedelta(hours=ago_h)
        payload = json.dumps({"last": last.isoformat(), "result": rc})
        monkeypatch.setattr(watchdog.subprocess, "run",
                            lambda *a, **k: _Done(payload))
    return install


def test_a_running_batch_is_not_a_failed_batch(task_info):
    """The doctor's bug in the opposite direction.

    LastTaskResult reports 267009 for a task that is up RIGHT NOW -- every live
    service task sits on it. `not in (0, None)` made that a high-priority ntfy
    push with Re-run buttons, for a job doing exactly what it should. Reachable
    on demand via the agent daemon's Re-run button while the batch is mid-run.
    """
    task_info(watchdog.taskcodes.RUNNING)
    assert watchdog.check_task_ran() is None


def test_a_killed_batch_is_not_described_as_an_exit_code(task_info):
    task_info(watchdog.taskcodes.TERMINATED)
    f = watchdog.check_task_ran()
    assert f is not None and f["issue"] == "task_failed"
    assert set(f) == {"issue", "action", "title", "body"}
    # It did not "exit" anything, and it did not do nothing either -- settle
    # outcomes persists each game as it goes, so a 2h kill leaves partial work.
    assert "exited" not in f["title"]
    assert "did not finish" in f["body"] and "did nothing" not in f["body"]


def test_a_genuinely_failing_batch_still_reports_its_code(task_info):
    task_info(7)
    f = watchdog.check_task_ran()
    assert f is not None and "7" in f["title"] and "code 7" in f["body"]


# --------------------------------------------------------- raw snapshots

def test_compressed_snapshots_are_counted(tmp_path, monkeypatch):
    """The glob said 7 of 58 because it asked for `.json`."""
    raw = tmp_path / "data" / "raw"
    raw.mkdir(parents=True)
    (raw / "pp_board_20260901_120000.json").write_text("{}")
    for i in range(4):
        (raw / f"pp_board_2026090{i + 2}_120000.json.gz").write_bytes(b"\x1f\x8b")
    monkeypatch.setattr(doctor, "ROOT", tmp_path)

    c = doctor.check_raw_snapshots()
    assert "5 board payloads" in c.detail
    assert "4 compressed" in c.detail


def test_no_snapshots_at_all_is_flagged(tmp_path, monkeypatch):
    (tmp_path / "data" / "raw").mkdir(parents=True)
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    assert doctor.check_raw_snapshots().status != doctor.OK


# ------------------------------------------------------------- settlement

def graded(ts, pid="p1"):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, line, value,
                 over_hit, is_push, board_seen_ts, graded_ts)
               VALUES(?,'g','pl','hits',0.5,1.0,1,0,0,?)""", (pid, ts))
        db.connect().commit()


def test_settlement_freshness_comes_from_the_archive(monkeypatch):
    """Not from a legacy file's mtime. That file stopped being written when
    the archive moved to SQLite, so the check alarmed forever."""
    import time
    graded(time.time())
    assert watchdog.check_settlement() is None


def test_a_genuinely_stale_archive_is_reported():
    import time
    graded(time.time() - (watchdog.SETTLE_MAX_H + 10) * 3600)
    r = watchdog.check_settlement()
    assert r and r["issue"] == "settlement_stale"


def test_an_empty_archive_says_never_run():
    r = watchdog.check_settlement()
    assert r and r["issue"] == "settlement_missing"


def test_the_legacy_file_no_longer_influences_the_verdict(tmp_path,
                                                          monkeypatch):
    """A fresh archive plus an ancient settled_legs.jsonl must read healthy."""
    import time
    monkeypatch.setattr(watchdog, "DATA", tmp_path)
    stale = tmp_path / "settled_legs.jsonl"
    stale.write_text("{}")
    import os
    old = time.time() - 30 * 86400
    os.utime(stale, (old, old))

    graded(time.time())
    assert watchdog.check_settlement() is None
