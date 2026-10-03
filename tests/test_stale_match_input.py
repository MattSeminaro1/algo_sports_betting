"""The two silent-ok holes that cost the 2026-10-02 closing lines.

TIMELINE, from data/logs/daily_2026-10-02.log and the `runs` table:

    17:00:03  the daily scan starts
    17:05:46  it dies -- a socket read timeout escaping `except URLError`,
              fixed separately in ce3726d -- before writing
              data/matched_latest.jsonl. NO `runs` ROW EXISTS FOR IT: nothing
              in batch_pickem/ called runlog.track(), so the one job every
              other job depends on was the only one absent from v_job_health,
              and no failure could be counted against it.
    17:10:04  snapshot_lines runs ON TIME, reads the file left over from
              10-01, re-upserts the 1,422 rows it had already upserted the
              previous day (closing_lines 8,373 -> 8,373), and records
              {"slate": "2026-10-01", "frozen": 0} with status ok.
    17:20     push_compare records {"skipped": "no batch report"}, status ok.
    17:39:16  a human re-runs the scan; matched_latest.jsonl finally lands --
              carrying the 10-02 consensus that snapshot_lines had already
              declined to read half an hour earlier.
    18:30     the watchdog raises `task_failed`. 75 minutes, and from OUTSIDE:
              check_task_ran reads the scheduled task's EXIT CODE.
              check_job_failures -- the check actually built for "a job keeps
              failing" -- could not see it at all, because `daily` had no row.
    2026-10-03 07:13  the skipped slate surfaces, as `closing_lines_stale`.
              Not from the scheduled watchdog: closing lines were only ~25h
              stale at the 10-02 18:30 run, under the 30h limit, and the next
              scheduled run was 10-03 18:30. An SRE run reading the checks by
              hand is what found it.

`frozen` -- the metric docs/ANALYTICS.md named as the one that would show this
-- was 0, and correctly: yesterday's quotes genuinely were taken before
yesterday's first pitch. Nothing was declined. Nothing was collected either.
"""

import datetime
import json
import os
import time

import pytest

from shared import db, runlog


def _health(job):
    from shared import views  # noqa: F401 -- registers v_job_health

    return db.connect().execute(
        "SELECT runs, failures FROM v_job_health WHERE job=?", (job,)
    ).fetchone()


class TestTheDailyScanIsVisibleAtAll:
    """A job with no `runs` row cannot fail, however badly it fails."""

    def test_daily_has_a_job_kind(self):
        # Without this it falls through DEFAULT_KIND, which happens to be
        # "batch" and happens to be right -- but the Grafana pipeline panel
        # reads `WHERE kind = 'batch' AND age_h > 26` off the generated CASE,
        # so relying on the fallthrough means the classification is implicit
        # for the one job whose absence matters most.
        assert runlog.JOB_KIND["daily"] == "batch"

    def test_the_entry_point_opens_a_run_row(self, monkeypatch):
        from batch_pickem import daily

        monkeypatch.setattr(daily, "main", lambda rec=None: None)
        daily.cli()

        row = _health("daily")
        assert row is not None, (
            "the 17:00 scan must appear in v_job_health; it did not until "
            "2026-10-03 and that is why nothing alerted on 10-02")
        assert row["runs"] == 1 and row["failures"] == 0

    def test_a_crash_in_the_scan_is_recorded_as_a_failure(self, monkeypatch):
        """The 17:05:46 death, as it would be recorded now."""
        from batch_pickem import daily

        def _boom(rec=None):
            raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(daily, "main", _boom)
        with pytest.raises(TimeoutError):
            daily.cli()        # re-raised: `exit /b %RC%` still sees 1

        row = _health("daily")
        assert row["failures"] == 1
        err = db.connect().execute(
            "SELECT error FROM runs WHERE job='daily'").fetchone()["error"]
        assert "read operation timed out" in err

    def test_the_run_records_how_stale_the_match_file_is(self, monkeypatch,
                                                         tmp_path):
        """`matched_age_h` is the number that would have told the story.

        ~0 when the scan refreshed the file, ~24 when it did not -- and the
        second case is what snapshot_lines then reads ten minutes later.
        """
        from batch_pickem import daily

        f = tmp_path / "matched_latest.jsonl"
        f.write_text("{}\n", encoding="utf-8")
        day_old = time.time() - 24 * 3600
        os.utime(f, (day_old, day_old))
        monkeypatch.setattr(daily, "MATCHED", f)
        monkeypatch.setattr(daily, "main", lambda rec=None: None)

        daily.cli()

        m = json.loads(db.connect().execute(
            "SELECT metrics FROM runs WHERE job='daily'").fetchone()["metrics"])
        assert 23.5 < m["matched_age_h"] < 24.5

    def test_an_abandoned_match_is_recorded_but_not_called_a_failure(self):
        """An upstream 500 must not dispatch the SRE agent every night.

        ParlayAPI answered /sports/baseball_mlb/events with HTTP 500 at 18:30
        on 2026-10-02 and the whole match was abandoned; the run still exits 0
        and builds its report off the previous match file. That fact had no
        home anywhere before -- but recording it `failed` would feed
        run/watchdog.py's job_failing, which is in SRE_DISPATCH_ISSUES, so a
        bad evening upstream would summon an agent to fix something no code
        change can reach. It is a metric on an honestly-ok run instead.
        """
        with runlog.track("daily") as rec:
            rec.update(match_failed="ParlayAPI /events -> HTTP 500")

        row = _health("daily")
        assert row["failures"] == 0
        m = json.loads(db.connect().execute(
            "SELECT metrics FROM runs WHERE job='daily'").fetchone()["metrics"])
        assert "HTTP 500" in m["match_failed"]


