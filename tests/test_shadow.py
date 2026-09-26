"""Scoring what the recommenders said, against what happened.

This is paper trading with no paper: every leg was recorded by
run/compare_push.py at 17:20, before the games, and `graded_legs` says what
happened after. Nothing was tuned on it, so unlike a backtest it cannot be
overfitted -- which is the only reason its numbers mean anything.

The tests that matter are about NOT scoring things wrongly: a push is not a
loss, an Under wins when the over misses, a leg nobody can grade must not
quietly count as either, and a day sampled four times must not weigh four
times as much.
"""

import json
import time

import pytest

from run import shadow
from shared import db


def _comparison(slate, legs, run_ts=None):
    db.connect().execute(
        "INSERT OR REPLACE INTO push_comparisons "
        "(run_ts, slate_date, source, agreed, conflict, batch_only, "
        " elixir_only, legs_json) VALUES(?,?,?,?,?,?,?,?)",
        (run_ts or time.time(), slate, "live", 0, 0, 0, 0, json.dumps(legs)))


def _graded(player, stat, line, game_date, over_hit, is_push=0,
            game_id="g1", value=1.0):
    db.connect().execute(
        "INSERT OR REPLACE INTO graded_legs VALUES"
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f"{player}-{stat}-{line}", game_id, f"p:{player}", stat, "MLB",
         player, "T", stat.title(), line, "standard", value, "src",
         over_hit, is_push, None, game_date, time.time(), time.time(), None))


@pytest.fixture(autouse=True)
def _clean():
    from shared import comparestore, outcomestore  # noqa: F401  (schemas)

    con = db.connect()
    con.execute("DELETE FROM push_comparisons")
    con.execute("DELETE FROM graded_legs")
    con.commit()
    yield


def _leg(player="A Player", side="Over", line=0.5, stat="hits", **kw):
    return {"player": player, "key": player.lower(), "side": side,
            "line": line, "stat": stat, **kw}


def test_an_over_that_hit_is_a_win():
    _comparison("2026-09-25", {"batch_only": [_leg(side="Over")]})
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)

    rows = shadow.collect()
    assert [r["won"] for r in rows] == [True]


# THE SIDE MATTERS, and getting it backwards would invert every conclusion
# this tool exists to produce.
def test_an_under_wins_when_the_over_missed():
    _comparison("2026-09-25", {"batch_only": [_leg(side="Under")]})
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=0)

    assert [r["won"] for r in shadow.collect()] == [True]


def test_an_under_loses_when_the_over_hit():
    _comparison("2026-09-25", {"batch_only": [_leg(side="Under")]})
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)

    assert [r["won"] for r in shadow.collect()] == [False]


# A PUSH IS A REFUND, NOT A LOSS. Counting the 37 refunds in `entries` as
# total losses is exactly what made the reported ROI -16.6% when the ledger
# said -7.1%; the same mistake here would understate both sides.
def test_a_push_is_neither_won_nor_lost():
    _comparison("2026-09-25", {"batch_only": [_leg(line=1.0)]})
    _graded("A Player", "hits", 1.0, "2026-09-25", over_hit=0, is_push=1)

    rows = shadow.collect()
    assert rows[0]["graded"] is True
    assert rows[0]["won"] is None


def test_an_ungradeable_leg_counts_as_neither():
    """No outcome feed for the league, or the game has not settled."""
    _comparison("2026-09-25", {"batch_only": [_leg(player="Esports Person")]})

    rows = shadow.collect()
    assert rows[0]["graded"] is False and rows[0]["won"] is None


# AGREED LEGS BELONG TO BOTH. They reached it independently, so crediting
# only one would make whichever side is listed first look better.
def test_an_agreed_leg_scores_for_both_sides():
    _comparison("2026-09-25", {"agreed": [_leg()]})
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)

    assert sorted(r["source"] for r in shadow.collect()) == ["batch", "elixir"]


# A CONFLICT IS THE ONE CASE WITH TWO ANSWERS -- opposite sides of one prop,
# so exactly one of them is right and the scoring has to split them.
def test_a_conflict_scores_each_side_separately():
    _comparison("2026-09-25", {"conflict": [
        _leg(side="Over", elixir_side="Under")]})
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)

    got = {r["source"]: r["won"] for r in shadow.collect()}
    assert got == {"batch": True, "elixir": False}


# compare_push runs more than once on some days -- four rows exist for
# 2026-09-23 -- and counting a leg per RUN would weight a slate by how often
# it happened to be sampled.
def test_a_leg_recorded_twice_in_one_slate_counts_once():
    leg = {"batch_only": [_leg()]}
    _comparison("2026-09-25", leg, run_ts=1000)
    _comparison("2026-09-25", leg, run_ts=2000)
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)

    assert len(shadow.collect()) == 1


def test_the_same_leg_on_two_slates_counts_twice():
    _comparison("2026-09-25", {"batch_only": [_leg()]}, run_ts=1000)
    _comparison("2026-09-26", {"batch_only": [_leg()]}, run_ts=2000)
    _graded("A Player", "hits", 0.5, "2026-09-25", over_hit=1)
    _graded("A Player", "hits", 0.5, "2026-09-26", over_hit=0, game_id="g2")

    assert sorted(r["slate"] for r in shadow.collect()) == \
        ["2026-09-25", "2026-09-26"]


# CLUSTERED ON GAME. Legs inside one game move together, so a binomial
# interval over legs would be far too narrow -- the same rule every other
# measurement in this project follows.
def test_the_interval_is_clustered_on_game_not_legs():
    rows = [{"won": True, "game_id": "g1"} for _ in range(20)]
    rows += [{"won": False, "game_id": "g2"} for _ in range(20)]

    rate, hw, n, g = shadow._rate(rows)

    assert n == 40 and g == 2
    assert rate == 0.5
    # Two games cannot support an interval; it must say so rather than
    # inventing a narrow one off 40 correlated legs.
    import math
    assert math.isnan(hw)


def test_slate_filter_narrows(tmp_path):
    _comparison("2026-09-25", {"batch_only": [_leg()]}, run_ts=1000)
    _comparison("2026-09-26", {"batch_only": [_leg(player="B Player")]},
                run_ts=2000)

    assert {r["slate"] for r in shadow.collect("2026-09-26")} == {"2026-09-26"}


def test_no_data_is_not_a_crash():
    assert shadow.collect() == []
    shadow.report([])
