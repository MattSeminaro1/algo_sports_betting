"""Price the goblin tier from measurement, not from an assumption about the house.

IMPLIED_GOBLIN_PROB_2PICK = 0.750 and _3PICK = 0.714 are derived by assuming
PrizePicks holds its house edge constant across entry types. That was a fair
guess when nothing could check it. The archive now can: 5,365 goblin legs
across 67 games land at 0.659.

Pricing with the guess overstates a flash+goblin 2-pick by 9.1 EV points and
the 3-pick by 4.8 -- the same probability multiplied by the same payout, only
the probability was never true.

This is the shape iteration 15 named: the fine number was gated and the coarse
one, actually in use, was not. Here it is one level further out -- the number
was not merely ungated, it was never measured at all.
"""

import pytest

from batch_pickem.payouts import (IMPLIED_GOBLIN_PROB_2PICK,
                                  IMPLIED_GOBLIN_PROB_3PICK)
from shared import boardedge as B
from shared import db, outcomestore  # noqa: F401


SQL = """INSERT OR REPLACE INTO graded_legs(
           projection_id, game_id, player_id, stat_key, league, line, tier,
           value, over_hit, is_push, board_seen_ts, graded_ts)
         VALUES(?,?,?,'hits','MLB',0.5,?,?,?,0,0,0)"""


def legs(tier, games, per_game, hit_rate):
    rows = []
    for g in range(games):
        n_hit = round(per_game * hit_rate)
        for i in range(per_game):
            hit = i < n_hit
            rows.append((f"{tier}{g}_{i}", f"mlb:2026-09-03:{tier}{g}",
                         f"pl{tier}{g}_{i}", tier,
                         1.0 if hit else 0.0, 1 if hit else 0))
    with db.write_lock:
        db.connect().executemany(SQL, rows)
        db.connect().commit()


# ------------------------------------------------------------ measured wins

def test_enough_games_means_the_measurement_is_used():
    legs("goblin", games=B.MIN_GAMES, per_game=50, hit_rate=0.66)
    p = B.tier_prob("goblin", fallback=IMPLIED_GOBLIN_PROB_2PICK)
    assert p["source"] == "measured"
    assert p["p"] == pytest.approx(0.66, abs=0.01)
    assert p["p"] != IMPLIED_GOBLIN_PROB_2PICK
    assert f"{p['games']} games" in p["why"]


def test_the_gap_is_the_point():
    """0.659 measured against 0.750 assumed is not a rounding difference."""
    legs("goblin", games=B.MIN_GAMES, per_game=50, hit_rate=0.66)
    p = B.tier_prob("goblin", fallback=IMPLIED_GOBLIN_PROB_2PICK)
    assert IMPLIED_GOBLIN_PROB_2PICK - p["p"] > 0.05
    # A 2x payout turns that into ~9 points of EV.
    assert (IMPLIED_GOBLIN_PROB_2PICK - p["p"]) * 2.0 > 0.15


# ------------------------------------------------------------ thin falls back

def test_a_thin_archive_keeps_the_inferred_constant():
    """A guess is fine while unmeasured. Silently promoting it is not."""
    legs("goblin", games=B.MIN_GAMES - 1, per_game=50, hit_rate=0.90)
    p = B.tier_prob("goblin", fallback=IMPLIED_GOBLIN_PROB_2PICK)
    assert p["source"] == "inferred"
    assert p["p"] == IMPLIED_GOBLIN_PROB_2PICK
    # The measurement is still reported, so the shortfall is visible.
    assert p["measured"] == pytest.approx(0.90, abs=0.01)
    assert "below" in p["why"]


def test_nothing_graded_falls_back_too():
    p = B.tier_prob("goblin", fallback=IMPLIED_GOBLIN_PROB_2PICK)
    assert p["source"] == "inferred" and p["p"] == IMPLIED_GOBLIN_PROB_2PICK
    assert p["legs"] == 0


def test_no_fallback_offered_means_no_price():
    """Better to return None than to invent one."""
    p = B.tier_prob("goblin")
    assert p["p"] is None and p["source"] == "inferred"


def test_the_threshold_is_adjustable_and_honoured():
    legs("goblin", games=5, per_game=50, hit_rate=0.66)
    assert B.tier_prob("goblin", fallback=0.75,
                       min_games=5)["source"] == "measured"
    assert B.tier_prob("goblin", fallback=0.75,
                       min_games=6)["source"] == "inferred"


# ----------------------------------------------------------------- scoping

def test_a_tier_is_measured_on_its_own_legs():
    legs("goblin", games=B.MIN_GAMES, per_game=50, hit_rate=0.66)
    legs("demon", games=B.MIN_GAMES, per_game=50, hit_rate=0.10)
    assert B.tier_prob("goblin", fallback=0.75)["p"] == pytest.approx(
        0.66, abs=0.01)
    assert B.tier_prob("demon", fallback=0.75)["p"] == pytest.approx(
        0.10, abs=0.01)


def test_pushes_are_excluded():
    """A push is not a miss; counting it as one drags the rate down."""
    legs("goblin", games=B.MIN_GAMES, per_game=50, hit_rate=0.66)
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, line, tier,
                 value, over_hit, is_push, board_seen_ts, graded_ts)
               VALUES('push','mlb:2026-09-03:goblin0','plp','hits',1.0,
                      'goblin',1.0,0,1,0,0)""")
        db.connect().commit()
    assert B.tier_prob("goblin", fallback=0.75)["p"] == pytest.approx(
        0.66, abs=0.01)


# --------------------------------------------------------- the daily wiring

def test_daily_imports_the_measured_source():
    """The 5PM batch is the path that prices real entries."""
    import inspect

    from batch_pickem import daily

    src = inspect.getsource(daily)
    assert "boardedge.tier_prob" in src
    # And the slip label must be able to say which was used.
    assert "_gob_note" in src


def test_the_footnote_cannot_claim_measured_when_it_guessed():
    """The note is what a reader trusts if it disagrees with the number."""
    import inspect

    from batch_pickem import daily

    src = inspect.getsource(daily)
    assert 'if _gob["source"] == "measured":' in src
    assert "is MEASURED from" in src
    assert "because the archive is thin" in src
