"""The canned queries, which are documentation that executes.

`run.query --list` is the analytics entry point: it is where someone exploring
the archive learns how to ask. So an example that pools tiers does not merely
return a wrong number once -- it teaches the mistake, and the mistake is the
one this archive has produced four separate times.

views.py states the principle: "the correct thing is also the easy thing".
These tests hold the examples to it.
"""

import re

import pytest

from run.query import EXAMPLES
from shared import db, views  # noqa: F401


# Rate columns whose meaning depends on which population is underneath.
_RATE = re.compile(r"AVG\s*\(\s*over_hit", re.I)

# Naming any of these makes a query tier-aware: either it filters, or it groups
# so the reader sees which population each row describes, or it reads a view
# that already does one of those.
_TIER_AWARE = ("tier", "pp_tier", "wager_sides", "sides",
               "v_tier_sides", "v_stat_edge", "v_calibration", "v_edge_test")


def sqls():
    return {name: sql for name, (_desc, sql) in EXAMPLES.items()}


def test_there_are_examples():
    assert EXAMPLES


@pytest.mark.parametrize("name", sorted(sqls()))
def test_every_example_runs(name):
    """A broken example is worse than none: it is a documented wrong turn."""
    try:
        db.connect().execute(sqls()[name]).fetchall()
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"{name}: {type(e).__name__}: {e}")


@pytest.mark.parametrize("name", sorted(sqls()))
def test_an_over_rate_is_never_computed_across_tiers(name):
    """The error, four times over: a rate pooled across populations.

    demons hit 19.4% blended and 9.1% / 27.7% split; standards hit 50%. A
    query that averages over_hit without saying which tier it means produces a
    number describing no bet anyone can place.
    """
    sql = sqls()[name]
    if not _RATE.search(sql):
        return
    assert any(w in sql for w in _TIER_AWARE), (
        f"{name} averages over_hit with no tier filter or grouping")


@pytest.mark.parametrize("name", sorted(sqls()))
def test_a_sample_gate_counts_games_not_legs(name):
    """HAVING legs >= N treats correlated legs as independent draws.

    100 legs from 4 games is four afternoons. Any example that gates on sample
    size must gate on games, or come from a view that reports both so the
    reader can see the difference.
    """
    sql = sqls()[name]
    m = re.search(r"HAVING\s+legs\s*>=", sql, re.I)
    if not m:
        return
    assert "games" in sql.lower(), (
        f"{name} gates on legs without ever showing games")


def test_the_headline_example_splits_demons():
    """`tier_rates` is described as the headline number, so it is the one that
    must not be the blended one."""
    sql = sqls()["tier_rates"]
    assert "v_tier_sides" in sql
    desc = EXAMPLES["tier_rates"][0]
    assert "side" in desc.lower()


def test_the_calibration_example_names_a_tier():
    sql = sqls()["calibration"]
    assert "pp_tier" in sql
    assert "standard" in sql


def test_the_demon_example_splits_by_takeable_side():
    """Filtering tier='demon' is not enough -- that is still two populations."""
    sql = sqls()["demon_reality"]
    assert "wager_sides" in sql


def test_v_graded_legs_exposes_the_side():
    """An explicit column list is a place a new column must be remembered.

    wager_sides was omitted from GRADED_LEGS_SQL and from this view, so for two
    iterations every consumer saw `tier` and no side.
    """
    cols = {r[1] for r in db.connect().execute("PRAGMA table_info(v_graded_legs)")}
    assert "wager_sides" in cols
    assert {"tier", "over_hit", "is_push", "game_id"} <= cols
