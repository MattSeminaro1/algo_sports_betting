"""The time-series store, and the flatline check it exists for.

`runs` answers "did it run and how long did it take". It cannot answer "is the
archive still growing", and that is the question that catches a slow failure --
the kind where every job exits 0 and a number quietly stops moving. The graded
archive went to zero for two days and nothing noticed; a chart of it would have
shown the cliff on day one.
"""

import time

import pytest

from run import watchdog
from shared import db, metrics, outcomestore


class TestRecord:
    def test_a_sample_is_stored(self):
        metrics.record("demo", 42.0, ts=1000.0)
        assert metrics.series("demo", hours=1e9) == [(1000.0, 42.0)]

    def test_two_samples_make_a_series(self):
        metrics.record("demo", 1.0, ts=1000.0)
        metrics.record("demo", 2.0, ts=2000.0)
        assert [v for _t, v in metrics.series("demo", hours=1e9)] == [1.0, 2.0]

    def test_the_same_instant_replaces(self):
        """Re-running the sampler must not double-count a moment."""
        metrics.record("demo", 1.0, ts=1000.0)
        metrics.record("demo", 9.0, ts=1000.0)
        assert metrics.series("demo", hours=1e9) == [(1000.0, 9.0)]

    def test_a_write_failure_never_raises(self, monkeypatch):
        """A metrics write must not be able to break the job it measures."""
        monkeypatch.setattr(db, "connect",
                            lambda: (_ for _ in ()).throw(RuntimeError("x")))
        metrics.record("demo", 1.0)      # must not raise

    def test_series_respects_the_window(self):
        now = time.time()
        metrics.record("demo", 1.0, ts=now - 100 * 3600)
        metrics.record("demo", 2.0, ts=now - 1 * 3600)
        assert len(metrics.series("demo", hours=24)) == 1


class TestSampleAll:
    def test_it_samples_the_live_database(self):
        got = metrics.sample_all()
        assert "graded_legs" in got and "db_mb" in got

    def test_every_sample_is_persisted(self):
        ts = 12345.0
        got = metrics.sample_all(ts=ts)
        for name in got:
            assert any(t == ts for t, _v in metrics.series(name, hours=1e9))

    def test_a_broken_query_costs_one_series_not_all(self, monkeypatch):
        """A missing table on a half-built install should not abort the sweep."""
        monkeypatch.setitem(metrics.SAMPLES, "bogus",
                            "SELECT COUNT(*) FROM no_such_table")
        got = metrics.sample_all()
        assert "bogus" not in got
        assert "graded_legs" in got

    def test_latest_returns_the_newest_of_each(self):
        metrics.record("demo", 1.0, ts=1000.0)
        metrics.record("demo", 7.0, ts=2000.0)
        assert metrics.latest()["demo"] == 7.0


class TestFlatline:
    """The failure no other check can see."""

    # Samples are spaced across the FULL window on purpose. A flatline claim
    # is a claim about a span of time, and five points an hour apart cannot
    # support one about two days -- the detector used to say otherwise and so
    # fired on every fresh install.
    def _flat(self, name, n=50, step_h=1.0):
        now = time.time()
        for i in range(n):
            metrics.record(name, 100.0, ts=now - i * step_h * 3600)

    def _rising(self, name, n=50, step_h=1.0):
        now = time.time()
        for i in range(n):
            metrics.record(name, 100.0 + i, ts=now - i * step_h * 3600)

    def test_a_flat_count_is_detected(self):
        self._flat("graded_legs")
        assert metrics.flatlined("graded_legs", hours=48) is True

    def test_a_short_history_is_not_yet_a_flatline(self):
        """Six samples over six hours say nothing about the last two days."""
        self._flat("graded_legs", n=6)
        assert metrics.flatlined("graded_legs", hours=48) is False
        assert metrics.flat_status("graded_legs", hours=48)["known"] is False

    def test_a_growing_count_is_not(self):
        self._rising("graded_legs")
        assert metrics.flatlined("graded_legs", hours=48) is False

    def test_too_few_points_is_not_a_finding(self):
        """A fresh install has one sample. That is not evidence of anything."""
        metrics.record("graded_legs", 100.0)
        assert metrics.flatlined("graded_legs", hours=48) is False

    def test_only_the_window_counts(self):
        """Flat last year, growing today, is healthy."""
        now = time.time()
        for i in range(5):
            metrics.record("graded_legs", 50.0, ts=now - (200 + i) * 3600)
        for i in range(5):
            metrics.record("graded_legs", 100.0 + i, ts=now - i * 3600)
        assert metrics.flatlined("graded_legs", hours=48) is False


class TestWatchdog:
    def test_a_flatlined_archive_is_reported(self):
        """The two-day silent failure, caught. Staleness checks miss it because
        files are being written; failure checks miss it because nothing
        failed."""
        now = time.time()
        # Spread over the whole 48h window: a stall is a claim about a span,
        # and six hourly samples cannot make it.
        for i in range(50):
            metrics.record("graded_legs", 31521.0, ts=now - i * 3600)
        r = watchdog.check_flatlined()
        assert r and r["issue"] == "metrics_flatlined"
        assert "graded_legs" in r["title"]

    def test_a_freshly_installed_box_is_quiet(self):
        """The false alarm this guards: hours of history, not days."""
        now = time.time()
        for i in range(6):
            metrics.record("graded_legs", 31521.0, ts=now - i * 3600)
        assert watchdog.check_flatlined() is None

    def test_growth_is_quiet(self):
        now = time.time()
        for i in range(6):
            metrics.record("graded_legs", 31521.0 + i, ts=now - i * 3600)
            metrics.record("outcomes", 1000.0 + i, ts=now - i * 3600)
            metrics.record("closing_lines", 500.0 + i, ts=now - i * 3600)
        assert watchdog.check_flatlined() is None

    def test_no_history_is_quiet(self):
        """A new install must not page about a series it has never sampled."""
        assert watchdog.check_flatlined() is None

    def test_it_is_registered(self):
        assert watchdog.check_flatlined in watchdog.CHECKS


class TestPrune:
    def test_old_points_are_dropped(self):
        now = time.time()
        metrics.record("demo", 1.0, ts=now - 500 * 86400)
        metrics.record("demo", 2.0, ts=now)
        assert metrics.prune(keep_days=400) == 1
        assert len(metrics.series("demo", hours=1e9)) == 1
