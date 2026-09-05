"""The cheapest edge search, and the discipline that stops it inventing one.

A standard line is meant to be a 50/50, so a stat landing away from it is a
soft line or a grading bug. The whole value of the search depends on counting
GAMES rather than legs: legs inside one game share a pitcher and a park, and
treating them as independent draws is what produced this project's earlier
14-to-36 point "calibration gap" measured on a single afternoon.
"""

import pytest

from shared import boardedge as B
from shared import db, outcomestore  # noqa: F401


SQL = """INSERT OR REPLACE INTO graded_legs(
           projection_id, game_id, player_id, stat_key, league, line, tier,
           value, over_hit, is_push, board_seen_ts, graded_ts)
         VALUES(?,?,?,?,'MLB',0.5,?,?,?,0,0,0)"""


def legs(stat, games, per_game, hit_rate, tier="standard", prefix=""):
    """`hit_rate` of the legs in each game are overs."""
    rows = []
    for g in range(games):
        n_hit = round(per_game * hit_rate)
        for i in range(per_game):
            hit = i < n_hit
            rows.append((f"{prefix}{stat}{g}_{i}", f"mlb:2026-09-03:{prefix}{g}",
                         f"pl{prefix}{g}_{i}", stat, tier,
                         1.0 if hit else 0.0, 1 if hit else 0))
    with db.write_lock:
        db.connect().executemany(SQL, rows)
        db.connect().commit()


# ------------------------------------------------------------ games, not legs

def test_z_is_computed_on_games_not_legs():
    """The load-bearing choice.

    100 legs across 4 games at 72% overs. Counted on LEGS that is
    (0.72-0.5)/sqrt(0.25/100) = 4.4 standard errors and looks like a
    discovery. Counted on games it is 0.88, and it is four afternoons.
    """
    legs("hits", games=4, per_game=25, hit_rate=0.7)
    row = [r for r in B.by("stat") if r["bucket"] == "hits"][0]
    assert row["legs"] == 100 and row["games"] == 4
    assert row["over_rate"] == pytest.approx(0.72, abs=0.01)

    on_legs = (row["over_rate"] - 0.5) / (0.25 / row["legs"]) ** 0.5
    assert on_legs > 4.0                  # what the wrong denominator claims
    assert abs(row["z"]) < 1.0            # what counting games actually gives


def test_the_same_rate_on_many_games_does_reach_significance():
    legs("hits", games=60, per_game=4, hit_rate=0.75)
    row = [r for r in B.by("stat") if r["bucket"] == "hits"][0]
    assert row["games"] == 60
    assert row["z"] > B.FLAG_Z
    assert row["flagged"] is True


# --------------------------------------------------------------- the verdict

def test_a_coin_flip_board_is_reported_as_finding_nothing():
    """A negative result stated plainly, not as an absence of output."""
    legs("hits", games=40, per_game=4, hit_rate=0.5)
    legs("runs", games=40, per_game=4, hit_rate=0.5, prefix="r")
    s = B.summary()
    assert "no stat deviates" in s["verdict"]
    assert s["flagged"] == 0 and s["testable"] == 2


def test_a_deviating_stat_is_named_in_the_verdict():
    legs("hits", games=60, per_game=4, hit_rate=0.75)
    s = B.summary()
    assert "deviate" in s["verdict"] and "hits" in s["verdict"]
    assert s["flagged"] == 1


def test_a_thin_stat_is_reported_but_never_flagged():
    """Kept, because hiding a bucket implies the split was exhaustive."""
    legs("walks allowed", games=B.MIN_GAMES - 1, per_game=4, hit_rate=1.0)
    row = [r for r in B.by("stat") if r["bucket"] == "walks allowed"][0]
    assert row["thin"] is True
    assert row["flagged"] is False        # 100% overs, still not a finding
    assert B.summary()["flagged"] == 0


def test_nothing_graded_says_so():
    assert B.summary()["verdict"] == "nothing graded at this tier yet"


def test_only_untestable_stats_says_so():
    legs("hits", games=3, per_game=4, hit_rate=0.9)
    assert "none testable" in B.summary()["verdict"]


# ------------------------------------------------------------- tier scoping

def test_demons_do_not_contaminate_the_standard_search():
    """A demon at 9% would swamp any standard signal if tiers were pooled."""
    legs("hits", games=40, per_game=4, hit_rate=0.5)
    legs("hits", games=40, per_game=20, hit_rate=0.09, tier="demon",
         prefix="d")
    row = [r for r in B.by("stat", tier="standard") if r["bucket"] == "hits"][0]
    assert row["over_rate"] == pytest.approx(0.5, abs=0.02)
    demon = [r for r in B.by("stat", tier="demon") if r["bucket"] == "hits"][0]
    assert demon["over_rate"] < 0.2


def test_by_rejects_a_dimension_it_cannot_serve():
    legs("hits", games=4, per_game=4, hit_rate=0.5)
    assert B.by("nonsense") == []
    assert B.by("stat_key; DROP TABLE graded_legs") == []
    assert db.connect().execute(
        "SELECT 1 FROM sqlite_master WHERE name='graded_legs'").fetchone()


# ------------------------------------------------------------ required edge

def test_required_edge_uses_the_quotes_actually_offered():
    """Not the priced multiplier alone -- that is the best end of a spread the
    engine cannot predict."""
    from shared import accountstore
    from tests.test_payoutaudit import entry

    rows = []
    for top, count in ((6.0, 13), (5.5, 6), (5.75, 3), (3.75, 5)):
        for i in range(count):
            rows.append(entry(f"e-{top}-{i}", 3,
                              [[top], [0.0, 0, 0], [0.0, 0, 0]]))
    accountstore.record_entries(rows)
    legs("hits", games=40, per_game=4, hit_rate=0.5)

    req = B.required_edge(3)
    assert req["actual"] == pytest.approx(0.5, abs=0.02)
    # 1/6 ** (1/3) = 0.5503
    assert req["priced"]["per_leg"] == pytest.approx(0.5503, abs=0.001)
    # The p25 quote is worse, so the bar is higher.
    assert req["p25"]["per_leg"] > req["priced"]["per_leg"]
    assert req["p25"]["gap"] > req["priced"]["gap"] > 0


def test_required_edge_is_none_without_quotes():
    legs("hits", games=40, per_game=4, hit_rate=0.5)
    assert B.required_edge(3) is None


def test_summary_carries_the_bar_beside_the_deviation():
    """Printing a deviation without the bar it must clear is how a 2-point
    wobble starts looking like a strategy."""
    legs("hits", games=40, per_game=4, hit_rate=0.5)
    s = B.summary()
    assert set(s["required"]) == {2, 3}
