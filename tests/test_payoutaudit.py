"""The payout table, audited against what the app actually quoted.

Every EV number in this project multiplies by POWER_MULT. If that constant is
wrong the error lands on every recommendation at once, in whichever direction
the constant is wrong -- and it was measured wrong once already. These tests
guard the measurement that would catch it happening again.
"""

import json

import pytest

from batch_pickem.payouts import POWER_MULT
from shared import accountstore, payoutaudit


def entry(eid, size, ladder, *, result="lost", bet=1000, won=0,
          created="2026-08-10T13:00:00.000-04:00", protection=False,
          promo=False, perfect=None, legs=None):
    """An entry shaped the way the ledger sweep delivers one."""
    top = ladder[0][0] if ladder else None
    return {
        "id": eid, "type": "new_wager",
        "attributes": {
            "result": result, "parlay_count": size, "sport": "MLB",
            "game_mode": "prizepools", "created_at": created,
            "updated_at": created,
            "amount_bet_cents": bet, "amount_won_cents": won,
            "amount_to_win_cents": int(round(top * bet)) if top else None,
            "full_payout_multipliers": ladder,
            "pick_protection": protection, "promo_tag": promo,
            "is_perfect_lineup": perfect,
        },
        "relationships": {"predictions": {
            "data": [{"id": str(i), "type": "prediction"}
                     for i in (legs or [])]}},
    }


def standard(n, size=3, top=6.0, **kw):
    lad = [[top]] + [[0.0, 0.0, 0.0]] * (size - 1)
    return [entry(f"{size}-{i}", size, lad, **kw) for i in range(n)]


# ------------------------------------------------------------------- reading

def test_the_top_rung_is_the_quoted_multiplier():
    accountstore.record_entries([
        entry("a", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]], bet=2000)])
    q = payoutaudit.quotes()
    assert len(q) == 1
    assert q[0]["quoted"] == 6.0
    assert q[0]["model"] == POWER_MULT[3]


def test_an_entry_with_no_ladder_falls_back_to_the_money():
    """Rows captured before payout_ladder existed still carry the ratio."""
    e = entry("a", 3, None, bet=1000)
    e["attributes"]["amount_to_win_cents"] = 5500
    accountstore.record_entries([e])
    q = payoutaudit.quotes()
    assert q[0]["quoted"] == pytest.approx(5.5)


def test_an_entry_with_neither_is_skipped_not_guessed():
    e = entry("a", 3, None, bet=1000)
    e["attributes"]["amount_to_win_cents"] = None
    accountstore.record_entries([e])
    assert payoutaudit.quotes() == []


def test_protected_and_promo_entries_are_a_different_product():
    """Their ladder is not the standard one, so averaging them in is wrong."""
    accountstore.record_entries(
        standard(6, top=6.0)
        + [entry("p", 3, [[3.0, 1.0, 0.0], [3.0, 0, 0], [1.5, 0, 0]],
                 protection=True),
           entry("m", 3, [[9.0], [3.0, 0, 0], [1.5, 0, 0]], promo=True)])

    plain = payoutaudit.quotes()
    assert len(plain) == 6
    assert {q["quoted"] for q in plain} == {6.0}

    assert len(payoutaudit.quotes(include_protected=True)) == 7
    assert len(payoutaudit.quotes(include_promo=True)) == 7
    assert len(payoutaudit.quotes(include_protected=True,
                                  include_promo=True)) == 8


# --------------------------------------------------------------------- audit

def test_a_table_that_matches_is_reported_as_matching():
    accountstore.record_entries(standard(8, top=POWER_MULT[3]))
    s = payoutaudit.summary()
    assert s["verdict"] == "the priced table matches what was offered"
    assert s["ev_points"] == pytest.approx(0.0)
    assert s["exact_share"] == 1.0


def test_an_optimistic_table_is_named_optimistic_and_priced():
    """Half the entries at 6.0 and half at 5.0 is a 4.17-point overstatement.

    mean(M_obs/M_model) = mean(1.0, 0.8333) = 0.9167, so EV computed at the
    model's break-even probability is 8.33 points high.
    """
    accountstore.record_entries(standard(5, top=6.0)
                                + standard(5, top=5.0)[:0])
    accountstore.record_entries(
        [entry(f"lo-{i}", 3, [[5.0], [0, 0, 0], [0, 0, 0]]) for i in range(5)])
    s = payoutaudit.summary()
    assert s["verdict"] == "the priced table is OPTIMISTIC"
    assert s["ev_points"] == pytest.approx(1 - (1.0 + 5 / 6) / 2, abs=1e-9)
    assert s["exact_share"] == pytest.approx(0.5)
    assert s["worst_size"] == 3


