"""Filtering the performance page to one calendar month.

A month is the only range with a CEILING. Every trailing window ("last 30
days") ends at now by definition, so range_start alone was enough -- but
"2026-08" without an upper bound silently means "August onwards", which would
show September's money under an August heading.

The month list is derived from the data, not hardcoded. Offering twelve months
of 2026 when the ledger holds two would present ten filters that return
nothing, and a filter that returns nothing reads as broken rather than as
honest.
"""

import contextlib
import datetime
import os
import time

import pytest

from shared import accountstore as A
from shared import db


def txn(tid, kind, cents, iso, ts):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO transactions(
                 txn_id, kind, amount_cents, created_at, ts, ingest_ts)
               VALUES(?,?,?,?,?,0)""", (tid, kind, cents, iso, ts))
        db.connect().commit()


def at(y, m, d=15):
    dt = datetime.datetime(y, m, d, 12, 0).astimezone()
    return dt.isoformat(), dt.timestamp()


@pytest.fixture()
def ledger():
    for i, (y, m, cents) in enumerate([(2026, 7, 1000), (2026, 7, 2000),
                                       (2026, 8, 3000), (2026, 9, 4000)]):
        iso, ts = at(y, m)
        txn(f"t{i}", "deposit", cents, iso, ts)


# ------------------------------------------------------------------ bounds

def test_a_month_has_both_bounds():
    start, end = A.range_bounds("2026-08")
    assert start is not None and end is not None
    assert end > start
    # Exactly one month wide, whatever the month's length.
    assert 27 * 86400 < (end - start) < 32 * 86400


def test_december_rolls_into_the_next_year():
    """mo + 1 would be month 13."""
    _start, end = A.range_bounds("2026-12")
    # December's ceiling IS January's floor -- stated as an identity rather
    # than by rendering the instant, because rendering re-introduces the
    # timezone question the bounds already answered.
    assert end == A.range_bounds("2027-01")[0]


@contextlib.contextmanager
def _tz(name):
    """Run under a specific timezone, where the platform allows it.

    THE TEST BELOW USED TO DEPEND ON WHERE IT RAN. `range_bounds` converts
    naive datetimes with .timestamp(), which applies the HOST's local offset --
    correct, and the whole point. But the assertion "at least one month is not
    a whole number of days" is only true in a zone that observes daylight
    saving, so it passed on the America/Chicago dev box and failed on CI, whose
    runners are UTC. The code was right; the test was reading the environment.

    time.tzset() is POSIX-only, so on Windows this yields without changing
    anything and the caller falls back to the host zone.
    """
    if not hasattr(time, "tzset"):
        yield False
        return
    prev = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield True
    finally:
        if prev is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = prev
        time.tzset()


def _observes_dst(year=2026):
    """Does the CURRENT local zone change its offset during the year?"""
    jan = datetime.datetime(year, 1, 15).astimezone().utcoffset()
    jul = datetime.datetime(year, 7, 15).astimezone().utcoffset()
    return jan != jul


def _check_month_spans():
    """Every month a whole number of local days, tiling the year."""
    spans = {}
    for mo in range(1, 13):
        start, end = A.range_bounds(f"2026-{mo:02d}")
        spans[mo] = (end - start) / 3600.0
        # Whole days give or take ONE HOUR: a month containing a clock change
        # really is 23 or 25 hours short/long, and forcing it to 24-hour
        # multiples would be re-introducing the bug.
        assert abs(spans[mo] % 24) in (0.0, 1.0, 23.0), \
            f"2026-{mo:02d} spans {spans[mo]}h"
        assert 27 * 24 <= spans[mo] <= 32 * 24

    # The invariant that actually matters: the months tile the year with no
    # gap and no overlap, so no transaction can fall between two filters or
    # into both. True in EVERY zone, DST or not.
    for mo in range(1, 12):
        assert A.range_bounds(f"2026-{mo:02d}")[1] == \
            A.range_bounds(f"2026-{mo + 1:02d}")[0]
    return spans


def test_a_month_boundary_survives_a_daylight_saving_change():
    """Every month must be a whole number of local days.

    Stamping a fixed offset taken from today would apply summer time to a
    winter month, putting its edges an hour out -- and the edge is exactly
    where a transaction lands in the wrong bucket.
    """
    # FORCED INTO A DST ZONE WHERE THE PLATFORM ALLOWS IT, so the clock-change
    # behaviour is actually exercised on a UTC CI runner rather than silently
    # skipped there.
    with _tz("America/Chicago") as forced:
        spans = _check_month_spans()
        if forced or _observes_dst():
            assert any(s % 24 != 0 for s in spans.values()), \
                "no month absorbed a clock change -- the DST handling was flattened"


# The tiling invariant holds in every zone, including one with no DST at all.
# UTC is what CI runs, so this is the case that used to fail.
def test_months_tile_the_year_in_a_zone_with_no_dst():
    with _tz("UTC") as forced:
        if not forced:
            pytest.skip("timezone cannot be forced on this platform")
        spans = _check_month_spans()
        assert all(s % 24 == 0 for s in spans.values()), \
            "UTC has no clock changes, so every month must be whole days"


def test_trailing_windows_stay_open_ended():
    for rng in ("7d", "30d", "90d", "1y", "ytd"):
        start, end = A.range_bounds(rng)
        assert end is None, f"{rng} should have no ceiling"
    assert A.range_bounds("all") == (None, None)


def test_a_nonsense_month_is_not_a_range():
    assert A.range_bounds("2026-13") == (None, None)
    assert A.range_bounds("2026-00") == (None, None)
    assert not A.is_valid_range("2026-13")


def test_range_start_still_agrees_with_range_bounds():
    """range_start is kept for callers that only need the floor.

    `now` is pinned: both functions call time.time() independently, so a
    trailing window would otherwise differ by the microseconds between them.
    """
    now = 1_788_000_000.0
    for rng in ("7d", "all", "ytd", "2026-08"):
        assert A.range_start(rng, now) == A.range_bounds(rng, now)[0]


# ----------------------------------------------------------------- months

def test_months_come_from_the_data(ledger):
    keys = [m["key"] for m in A.months()]
    assert keys == ["2026-09", "2026-08", "2026-07"]      # newest first


def test_each_month_reports_what_it_holds(ledger):
    by = {m["key"]: m for m in A.months()}
    assert by["2026-07"]["transactions"] == 2
    assert by["2026-08"]["transactions"] == 1
    assert by["2026-07"]["label"] == "July 2026"


def test_an_empty_ledger_offers_no_months():
    assert A.months() == []


def test_only_months_with_data_are_valid_ranges(ledger):
    assert A.is_valid_range("2026-08")
    assert not A.is_valid_range("2026-01")


# ------------------------------------------------------------- the filter

def test_a_month_excludes_the_months_either_side(ledger):
    july = A.performance("2026-07")
    assert july["deposits_cents"] == 3000        # 1000 + 2000, not 3000 more
    assert july["n_deposits"] == 2
    assert july["label"] == "July 2026"
    assert A.performance("2026-08")["deposits_cents"] == 3000
    assert A.performance("2026-09")["deposits_cents"] == 4000


def test_the_months_sum_to_everything(ledger):
    total = A.performance("all")["deposits_cents"]
    assert sum(A.performance(m["key"])["deposits_cents"]
               for m in A.months()) == total


def test_the_transactions_table_honours_the_ceiling(ledger):
    """Without an upper bound the table would show every row from the 1st on
    while the summary above it showed only that month."""
    assert len(A.transactions("2026-07")) == 2
    assert len(A.transactions("2026-09")) == 1


def test_an_unknown_range_falls_back_rather_than_erroring(ledger):
    out = A.performance("2026-01")
    assert out["range"] == "30d"       # and says so, so the UI highlights it


def test_the_response_carries_the_end_bound(ledger):
    out = A.performance("2026-08")
    assert out["end"] is not None and out["end"] > out["start"]
    assert A.performance("30d")["end"] is None
