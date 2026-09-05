"""Lift is not comparable across base rates, so a tier is part of its key.

lift = P(both) / (P(a) P(b)) is bounded above by 1 / max(P(a), P(b)). A tier
hitting 21% can reach 4.8; one hitting 50% cannot exceed 2.0. Pooling them does
not average two estimates of one quantity -- it mixes quantities with different
ceilings, and the bigger population wins.

Measured on the real archive: same_player lift is 1.904 among demons (225,918
pairs), 1.337 among standards (787 pairs), and 1.470 pooled. The entry builder
restricts slips to standard tier and was using the pooled number.
"""

import pytest

from shared import correlations as C
from shared import db, outcomestore  # noqa: F401


SQL = """INSERT OR REPLACE INTO graded_legs(
           projection_id, game_id, player_id, stat_key, league, player,
           team, stat, line, tier, value, over_hit, is_push,
           board_seen_ts, graded_ts)
         VALUES(?,?,?,?,'MLB',?,?,?,0.5,?,?,?,0,0,0)"""


def legs(rows):
    """One executemany, one commit: the populations here are ~1200 legs each
    and a commit per row makes the suite noticeably slower for nothing."""
    with db.write_lock:
        db.connect().executemany(SQL, rows)
        db.connect().commit()


def population(tier, both, only_a, only_b, neither, prefix=""):
    """Games with a two-leg same-player pair, in the four outcome cells.

    Sized past MIN_PAIRS on purpose so the default floor is exercised rather
    than tuned around -- a test that lowers the threshold it is testing under
    proves less than it appears to.
    """
    rows, i = [], 0
    for kind, count in (("both", both), ("a", only_a), ("b", only_b),
                        ("no", neither)):
        for _ in range(count):
            g = f"mlb:2026-09-03:{prefix}{tier}{i}"
            p = f"P{prefix}{tier}{i}"
            for suffix, stat, hit in (
                    ("a", "Hits", kind in ("both", "a")),
                    ("b", "Runs", kind in ("both", "b"))):
                rows.append((f"{prefix}{tier}{i}{suffix}", g, f"mlb:{p}",
                             stat.lower(), p, "NYY", stat, tier,
                             1.0 if hit else 0.0, 1 if hit else 0))
            i += 1
    legs(rows)


# p_a = p_b = 0.2, p_both = 0.10 -> lift 2.50
DEMON = dict(both=120, only_a=120, only_b=120, neither=840)      # 1200 games
# p_a = p_b = 0.5, p_both = 0.30 -> lift 1.20
STANDARD = dict(both=360, only_a=240, only_b=240, neither=360)   # 1200 games


# ------------------------------------------------------------- the finding

def test_a_tier_lift_is_not_the_pooled_lift():
    """Two tiers with genuinely different lifts must not average into one.

    demon: p_a = p_b = 0.2, p_both = 0.10  -> lift 2.50
    standard: p_a = p_b = 0.5, p_both = 0.30 -> lift 1.20
    """
    population("demon", **DEMON)
    population("standard", **STANDARD)
    C.refresh()

    assert C.lift("same_player", tier="demon") == pytest.approx(2.5, abs=0.01)
    assert C.lift("same_player", tier="standard") == pytest.approx(1.2,
                                                                   abs=0.01)
    pooled = C.lift("same_player", tier=C.ALL_TIERS)
    assert pooled != pytest.approx(2.5, abs=0.01)
    assert pooled != pytest.approx(1.2, abs=0.01)


def test_the_bigger_population_dominates_the_pooled_row():
    """Why pooling is not merely imprecise: it is the demon number."""
    population("demon", **DEMON)
    population("standard", both=180, only_a=120, only_b=120, neither=180)
    C.refresh()
    pooled = C.lift("same_player", tier=C.ALL_TIERS)
    demon = C.lift("same_player", tier="demon")
    standard = C.lift("same_player", tier="standard")
    assert abs(pooled - demon) < abs(pooled - standard)


# --------------------------------------------------------------- the wiring

