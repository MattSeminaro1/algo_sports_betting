"""The run log: one row per job execution.

Two properties carry the whole design and each has a test that would fail
loudly if someone "simplified" it:

  the start row is written IMMEDIATELY, so a job killed by a reboot leaves an
  orphan that is itself the signal -- writing one row at the end would record
  nothing at all for exactly the failures worth knowing about;

  a failure here NEVER breaks the job being measured, because observability
  that can take down its subject has added a failure mode to buy a metric.
"""

import json
import time

import pytest

from prediction import pickem_ui as ui
from shared import db, runlog


class TestTrack:
    def test_a_successful_run_is_recorded(self):
        with runlog.track("demo") as run:
            run.metric("rows", 42)
        r = runlog.last("demo")
        assert r["status"] == runlog.OK
        assert json.loads(r["metrics"])["rows"] == 42
        assert r["duration_s"] >= 0

    def test_metrics_can_be_set_in_bulk(self):
        with runlog.track("demo") as run:
            run.update(a=1, b="two")
        assert json.loads(runlog.last("demo")["metrics"]) == {"a": 1, "b": "two"}

    def test_a_failure_is_recorded_with_the_headline(self):
        with pytest.raises(ValueError):
            with runlog.track("demo"):
                raise ValueError("board was stale")
        r = runlog.last("demo")
        assert r["status"] == runlog.FAILED
        assert "ValueError" in r["error"] and "board was stale" in r["error"]

    def test_the_exception_is_re_raised(self):
        """Swallowing it would make the run log a place errors go to hide,
        which is the opposite of the point."""
        with pytest.raises(RuntimeError):
            with runlog.track("demo"):
                raise RuntimeError("boom")

    def test_a_giant_error_is_truncated(self):
        with pytest.raises(ValueError):
            with runlog.track("demo"):
                raise ValueError("x" * 5000)
        assert len(runlog.last("demo")["error"]) <= runlog.MAX_ERROR_CHARS

    def test_the_host_is_recorded(self):
        """The pipeline is moving machines and both may run for a while."""
        with runlog.track("demo"):
            pass
        assert runlog.last("demo")["host"]


class TestOrphans:
    def test_the_start_row_exists_before_the_job_finishes(self):
        """The property orphan detection depends on."""
        with runlog.track("demo"):
            mid = runlog.last("demo")
            assert mid is not None
            assert mid["status"] == runlog.RUNNING
            assert mid["ended_ts"] is None

    def test_a_killed_run_stays_running(self):
        """Simulates a reboot: __exit__ never runs, so the row is never
        completed. Nothing else in the system sees this -- the job never got
        far enough to fail, so no error was logged and no output is missing."""
        r = runlog.Run("demo")
        r._begin()                      # deliberately no _finish
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE runs SET started_ts=? WHERE run_id=?",
                        (time.time() - 7200, r.run_id))
            con.commit()
        stuck = runlog.orphans(min_age_s=3600)
        assert [s["run_id"] for s in stuck] == [r.run_id]

    def test_a_recent_start_is_not_an_orphan(self):
        """A job running right now is not a failure."""
        r = runlog.Run("demo")
        r._begin()
        assert runlog.orphans(min_age_s=3600) == []

    def test_a_finished_run_is_never_an_orphan(self):
        with runlog.track("demo"):
            pass
        assert runlog.orphans(min_age_s=0) == []


class TestNeverBreaksTheJob:
    def test_a_write_failure_does_not_raise(self, monkeypatch):
        """A locked database or a full disk degrades this to silence. It does
        not take down the scrape."""
        def _boom():
            raise RuntimeError("database is locked")

        monkeypatch.setattr(db, "connect", _boom)
        with runlog.track("demo") as run:
            run.metric("x", 1)          # must not raise
        # and the job's own exception still propagates
        with pytest.raises(ValueError):
            with runlog.track("demo"):
                raise ValueError("the real error")

    def test_the_job_result_is_unaffected(self, monkeypatch):
        monkeypatch.setattr(db, "connect",
                            lambda: (_ for _ in ()).throw(RuntimeError("x")))
        got = None
        with runlog.track("demo"):
            got = "work happened"
        assert got == "work happened"


class TestSummary:
    def _runs(self, job, oks, fails):
        for _ in range(oks):
            with runlog.track(job):
                pass
        for _ in range(fails):
            with pytest.raises(ValueError):
                with runlog.track(job):
                    raise ValueError("nope")

    def test_it_counts_runs_and_failures(self):
        self._runs("demo", 3, 2)
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        assert s["runs"] == 5 and s["failures"] == 2

    def test_it_reports_a_median_not_only_a_mean(self):
        """Job durations are long-tailed: one retrying scrape drags an average
        somewhere no individual run has ever been."""
        self._runs("demo", 3, 0)
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        assert s["p50_s"] is not None and s["max_s"] is not None

    def test_old_runs_fall_outside_the_window(self):
        with runlog.track("demo"):
            pass
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE runs SET started_ts=?", (time.time() - 40*86400,))
            con.commit()
        assert [x for x in runlog.summary(days=14) if x["job"] == "demo"] == []

    def test_prune_drops_only_old_rows(self):
        with runlog.track("keep"):
            pass
        old = runlog.Run("drop")
        old._begin()
        old._finish(runlog.OK, None)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE runs SET started_ts=? WHERE job='drop'",
                        (time.time() - 400*86400,))
            con.commit()
        assert runlog.prune(keep_days=180) == 1
        assert runlog.last("keep") and runlog.last("drop") is None


class TestHealthEndpoint:
    def test_it_answers_running_working_growing(self):
        with runlog.track("demo") as run:
            run.metric("rows", 1)
        ui._health_cache = (None, 0.0)
        h = ui._health()
        assert h["jobs"] and h["data"] and h["freshness"]
        assert h["data"]["db_mb"] is not None

    def test_a_failing_job_surfaces_with_its_error(self):
        with pytest.raises(ValueError):
            with runlog.track("demo"):
                raise ValueError("scrape 403")
        ui._health_cache = (None, 0.0)
        h = ui._health()
        job = next(j for j in h["jobs"] if j["job"] == "demo")
        assert job["last_status"] == "failed"
        assert "403" in job["last_error"]
        assert any("403" in (f["error"] or "") for f in h["failures"])

    def test_it_is_cached_so_a_polling_page_is_cheap(self):
        ui._health_cache = (None, 0.0)
        first = ui._health()
        second = ui._health()
        assert first is second

    def test_it_reports_board_staleness(self):
        ui._health_cache = (None, 0.0)
        f = ui._health()["freshness"]
        assert "board_fresh" in f and isinstance(f["board_fresh"], bool)
