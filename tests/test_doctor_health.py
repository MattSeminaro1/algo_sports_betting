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


def test_a_missing_task_is_still_caught(schtasks):
    schtasks([(t, 0) for t in doctor.EXPECTED_TASKS[1:]])
    c = doctor.check_scheduled_tasks()
    assert c.status != doctor.OK and "missing" in c.detail


def test_unparseable_output_does_not_hide_a_missing_task(monkeypatch):
    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **k: _Done("not,a,valid\ncsv document"))
    c = doctor.check_scheduled_tasks()
    assert "missing" in c.detail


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
