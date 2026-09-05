"""The licence to use stat-pair detail is per tier, and must be earned there.

REPLICATES = {"same_player"} came from a split-half r of 0.971 measured on the
pooled archive. Split per tier that is a DEMON result (r = 0.977 on 55 pairs);
standard tier has zero stat pairs with enough data to test at all. So for the
tier the entry builder actually bets, the licence is untested rather than
earned -- and the archive grows daily, so the first standard pair to cross
MIN_PAIRS would have been used on a demon's authority.
"""

import time

import pytest

from shared import correlations as C
from shared import db, outcomestore  # noqa: F401


def licence(rel, tier, r, n_pairs):
    with db.write_lock:
        db.connect().execute(
            "INSERT OR REPLACE INTO correlation_replication VALUES(?,?,?,?,?)",
            (rel, tier, r, n_pairs, time.time()))
        db.connect().commit()


def stat_pair(rel, tier, sa, sb, lift, pairs=5000):
    lo, hi = sorted((sa, sb))
    with db.write_lock:
        db.connect().execute(
            f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
            " pairs, p_a, p_b, p_both, lift, measured_ts)"
            " VALUES(?,?,?,?,?,0.3,0.3,0.1,?,0)", (rel, tier, lo, hi, pairs,
                                                   lift))
        db.connect().commit()


def pooled(rel, tier, lift):
    with db.write_lock:
        db.connect().execute(
            f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
            " pairs, p_a, p_b, p_both, lift, measured_ts)"
            " VALUES(?,?,'*','*',999999,0.3,0.3,0.1,?,0)", (rel, tier, lift))
        db.connect().commit()


# ------------------------------------------------------------- the gate

def test_a_licence_earned_in_one_tier_does_not_extend_to_another():
    """The finding, as a test.

    Demons replicate; standards are untested. A standard-tier stat pair must
    NOT be used on the demon result, however strong that result is.
    """
    licence("same_player", "demon", 0.977, 55)
    licence("same_player", "standard", None, 0)
    stat_pair("same_player", "standard", "Home Runs", "RBIs", 3.5)
    pooled("same_player", "standard", 1.337)

    assert C.replicates("same_player", "demon") is True
    assert C.replicates("same_player", "standard") is False
    # ...so the standard bet gets the coarse tier lift, not the 3.5.
    assert C.lift_for("same_player", "Home Runs", "RBIs",
                      tier="standard") == 1.337


def test_the_licensed_tier_does_use_its_detail():
    licence("same_player", "demon", 0.977, 55)
    stat_pair("same_player", "demon", "Home Runs", "RBIs", 3.5)
    pooled("same_player", "demon", 1.9)
    assert C.lift_for("same_player", "Home Runs", "RBIs", tier="demon") == 3.5


def test_an_untestable_tier_is_refused_not_assumed():
    """Zero pairs in both halves is not evidence of replication."""
    licence("same_player", "standard", None, 0)
    assert C.replicates("same_player", "standard") is False


def test_a_tier_with_no_measurement_at_all_is_refused():
    assert C.replicates("same_player", "standard") is False


def test_a_high_r_on_too_few_pairs_is_refused():
    """r = 1.0 on three points is arithmetic, not replication."""
    licence("same_player", "standard", 1.0, 3)
    assert C.replicates("same_player", "standard") is False
    licence("same_player", "standard", 1.0, C.MIN_REPLICATION_PAIRS)
    assert C.replicates("same_player", "standard") is True


def test_a_weak_r_on_plenty_of_pairs_is_refused():
    licence("same_player", "standard", 0.3, 200)
    assert C.replicates("same_player", "standard") is False


def test_the_relationship_set_is_still_a_gate():
    """same_team detail is noise wherever it is measured.

    Even a perfect split-half must not license it, because REPLICATES encodes
    a judgement about the relationship that a single r does not overturn.
    """
    licence("same_team", "demon", 0.99, 500)
    assert C.replicates("same_team", "demon") is False


def test_opponent_is_not_licensed_even_when_it_clears_the_threshold():
    """Measured at r = 0.730 among demons, above MIN_REPLICATION_R."""
    licence("opponent", "demon", 0.730, 106)
    assert C.replicates("opponent", "demon") is False


# --------------------------------------------------------------- storage

SQL = """INSERT OR REPLACE INTO graded_legs(
           projection_id, game_id, player_id, stat_key, league, player,
           team, stat, line, tier, value, over_hit, is_push, game_date,
           board_seen_ts, graded_ts)
         VALUES(?,?,?,?,'MLB',?,?,?,0.5,?,?,?,0,?,0,0)"""


def spread_over_dates(tier="demon", n_dates=6, per_date=250):
    """A population split across enough slates for split_half_r to cut it.

    The split is BY DATE, so a fixture living on one date cannot be tested for
    replication at all -- which is exactly what the real standard tier looks
    like, and why refresh_replication stores nothing for it.
    """
    rows, i = [], 0
    for d in range(n_dates):
        date = f"2026-09-{d + 1:02d}"
        for _ in range(per_date):
            g, p = f"mlb:{date}:{tier}{i}", f"P{tier}{i}"
            hit = i % 4 == 0
            for suffix, stat in (("a", "Hits"), ("b", "Runs")):
                rows.append((f"{tier}{i}{suffix}", g, f"mlb:{p}", stat.lower(),
                             p, "NYY", stat, tier, 1.0 if hit else 0.0,
                             1 if hit else 0, date))
            i += 1
    with db.write_lock:
        db.connect().executemany(SQL, rows)
        db.connect().commit()


def test_refresh_replication_records_every_tier():
    spread_over_dates()
    C.refresh(by_stat=True)

    rows = {(r["rel"], r["tier"]) for r in C.replication_table()}
    for tier in (C.ALL_TIERS, *C.TIERS):
        assert ("same_player", tier) in rows


def test_a_single_slate_cannot_be_tested_for_replication():
    """One date has no halves. Stored as untestable, not as a pass."""
    spread_over_dates(n_dates=1, per_date=600)
    C.refresh(by_stat=True)
    assert C.replicates("same_player", "demon") is False


def test_a_stored_result_carries_its_sample_size():
    licence("same_player", "demon", 0.977, 55)
    row = [r for r in C.replication_table()
           if r["tier"] == "demon" and r["rel"] == "same_player"][0]
    assert row["n_pairs"] == 55
    assert row["r"] == pytest.approx(0.977)
    assert row["measured_ts"] > 0


def test_split_half_can_be_restricted_to_a_tier():
    out = C.split_half_r(tier="standard")
    assert out["tier"] == "standard"
    # With no data it refuses rather than returning a number.
    assert out.get("r") is None or out["by_rel"]["same_player"]["r"] is None


def test_refresh_by_stat_updates_the_licence():
    """A stale `usable` could authorise detail the archive no longer supports."""
    licence("same_player", "demon", 0.99, 999)
    spread_over_dates()
    C.refresh(by_stat=True)
    row = [r for r in C.replication_table()
           if r["tier"] == "demon" and r["rel"] == "same_player"][0]
    assert row["n_pairs"] != 999      # overwritten by the real measurement