def test_a_conservative_table_is_not_called_optimistic():
    accountstore.record_entries(
        [entry(f"hi-{i}", 3, [[7.0], [0, 0, 0], [0, 0, 0]]) for i in range(6)])
    s = payoutaudit.summary()
    assert s["verdict"] == "the priced table is conservative"
    assert s["ev_points"] < 0


def test_ev_points_is_the_error_in_ev_not_in_the_multiplier():
    """The claim the docstring makes, checked arithmetically.

    An entry priced at M_model but paying M_obs, bet at the probability the
    model calls break-even (p = 1/M_model), really returns M_obs/M_model - 1.
    """
    accountstore.record_entries(
        [entry(f"e-{i}", 3, [[3.0], [0, 0, 0], [0, 0, 0]]) for i in range(6)])
    row = payoutaudit.audit()[0]
    p = 1.0 / POWER_MULT[3]
    true_ev = p * 3.0 - 1
    assert row["ev_points"] == pytest.approx(0 - true_ev)


def test_thin_sizes_are_reported_but_not_trusted():
    """Kept, so the split does not imply those sizes were never played."""
    accountstore.record_entries(standard(8, size=3, top=6.0)
                                + standard(2, size=2, top=1.0))
    rows = {r["size"]: r for r in payoutaudit.audit()}
    assert rows[2]["thin"] is True and rows[2]["n"] == 2
    assert rows[3]["thin"] is False
    # A 2-pick at 1.0x is catastrophic, and must not drag the headline.
    assert payoutaudit.summary()["ev_points"] == pytest.approx(0.0)
    assert 2 not in payoutaudit.measured_power()


def test_measured_power_uses_the_median_not_the_mean():
    """One heavily-goblin entry must not set the price for every entry."""
    accountstore.record_entries(
        [entry(f"e-{i}", 3, [[6.0], [0, 0, 0], [0, 0, 0]]) for i in range(6)]
        + [entry("outlier", 3, [[1.0], [0, 0, 0], [0, 0, 0]])])
    assert payoutaudit.measured_power()[3] == 6.0


def test_audit_says_nothing_when_there_is_nothing_to_say():
    s = payoutaudit.summary()
    assert s["n"] == 0
    assert "not enough entries" in s["verdict"]


# ----------------------------------------------------------------- demotions

def test_a_push_walks_the_entry_down_the_ladder():
    """The case a refund-shaped model gets wrong.

    Nothing LOST -- is_perfect_lineup stays true -- but a tied leg is removed
    and the entry re-prices as the smaller one. The money not received is the
    finding.
    """
    accountstore.record_entries([
        entry("push", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]],
              result="won", bet=1000, won=3000, perfect=True)])
    d = payoutaudit.demotions()
    assert len(d) == 1
    assert d[0]["quoted"] == 6.0 and d[0]["paid"] == 3.0
    assert d[0]["rung"] == 1 and d[0]["legs_removed"] == 1
    assert d[0]["cost_cents"] == 3000


def test_a_clean_win_is_not_a_demotion():
    accountstore.record_entries([
        entry("clean", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]],
              result="won", bet=1000, won=6000, perfect=True)])
    assert payoutaudit.demotions() == []


def test_a_loss_is_not_a_demotion():
    """A lost leg is a lost bet, not a push. Only perfect lineups qualify."""
    accountstore.record_entries([
        entry("lost", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]],
              result="lost", bet=1000, won=0, perfect=False)])
    assert payoutaudit.demotions() == []


def test_demotions_include_protected_entries():
    """Excluded from the payout AVERAGE, but a push on one still cost money."""
    accountstore.record_entries([
        entry("p", 3, [[4.0, 1.0, 0.0], [3.25, 0, 0], [1.5, 0, 0]],
              result="won", bet=2000, won=6500, perfect=True, protection=True)])
    d = payoutaudit.demotions()
    assert len(d) == 1 and d[0]["rung"] == 1
    assert d[0]["cost_cents"] == 1500


def test_a_paid_amount_on_no_rung_still_reports_the_cost():
    """A cash-out pays an arbitrary amount. Unattributable, not undetectable."""
    accountstore.record_entries([
        entry("co", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]],
              result="cashed_out", bet=1000, won=1190, perfect=True)])
    d = payoutaudit.demotions()
    assert len(d) == 1
    assert d[0]["rung"] is None
    assert d[0]["cost_cents"] == 4810


def test_stats_totals_the_demotion_cost():
    accountstore.record_entries([
        entry("a", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]],
              result="won", bet=1000, won=3000, perfect=True),
        entry("b", 2, [[3.0], [1.5, 0, 0]],
              result="won", bet=1000, won=1500, perfect=True)])
    s = payoutaudit.stats()
    assert len(s["demotions"]) == 2
    assert s["demotion_cost_cents"] == 3000 + 1500
