"""A stall detector that cannot tell "flat" from "I only just started".

The detector was reporting "NOT MOVING in 48h" off 4.3 hours of history, on a
box where the metric sampler had run six times. It fires on every fresh
install, and an alarm that is wrong on day one is an alarm that gets ignored on
day thirty -- which is precisely when the real stall happens.
"""

import time

import pytest

from shared import db, metrics

HOUR = 3600.0


@pytest.fixture()
def sample():
    def add(name, ts, value):
        con = db.connect()
        with db.write_lock:
            con.execute(
                "INSERT OR REPLACE INTO metrics(name, ts, value) VALUES(?,?,?)",
                (name, ts, value))
            con.commit()
    return add


def constant(add, name, hours_ago_start, n, value=100.0, step_h=1.0):
    now = time.time()
    for i in range(n):
        add(name, now - (hours_ago_start - i * step_h) * HOUR, value)


# ----------------------------------------------------------- the false alarm

def test_a_short_history_is_not_a_stall(sample):
    """Six samples over four hours cannot show a 48-hour flatline."""
    constant(sample, "graded_legs", hours_ago_start=4.3, n=6, step_h=0.86)
    assert metrics.flatlined("graded_legs", hours=48) is False
    st = metrics.flat_status("graded_legs", hours=48)
    assert st["known"] is False
    assert "too short" in st["why"]
    assert st["samples"] == 6


def test_not_a_stall_is_not_the_same_as_healthy(sample):
    """The distinction the fix exists to preserve: unknown, not fine."""
    constant(sample, "x", hours_ago_start=4.0, n=5)
    st = metrics.flat_status("x", hours=48)
    assert st["flat"] is False and st["known"] is False


# ------------------------------------------------------- the real detection

def test_a_genuine_stall_is_still_caught(sample):
    """A number unchanged across a full window is the failure worth alerting."""
    constant(sample, "graded_legs", hours_ago_start=50.0, n=50)
    assert metrics.flatlined("graded_legs", hours=48) is True
    st = metrics.flat_status("graded_legs", hours=48)
    assert st["known"] is True and st["flat"] is True
    assert "unchanged at 100" in st["why"]


def test_a_moving_series_is_not_flat(sample):
    now = time.time()
    for i in range(50):
        db_ts = now - (50 - i) * HOUR
        with db.write_lock:
            db.connect().execute(
                "INSERT OR REPLACE INTO metrics(name, ts, value) VALUES(?,?,?)",
                ("graded_legs", db_ts, 100.0 + i))
            db.connect().commit()
    st = metrics.flat_status("graded_legs", hours=48)
    assert st["known"] is True and st["flat"] is False
    assert "moved" in st["why"]


def test_a_series_spanning_most_of_the_window_counts(sample):
    """80% of the window is enough; demanding 100% would never fire."""
    constant(sample, "x", hours_ago_start=48.0, n=45, step_h=1.0)
    assert metrics.flat_status("x", hours=48)["known"] is True


def test_a_series_just_under_the_span_threshold_does_not(sample):
    constant(sample, "x", hours_ago_start=30.0, n=30, step_h=1.0)
    st = metrics.flat_status("x", hours=48)
    assert st["known"] is False
    assert st["span_h"] == pytest.approx(29.0, abs=0.2)


def test_too_few_samples_is_reported_as_such(sample):
    constant(sample, "x", hours_ago_start=48.0, n=2, step_h=40.0)
    st = metrics.flat_status("x", hours=48)
    assert st["known"] is False and "sample" in st["why"]


def test_no_samples_at_all(sample):
    st = metrics.flat_status("never_sampled", hours=48)
    assert st == {"flat": False, "known": False, "samples": 0,
                  "span_h": 0.0, "why": "only 0 sample(s)"}
