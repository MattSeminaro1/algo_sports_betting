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

    def test_a_job_that_returns_its_failure_is_recorded_failed(self):
        """Not every failure arrives as an exception. ask_privileged returns
        (False, why) on a timeout, a rate limit or a missing CLI, so without
        this the sre run that produced nothing on 2026-09-28 was recorded ok.
        """
        with runlog.track("demo") as run:
            run.fail("claude CLI not found. Install it, or put it on PATH.")
        r = runlog.last("demo")
        assert r["status"] == runlog.FAILED
        assert "claude CLI not found" in r["error"]

    def test_a_returned_failure_still_keeps_the_metrics(self):
        """The cost and the profile of a failed run are the interesting ones --
        a 25-minute timeout spent the quota and has nothing to show."""
        with runlog.track("demo") as run:
            run.update(profile="write", cost_usd=None)
            run.fail("claude timed out after 25 min")
        r = runlog.last("demo")
        assert r["status"] == runlog.FAILED
        assert json.loads(r["metrics"])["profile"] == "write"

    def test_a_blank_reason_is_still_a_failure(self):
        """A caller passing the CLI's empty stdout must not silently pass for
        success, which `error or None` would have done."""
        with runlog.track("demo") as run:
            run.fail("")
        assert runlog.last("demo")["status"] == runlog.FAILED


class TestDeclined:
    """The third outcome: the job ran and REFUSED, and that is not a fault.

    run/coverage_audit.py will not commit over a dirty working tree. It
    refused correctly on 2026-10-02 and again on 2026-10-04, both were
    recorded `failed`, and together they tripped the watchdog's
    "coverage_audit failed 2x in 3 days" and spent an unattended SRE run
    looking for a bug in a guard that was working. The other available word is
    worse: `ok` over a job that did nothing is how an outage hides for a week.
    """

    def test_a_decline_is_not_a_failure_and_not_a_success(self):
        with runlog.track("demo") as run:
            run.decline("working tree is dirty; refusing to patch over it")
        r = runlog.last("demo")
        assert r["status"] == runlog.DECLINED
        assert r["status"] not in (runlog.OK, runlog.FAILED)
        assert "working tree is dirty" in r["error"]

    def test_a_decline_that_exits_non_zero_is_still_a_decline(self):
        """THE SHAPE THE AUDIT ACTUALLY USES. It raises SystemExit after
        declining, so run_coverage_audit.cmd's `exit /b %RC%` keeps reporting
        non-zero to Task Scheduler. The exit code must not decide the status.
        """
        with pytest.raises(SystemExit):
            with runlog.track("demo") as run:
                run.decline("working tree is dirty")
                raise SystemExit("working tree is dirty")
        assert runlog.last("demo")["status"] == runlog.DECLINED

    def test_a_crash_after_a_decline_is_still_a_failure(self):
        """The branch above must not become a way to launder a real traceback
        into a status nothing alerts on. Only SystemExit means "declined and
        exited"; anything else means the job broke on its way out, and a crash
        beats a decline.
        """
        with pytest.raises(ValueError):
            with runlog.track("demo") as run:
                run.decline("working tree is dirty")
                raise ValueError("the db went away")
        r = runlog.last("demo")
        assert r["status"] == runlog.FAILED
        assert "ValueError" in r["error"]

    def test_fail_beats_decline(self):
        """A run that says it both declined and failed, failed."""
        with runlog.track("demo") as run:
            run.decline("precondition unmet")
            run.fail("and then the feed 500ed")
        r = runlog.last("demo")
        assert r["status"] == runlog.FAILED
        assert "500ed" in r["error"]

    def test_a_decline_keeps_the_metrics_it_gathered(self):
        """The audit gathers its evidence packet BEFORE the guard fires, so a
        declined run still measured the board. Losing that would make the
        coverage trend a function of who had uncommitted work."""
        with runlog.track("demo") as run:
            run.update(board_rows=46053, mapped_before=0.4281)
            run.decline("working tree is dirty")
        r = runlog.last("demo")
        assert r["status"] == runlog.DECLINED
        assert json.loads(r["metrics"])["board_rows"] == 46053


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


