"""The event log's central promise, checked against reality for the first time.

Nothing in production calls eventlog.replay(). The archive is written and never
read, so the property the whole design rests on -- "replay reproduces what the
system knew and when" -- had never been exercised on real data.

It does not hold exactly. Measured over 79,188 real envelopes: 991 inversions
against the running high-water mark, worst 1.001s, all in one partition -- and
at the largest the stamp steps back a full second while the bookmaker in the
venue_id changes, betmgm -> caesars, inside one writer burst.

The cause is NOT established (see the module docstring, which says so rather
than inventing one). These tests therefore pin the MEASUREMENT rather than a
theory: that ordering_report counts what is there, that a large inversion is
distinguishable from small jitter, and that replay still returns every event.

Deliberately NOT asserted here: that real logs are under any particular
tolerance. They are not -- the live log is at 1.001s -- and writing a
threshold the real data already violates is how a test gets marked xfail and
then deleted.
"""

import time

import pytest

from shared import eventlog
from shared.envelope import QUOTE, Envelope


def ev(ingest, venue="parlayapi", vid="m1"):
    return Envelope(venue=venue, kind=QUOTE, venue_id=vid, payload={},
                    source_ts=ingest, ingest_ts=ingest)


def write(root, venue, stamps, day="2026-09-02"):
    log = eventlog.EventLog(root=root)
    for t in stamps:
        log.append(ev(t, venue=venue))
    log.close()
    return log


# ------------------------------------------------------------- it replays

def test_a_sorted_partition_reports_no_inversions(tmp_path):
    now = time.time()
    write(tmp_path, "parlayapi", [now, now + 1, now + 2])
    r = eventlog.ordering_report(tmp_path)
    assert r["events"] == 3
    assert r["inversions"] == 0
    assert r["worst_s"] == 0.0
    assert r["unsorted_files"] == 0


def test_replay_returns_every_event(tmp_path):
    now = time.time()
    write(tmp_path, "parlayapi", [now + i for i in range(50)])
    assert len(list(eventlog.replay(tmp_path))) == 50


def test_a_backwards_stamp_is_counted_not_hidden(tmp_path):
    """heapq.merge on inputs that are not sorted returns output that is not
    sorted, silently. The point of the report is that it stops being silent."""
    now = time.time()
    write(tmp_path, "parlayapi", [now, now + 5, now + 4])
    r = eventlog.ordering_report(tmp_path)
    assert r["inversions"] == 1
    assert r["worst_s"] == pytest.approx(1.0, abs=0.01)
    assert r["unsorted_files"] == 1


def test_small_and_large_inversions_are_distinguishable(tmp_path):
    """worst_s is the number that matters, and it has to separate a
    microsecond of jitter from a real backwards jump -- otherwise there is no
    way to tell "already there" from "something broke"."""
    now = time.time()
    write(tmp_path, "jitter", [now, now + 0.000_5, now + 0.000_2])
    write(tmp_path, "step", [now, now + 30, now + 1])

    jitter = eventlog.ordering_report(tmp_path, venues=["jitter"])
    step = eventlog.ordering_report(tmp_path, venues=["step"])
    assert jitter["inversions"] >= 1 and step["inversions"] >= 1
    assert jitter["worst_s"] < 0.01
    assert step["worst_s"] > 20


def test_worst_is_against_the_high_water_mark_not_the_previous_event(tmp_path):
    """Adjacent-pair counting and high-water counting give different answers
    on the same file -- 14 versus 991 on the live log -- so which one this
    reports has to be pinned, or the number moves without the data moving."""
    now = time.time()
    # One late event, then several that are earlier than the high-water mark
    # but each later than the one before it.
    write(tmp_path, "parlayapi", [now, now + 10, now + 1, now + 2, now + 3])
    r = eventlog.ordering_report(tmp_path)
    assert r["inversions"] == 3            # adjacent-pair counting gives 1
    assert r["worst_s"] == pytest.approx(9.0, abs=0.01)


# --------------------------------------------------- merged across venues

def test_the_merge_interleaves_venues_by_ingest_ts(tmp_path):
    now = time.time()
    write(tmp_path, "parlayapi", [now, now + 2, now + 4])
    write(tmp_path, "kalshi_weather", [now + 1, now + 3, now + 5])

    got = [e.ingest_ts for e in eventlog.replay(tmp_path)]
    assert got == sorted(got)
    assert len(got) == 6


def test_a_venue_filter_narrows_the_report(tmp_path):
    now = time.time()
    write(tmp_path, "parlayapi", [now, now + 1])
    write(tmp_path, "kalshi_weather", [now, now + 1, now + 2])

    assert eventlog.ordering_report(tmp_path)["events"] == 5
    assert eventlog.ordering_report(tmp_path,
                                    venues=["parlayapi"])["events"] == 2


def test_an_empty_log_is_zero_not_an_error(tmp_path):
    r = eventlog.ordering_report(tmp_path / "nothing")
    assert r["events"] == 0 and r["inversions"] == 0


# ------------------------------------------------- the claim in the docstring

def test_the_docstring_states_the_measurement_and_refuses_a_cause():
    """It said "each is already sorted", full stop, and that is false. A
    comment asserting a property nobody measured is how the property stops
    being checked -- and inventing a mechanism to explain it would be the
    same mistake one level down.

    Matched on collapsed whitespace, because the phrases wrap.
    """
    doc = " ".join((eventlog.__doc__ or "").split())
    assert "is already sorted, and replay" not in doc
    assert "991 inversions" in doc, "the measured number is not recorded"
    assert "CAUSE IS NOT ESTABLISHED" in doc, (
        "the docstring should refuse to assert an unverified mechanism")