def test_a_cross_tier_pair_has_no_single_base_rate():
    """It falls back to pooled rather than being assigned to one side."""
    assert C._pair_tier({"tier": "demon"}, {"tier": "standard"}) == C.ALL_TIERS
    assert C._pair_tier({"tier": "demon"}, {"tier": "demon"}) == "demon"
    # A missing tier is a standard leg, which is what the board defaults to.
    assert C._pair_tier({}, {}) == "standard"
    assert C._pair_tier({"odds_type": "goblin"},
                        {"odds_type": "goblin"}) == "goblin"


def test_an_unknown_tier_is_not_invented_as_a_bucket():
    assert C._pair_tier({"tier": "mystery"}, {"tier": "mystery"}) == C.ALL_TIERS


def test_joint_prices_a_pair_at_its_own_tier():
    population("demon", **DEMON)
    population("standard", **STANDARD)
    C.refresh()

    def two(tier):
        return [{"player": "A", "player_id": "x", "team": "NYY", "prob": 0.5,
                 "stat": "Hits", "tier": tier},
                {"player": "A", "player_id": "x", "team": "NYY", "prob": 0.5,
                 "stat": "Runs", "tier": tier}]

    d = C.joint(two("demon"))
    s = C.joint(two("standard"))
    assert d["boost"] > s["boost"]
    assert d["pairs"][0]["tier"] == "demon"
    assert s["pairs"][0]["tier"] == "standard"


def test_a_tier_with_no_measurement_falls_back_to_pooled():
    population("demon", **DEMON)
    C.refresh()
    # goblin was never measured; the pooled row is the honest fallback.
    assert C.lift("same_player", tier="goblin") == pytest.approx(
        C.lift("same_player", tier=C.ALL_TIERS))


def test_never_measured_at_all_is_independence():
    assert C.lift("same_player", tier="standard") == 1.0


def test_a_cross_tier_pair_is_excluded_from_both_measurements():
    """Counting it in either would put a mixed base rate inside a tier."""
    rows = []
    for i in range(600):
        g, p = f"mlb:2026-09-03:x{i}", f"Q{i}"
        hit = 1 if i < 300 else 0
        rows.append((f"x{i}a", g, f"mlb:{p}", "hits", p, "NYY", "Hits",
                     "demon", float(hit), hit))
        rows.append((f"x{i}b", g, f"mlb:{p}", "runs", p, "NYY", "Runs",
                     "standard", float(hit), hit))
    legs(rows)
    C.refresh()

    stored = {r["tier"]: r["pairs"] for r in db.connect().execute(
        f"SELECT tier, pairs FROM {C.TABLE} "
        "WHERE rel='same_player' AND stat_a='*'")}
    # Neither tier claims it...
    assert stored.get("demon") is None and stored.get("standard") is None
    # ...but the pooled row, which is explicitly about mixtures, does.
    assert stored.get(C.ALL_TIERS) == 600


# ------------------------------------------------------------- persistence

def test_the_two_tiers_do_not_overwrite_each_other():
    """The reason tier had to enter the PRIMARY KEY, not just the columns."""
    population("demon", **DEMON)
    population("standard", **STANDARD)
    C.refresh()
    rows = db.connect().execute(
        f"SELECT tier, lift FROM {C.TABLE} "
        "WHERE rel='same_player' AND stat_a='*' ORDER BY tier").fetchall()
    tiers = [r["tier"] for r in rows]
    assert "demon" in tiers and "standard" in tiers and C.ALL_TIERS in tiers
    assert len(set(tiers)) == len(tiers)


def test_refresh_is_idempotent():
    population("standard", **STANDARD)
    a = C.refresh()
    b = C.refresh()
    assert a == b
    n = db.connect().execute(
        f"SELECT COUNT(*) c FROM {C.TABLE}").fetchone()["c"]
    assert n == a


def test_stats_defaults_to_the_tier_the_builder_bets():
    population("demon", **DEMON)
    population("standard", **STANDARD)
    C.refresh()
    s = C.stats()
    assert s["tier"] == "standard"
    assert s["lifts"]["same_player"] == pytest.approx(1.2, abs=0.01)
    # Every tier is still visible, because the spread is the point.
    assert set(s["by_tier"]) >= {"demon", "standard", C.ALL_TIERS}
    assert "not comparable" in s["note"]
