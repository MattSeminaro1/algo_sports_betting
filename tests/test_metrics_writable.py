"""The measuring system has to be able to say that it stopped measuring.

On 2026-09-05 a connection held the database's write lock for 45 minutes.
metrics.sample_all() computed all 27 series every sweep and stored none of
them, because the failure hit a bare `except Exception: pass`. Reads were
unaffected, so nothing anywhere looked wrong -- and Grafana's panels are
"ORDER BY ts DESC LIMIT 1" with no time bound, so every one of them kept
serving its last good value. Green dashboards over a system that had stopped
recording.

A stale series and a series that is no longer being written are identical
downstream. Nothing else in the doctor can tell them apart, which is why this
check reads the age AND probes a write.
"""

import time

import pytest

from shared import db, metrics
from run import doctor


class Locked:
    """A connection whose writes fail the way a held lock fails."""

    def execute(self, *a, **kw):
        raise db.sqlite3.OperationalError("database is locked")

    def executemany(self, *a, **kw):
        raise db.sqlite3.OperationalError("database is locked")

    def commit(self):
        pass


class WriteLocked:
    """Reads pass through to a real connection; writes hit the lock.

    A proxy rather than a monkeypatched attribute: sqlite3.Connection's
    methods are read-only slots and cannot be replaced on the instance.
    """

    def __init__(self, con):
        self._con = con

    def executemany(self, *a, **kw):
        raise db.sqlite3.OperationalError("database is locked")

    def __getattr__(self, name):
        return getattr(self._con, name)


# ------------------------------------------------------- the write is loud

def test_a_failed_sweep_write_raises(monkeypatch):
    """Silence here is what made a live outage invisible for 45 minutes."""
    real = db.connect
    metrics.record("warm", 1.0)          # connect once before the patch
    monkeypatch.setattr(db, "connect", lambda: WriteLocked(real()))
    with pytest.raises(db.sqlite3.OperationalError):
        metrics.sample_all()


def test_one_failing_query_still_costs_only_its_own_series(monkeypatch):
    """The soft-fail on individual SAMPLES is deliberate and stays.

    A missing table on a half-built install should cost one number, not the
    sweep. Only losing EVERY series is loud.
    """
    monkeypatch.setitem(metrics.SAMPLES, "_nonsense", "SELECT * FROM no_such")
    out = metrics.sample_all()
    assert "_nonsense" not in out
    assert out                       # everything else still sampled


def test_sample_metrics_run_is_marked_failed(monkeypatch):
    """The raise has to reach runlog, which is what the doctor and the
    job-health view already watch."""
    from shared import runlog

    monkeypatch.setattr(
        metrics, "sample_all",
        lambda *a, **k: (_ for _ in ()).throw(
            db.sqlite3.OperationalError("database is locked")))
    with pytest.raises(db.sqlite3.OperationalError):
        with runlog.track("sample_metrics"):
            metrics.sample_all()
    row = db.connect().execute(
        "SELECT status FROM runs WHERE job='sample_metrics' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    assert row is not None and row[0] != "ok"


# ------------------------------------------------------------- the age read

def test_last_write_age_is_none_on_an_empty_table():
    assert metrics.last_write_age_s() is None


def test_last_write_age_tracks_the_newest_sample():
    metrics.record("demo", 1.0, ts=time.time() - 7200)
    metrics.record("demo", 2.0, ts=time.time() - 60)
    assert metrics.last_write_age_s() == pytest.approx(60, abs=5)


# --------------------------------------------------------------- the doctor

def test_no_samples_yet_is_a_warning_not_a_failure():
    c = doctor.check_metrics_writable()
    assert c.status == doctor.WARN
    assert "no samples" in c.detail


def test_fresh_and_writable_passes():
    metrics.record("demo", 1.0)
    assert doctor.check_metrics_writable().status == doctor.OK


def test_a_stale_sample_warns():
    metrics.record("demo", 1.0, ts=time.time() - 3 * 3600)
    c = doctor.check_metrics_writable()
    assert c.status != doctor.OK
    assert "3.0h ago" in c.detail


def test_blocked_writes_fail_and_say_so(monkeypatch):
    """The live case. It must not be a WARN -- nothing is being recorded."""
    metrics.record("demo", 1.0)
    monkeypatch.setattr(db, "connect", lambda: Locked())

    c = doctor.check_metrics_writable()
    assert c.status == doctor.FAIL
    assert "WRITES BLOCKED" in c.detail
    assert "database is locked" in c.detail
    assert "frozen on its last good value" in c.fix


def test_the_age_is_read_even_when_writes_are_blocked(monkeypatch):
    """db.connect() applies pending DDL on first use, so it needs the write
    lock. A check reporting that writes are blocked must not itself be
    stopped by writes being blocked -- the age comes off a read-only
    connection."""
    metrics.record("demo", 1.0, ts=time.time() - 1800)
    monkeypatch.setattr(db, "connect", lambda: Locked())

    c = doctor.check_metrics_writable()
    assert "0.5h ago" in c.detail        # the age still got read
    assert c.status == doctor.FAIL


def test_the_check_is_registered():
    assert doctor.check_metrics_writable in doctor.CHECKS
