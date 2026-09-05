"""Calibration, scoped to the tier whose pricing it is meant to validate.

The engine prices STANDARD legs off book probabilities, so "is the book right
about the lines I bet" has to be measured on standard lines. Pooled, the real
sample is 72% demon:

    demon      303 legs   book 0.262   actual 0.205
    goblin      93        book 0.588   actual 0.495
    standard    24        book 0.505   actual 0.250

A headline gap over that is a demon result wearing a general label -- the same
error as the tier-blended hit rate, the pooled lift, and the borrowed
replication licence.

And line_match makes it worse than a plain mixture: a demon line that happens
to equal the book's line is a demon PrizePicks chose NOT to make hard, which is
not a random demon.
"""

import pytest

from shared import calibration as C
from shared import db, views  # noqa: F401


def line(game, player, stat, prob, value, tier, book_line=0.5, match=1,
         date="2026-09-03"):
    con = db.connect()
    with db.write_lock:
        con.execute(
            """INSERT OR REPLACE INTO closing_lines(
                 game_id, player_id, stat_key, market, book_line,
                 fair_prob_over, n_books, dispersion, pp_line, pp_tier,
                 line_match, commence_time, observed_ts)
               VALUES(?,?,?,'m',?,?,3,0.01,?,?,?,?,0)""",
            (game, player, stat, book_line, prob, book_line, tier, match,
             f"{date}T23:00:00Z"))
        con.execute(
            """INSERT OR REPLACE INTO outcomes(
                 game_id, player_id, stat_key, value, source, ingest_ts)
               VALUES(?,?,?,?,'test',0)""", (game, player, stat, value))
        con.execute(
            "INSERT OR REPLACE INTO games(game_id, league, commence_time, "
            "ingest_ts) VALUES(?,'mlb',?,0)", (game, f"{date}T23:00:00Z"))
        con.commit()


def fill(tier, games, per_game, prob, hit_share):
    """`hit_share` of each game's legs land over."""
    for g in range(games):
        for i in range(per_game):
            line(f"mlb:2026-09-03:{tier}{g}", f"mlb:{tier}{g}_{i}", "hits",
                 prob, 1.0 if i < round(per_game * hit_share) else 0.0, tier)


# --------------------------------------------------------------- the scoping

def test_a_tier_is_measured_on_its_own_lines():
    """Demons well calibrated, standards badly. Neither may borrow the other."""
    fill("demon", games=40, per_game=10, prob=0.2, hit_share=0.2)
    fill("standard", games=40, per_game=10, prob=0.5, hit_share=0.2)

    demon = C.summary(tier="demon")
    std = C.summary(tier="standard")
    assert demon["bias"] == pytest.approx(0.0, abs=0.01)
    assert std["bias"] == pytest.approx(-0.3, abs=0.01)
    assert "well calibrated" in demon["verdict"]
    assert "high on overs" in std["verdict"]


def test_the_pooled_number_is_neither():
    fill("demon", games=40, per_game=10, prob=0.2, hit_share=0.2)
    fill("standard", games=40, per_game=10, prob=0.5, hit_share=0.2)
    pooled = C.summary(tier=C.ALL_TIERS)["bias"]
    assert pooled != pytest.approx(0.0, abs=0.01)      # not the demon answer
    assert pooled != pytest.approx(-0.3, abs=0.01)     # not the standard one


def test_the_bigger_tier_dominates_the_pooled_answer():
    """Why pooling is not merely imprecise: it IS the demon number."""
    fill("demon", games=40, per_game=40, prob=0.2, hit_share=0.2)
    fill("standard", games=40, per_game=2, prob=0.5, hit_share=0.2)
    pooled = C.summary(tier=C.ALL_TIERS)["bias"]
    demon = C.summary(tier="demon")["bias"]
    std = C.summary(tier="standard")["bias"]
    assert abs(pooled - demon) < abs(pooled - std)


def test_summary_defaults_to_the_tier_the_engine_bets():
    fill("standard", games=40, per_game=10, prob=0.5, hit_share=0.5)
    fill("demon", games=40, per_game=40, prob=0.2, hit_share=0.2)
    assert C.summary()["tier"] == "standard"


def test_coverage_can_be_asked_per_tier():
    fill("demon", games=10, per_game=10, prob=0.2, hit_share=0.2)
    fill("standard", games=3, per_game=2, prob=0.5, hit_share=0.5)
    assert C.coverage("standard")["legs"] == 6
    assert C.coverage("demon")["legs"] == 100
    assert C.coverage()["legs"] == 106


def test_by_tier_shows_the_mixture_at_a_glance():
    fill("demon", games=10, per_game=30, prob=0.2, hit_share=0.2)
    fill("standard", games=10, per_game=2, prob=0.5, hit_share=0.5)
    rows = {r["tier"]: r for r in C.by_tier()}
    assert rows["demon"]["legs"] == 300
    assert rows["standard"]["legs"] == 20
    assert rows["goblin"]["legs"] == 0
    # The point of the table: standard is a sliver of the pooled sample.
    assert rows["standard"]["legs"] * 10 < rows["demon"]["legs"]


def test_a_thin_tier_is_not_trusted_even_when_the_pool_is_fat():
    """The real situation: 420 pooled legs, 24 of them standard."""
    fill("demon", games=40, per_game=10, prob=0.2, hit_share=0.2)
    fill("standard", games=4, per_game=6, prob=0.5, hit_share=0.5)
    assert C.coverage()["trusted"] is True             # pooled clears it
    assert C.coverage("standard")["trusted"] is False  # the bet tier does not
    assert "descriptive only" in C.summary()["verdict"]
    assert "standard" in C.summary()["verdict"]


def test_the_sentinel_never_reaches_the_prose():
    """ALL_TIERS is '*', a fine key and terrible English."""
    fill("demon", games=2, per_game=2, prob=0.2, hit_share=0.2)
    v = C.summary(tier=C.ALL_TIERS)["verdict"]
    assert "*" not in v and "pooled" in v


def test_buckets_and_edge_test_take_the_tier_too():
    fill("demon", games=10, per_game=10, prob=0.2, hit_share=0.2)
    fill("standard", games=10, per_game=10, prob=0.5, hit_share=0.5)
    assert sum(b["legs"] for b in C.buckets(tier="standard")) == 100
    assert sum(e["legs"] for e in C.edge_test(tier="standard")) == 100
    assert sum(b["legs"] for b in C.buckets()) == 200


# ------------------------------------------------------- views are replaceable

def test_a_view_definition_can_actually_be_changed():
    """CREATE VIEW IF NOT EXISTS silently ignores every later edit.

    Views were registered that way, so changing one had no effect on a database
    that already had it -- the edit applied on a fresh install and nowhere
    else. Every view now drops first.
    """
    import re

    src = views._VIEWS
    created = set(re.findall(r"CREATE VIEW (\w+) AS", src))
    dropped = set(re.findall(r"DROP VIEW IF EXISTS (\w+);", src))
    assert created, "no views found -- did the DDL change shape?"
    assert created == dropped, f"not drop-guarded: {sorted(created - dropped)}"
    assert "CREATE VIEW IF NOT EXISTS" not in src


def test_the_calibration_view_carries_its_tier():
    fill("standard", games=3, per_game=4, prob=0.5, hit_share=0.5)
    fill("demon", games=3, per_game=4, prob=0.2, hit_share=0.25)
    rows = db.connect().execute(
        "SELECT DISTINCT pp_tier FROM v_calibration ORDER BY pp_tier"
    ).fetchall()
    assert [r["pp_tier"] for r in rows] == ["demon", "standard"]