class TestSnapshotLinesWillNotReportOkOverAStaleSlate:
    """The 17:10 run on 2026-10-02, and the three cases around it."""

    def _match_file(self, tmp_path, mtime_date):
        """A match file whose MTIME is the slate it describes.

        slate_date() reads the mtime rather than today's date, deliberately --
        see its docstring -- which is exactly why a day-old file resolves
        cleanly against a day-old slate and looks healthy.
        """
        f = tmp_path / "matched_latest.jsonl"
        f.write_text("", encoding="utf-8")   # no rows: the guard is about the
        ts = time.mktime(mtime_date.timetuple())  # INPUT, not the contents
        os.utime(f, (ts, ts))
        return f

    def _run(self, monkeypatch, tmp_path, mtime_date, **kw):
        from run import snapshot_lines

        f = self._match_file(tmp_path, mtime_date)
        monkeypatch.setattr(snapshot_lines, "MATCHED", f)
        snapshot_lines.run(verbose=False, **kw)
        return f

    def test_todays_file_is_an_ok_run(self, monkeypatch, tmp_path):
        self._run(monkeypatch, tmp_path, datetime.date.today())
        assert _health("snapshot_lines")["failures"] == 0

    def test_yesterdays_file_is_a_failed_run(self, monkeypatch, tmp_path):
        """The 10-02 row, which said ok."""
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        self._run(monkeypatch, tmp_path, yesterday)

        assert _health("snapshot_lines")["failures"] == 1, (
            "a scheduled run over a file from an earlier day collected no new "
            "closing lines and must not report success for that slate")
        err = db.connect().execute(
            "SELECT error FROM runs WHERE job='snapshot_lines'"
        ).fetchone()["error"]
        assert yesterday.isoformat() in err
        assert "did not refresh" in err

    def test_the_metrics_still_name_the_slate_it_actually_read(
            self, monkeypatch, tmp_path):
        """A failed run is not an empty one: the row still has to say WHICH
        slate, because that is what distinguishes this from running late."""
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        self._run(monkeypatch, tmp_path, yesterday)

        m = json.loads(db.connect().execute(
            "SELECT metrics FROM runs WHERE job='snapshot_lines'"
        ).fetchone()["metrics"])
        assert m["slate"] == yesterday.isoformat()

    def test_an_explicit_date_is_a_backfill_and_stays_ok(self, monkeypatch,
                                                         tmp_path):
        """--date over an old slate is the POINT of the flag.

        It is also how the 10-02 hole was recovered while
        matched_latest.jsonl was still on disk, so the guard must not block
        the repair it creates the need for.
        """
        old = datetime.date.today() - datetime.timedelta(days=5)
        self._run(monkeypatch, tmp_path, old, date=old.isoformat())
        assert _health("snapshot_lines")["failures"] == 0

    def test_an_explicit_file_is_a_backfill_and_stays_ok(self, monkeypatch,
                                                         tmp_path):
        from run import snapshot_lines

        old = datetime.date.today() - datetime.timedelta(days=5)
        f = self._match_file(tmp_path, old)
        snapshot_lines.run(path=f, verbose=False)
        assert _health("snapshot_lines")["failures"] == 0

    def test_frozen_being_zero_does_not_mean_the_run_was_useful(
            self, monkeypatch, tmp_path):
        """Why the existing metric could not have caught this.

        docs/ANALYTICS.md named `frozen` as the place a snapshot collecting
        nothing would show. `frozen` counts quotes declined for postdating
        first pitch; yesterday's quotes predate yesterday's games, so it reads
        0 for a stale input -- the same value a perfect run reports.
        """
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        self._run(monkeypatch, tmp_path, yesterday)

        m = json.loads(db.connect().execute(
            "SELECT metrics FROM runs WHERE job='snapshot_lines'"
        ).fetchone()["metrics"])
        assert m["frozen"] == 0
        assert _health("snapshot_lines")["failures"] == 1, (
            "frozen=0 and a failed run: the status is the only thing that "
            "distinguishes these two, which is the whole point of the guard")