class TestEverySurfaceDrawsTheOrphanLineInTheSamePlace:
    """"A job running right now is not a failure" was pinned for orphans()
    and broken everywhere else.

    v_job_health counted SUM(status = 'running') with no grace at all, so it
    reported an orphan for as long as a job was WORKING. Measured: at
    2026-10-02 07:00:05 the health table read `sre runs=7 failures=0
    orphans=1`, three seconds into a run that went on to finish normally --
    beside a `failures` column people read to decide whether to investigate.
    runlog.summary(), which feeds run/digest.py's morning push, had the same
    query and the same hole.

    The threshold is now runlog.ORPHAN_MIN_AGE_S in both, and these assert
    both ENDS of it: a live run must not be counted, and a genuinely abandoned
    one must still be.
    """

    def _running_row(self, job, age_s):
        r = runlog.Run(job)
        r._begin()                      # deliberately no _finish
        if age_s:
            con = db.connect()
            with db.write_lock:
                con.execute("UPDATE runs SET started_ts=? WHERE run_id=?",
                            (time.time() - age_s, r.run_id))
                con.commit()
        return r

    def _health(self, job):
        from shared import views  # noqa: F401 -- registers v_job_health
        return db.connect().execute(
            "SELECT runs, failures, orphans FROM v_job_health WHERE job=?",
            (job,)).fetchone()

    def test_the_view_does_not_call_a_live_run_an_orphan(self):
        self._running_row("demo", 0)
        row = self._health("demo")
        assert row["runs"] == 1
        assert row["orphans"] == 0, (
            "a job that is running right now is not killed mid-flight")

    def test_the_view_still_sees_a_genuinely_abandoned_run(self):
        self._running_row("demo", runlog.ORPHAN_MIN_AGE_S + 60)
        assert self._health("demo")["orphans"] == 1

    def test_summary_does_not_call_a_live_run_an_orphan(self):
        self._running_row("demo", 0)
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        assert s["runs"] == 1 and s["orphans"] == 0

    def test_summary_still_sees_a_genuinely_abandoned_run(self):
        self._running_row("demo", runlog.ORPHAN_MIN_AGE_S + 60)
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        assert s["orphans"] == 1

    def test_the_view_and_the_python_agree_on_the_boundary(self):
        """The whole point of the constant: one number, four readers. A run
        just inside the window is live to BOTH; just outside, orphaned to
        both."""
        self._running_row("live", runlog.ORPHAN_MIN_AGE_S - 120)
        self._running_row("dead", runlog.ORPHAN_MIN_AGE_S + 120)
        assert self._health("live")["orphans"] == 0
        assert self._health("dead")["orphans"] == 1
        stuck = {r["job"] for r in runlog.orphans()}
        assert stuck == {"dead"}

    def test_the_hand_typed_query_example_uses_the_same_threshold(self):
        """run/query.py's `orphans` example said `age_h > 1` while the digest,
        the watchdog and Grafana all used three hours, so the query a human
        types by hand reported orphans the alerting paths did not."""
        from run.query import EXAMPLES

        _desc, sql = EXAMPLES["orphans"]
        assert f"age_h > {runlog.ORPHAN_MIN_AGE_S / 3600.0:g}" in sql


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

    def test_a_decline_counts_as_a_run_but_not_as_a_failure(self):
        """watchdog.check_job_failures reads `failures` and dispatches an
        unattended agent on it. Two correct refusals by the coverage audit's
        dirty-tree guard put a 4 in this column and bought exactly that."""
        self._runs("demo", 3, 1)
        with runlog.track("demo") as run:
            run.decline("working tree is dirty")
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        assert s["runs"] == 5
        assert s["failures"] == 1
        assert s["declined"] == 1

    def test_the_view_and_summary_agree_about_declines(self):
        """shared/views.py and runlog.summary() answer the same question for
        Datasette and for Python, and this file's history is the two drifting
        -- the orphan grace period was wrong in both, differently."""
        self._runs("demo", 2, 1)
        with runlog.track("demo") as run:
            run.decline("precondition unmet")
        s = next(x for x in runlog.summary() if x["job"] == "demo")
        row = db.connect().execute(
            "SELECT runs, failures, declined FROM v_job_health WHERE job='demo'"
        ).fetchone()
        assert (row["runs"], row["failures"], row["declined"]) == (
            s["runs"], s["failures"], s["declined"])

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
