"""The coarse relationship lift, measured twice.

iteration 9 gated stat-pair DETAIL on a split-half test, and standard tier
failed it -- so lift_for falls back to the relationship lift, which means the
coarse number is the one multiplying every stacked slip. Nothing had ever
measured it twice.

It holds. The value of the test is that it now says so with a date on it, and
reports the spread beside the effect: standard same_team is 1.0489 pooled with
halves at 1.0298 and 1.0742, so the measurement wobble (0.044) is about the
size of the whole effect (0.049). That is a fact a single pooled lift cannot
express.
"""

import pytest

from shared import correlations as C
from shared import db, outcomestore  # noqa: F401


SQL = """INSERT OR REPLACE INTO graded_legs(
           projection_id, game_id, player_id, stat_key, league, player,
           team, stat, line, tier, value, over_hit, is_push, game_date,
           board_seen_ts, graded_ts)
         VALUES(?,?,?,?,'MLB',?,?,?,0.5,?,?,?,0,?,0,0)"""


def slate(date, tier, games, per_game, both, only_a, only_b, prefix=""):
    """Games on one date, each holding a same-team pair of two players."""
    rows, i = [], 0
    kinds = ([("both", both), ("a", only_a), ("b", only_b),
              ("no", games - both - only_a - only_b)])
    for kind, count in kinds:
        for _ in range(count):
            g = f"mlb:{date}:{prefix}{tier}{i}"
            for who, stat, hit in (
                    ("X", "Hits", kind in ("both", "a")),
                    ("Y", "Runs", kind in ("both", "b"))):
                p = f"P{prefix}{tier}{date}{i}{who}"
                rows.append((f"{prefix}{tier}{date}{i}{who}", g, f"mlb:{p}",
                             stat.lower(), p, "NYY", stat, tier,
                             1.0 if hit else 0.0, 1 if hit else 0, date))
            i += 1
    with db.write_lock:
        db.connect().executemany(SQL, rows)
        db.connect().commit()


DATES = ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04",
         "2026-09-05", "2026-09-06"]


def stable_population(tier="standard"):
    """Same lift in both halves: p_a = p_b = 0.5, p_both = 0.3 -> 1.20."""
    for d in DATES:
        slate(d, tier, games=400, per_game=2, both=120, only_a=80, only_b=80)


# ------------------------------------------------------------- measurement

def test_a_stable_lift_reports_matching_halves():
    stable_population()
    C.refresh_stability()
    st = C.stability("same_team", tier="standard")
    assert st is not None
    assert st["half_a"] == pytest.approx(1.2, abs=0.02)
    assert st["half_b"] == pytest.approx(1.2, abs=0.02)
    assert st["spread"] < 0.05
    assert st["same_side"] is True
    assert st["thin"] is False


def test_a_lift_that_flips_around_independence_is_flagged():
    """opponent does this in every tier: noise centred on 1.0, not an effect.

    Correlated in the first half, anti-correlated in the second. The pooled
    number would land near 1.0 and look like a clean measurement of nothing;
    same_side is what distinguishes that from a real small effect.
    """
    for d in DATES[:3]:
        slate(d, "standard", games=400, per_game=2,
              both=140, only_a=60, only_b=60)      # lift ~1.4
    for d in DATES[3:]:
        slate(d, "standard", games=400, per_game=2,
              both=60, only_a=140, only_b=140)     # lift below 1
    C.refresh_stability()
    st = C.stability("same_team", tier="standard")
    assert st["same_side"] is False
    assert st["spread"] > 0.1


def test_a_thin_half_is_marked_rather_than_trusted():
    for d in DATES:
        slate(d, "standard", games=20, per_game=2, both=6, only_a=4, only_b=4)
    C.refresh_stability()
    st = C.stability("same_team", tier="standard")
    assert st["thin"] is True


def test_nothing_measured_returns_none():
    assert C.stability("same_team", tier="standard") is None


def test_too_few_slate_dates_to_split():
    slate("2026-09-01", "standard", games=400, per_game=2,
          both=120, only_a=80, only_b=80)
    assert C.refresh_stability() == 0


# ---------------------------------------------------------------- scoping

def test_each_tier_is_split_on_its_own_pairs():
    """A tier's stability must not be borrowed from another -- the same rule
    the lift itself follows."""
    stable_population("standard")
    for d in DATES:
        slate(d, "demon", games=400, per_game=2, both=40, only_a=160,
              only_b=160, prefix="d")
    C.refresh_stability()
    std = C.stability("same_team", tier="standard")
    dem = C.stability("same_team", tier="demon")
    assert std["half_a"] == pytest.approx(1.2, abs=0.05)
    assert dem["half_a"] != pytest.approx(std["half_a"], abs=0.05)


def test_stability_rides_the_pass_that_produces_relationship_lifts():
    """by_stat=False is the pass that measures the lifts stability describes.

    Hooked to the by_stat=True pass instead, it would go stale precisely when
    the relationship lifts it qualifies had just been recomputed.
    """
    stable_population()
    C.refresh(by_stat=False)
    assert C.stability("same_team", tier="standard") is not None


def test_stats_carries_the_halves_beside_the_pooled_lift():
    stable_population()
    C.refresh(by_stat=False)     # relationship lifts + stability
    s = C.stats(tier="standard")
    assert s["lifts"]["same_team"] == pytest.approx(1.2, abs=0.02)
    st = s["stability"]["same_team"]
    assert st and st["half_a"] and st["half_b"]
