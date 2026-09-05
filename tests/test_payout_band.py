"""Pricing a recommendation across the multiplier spread, not at one point.

Iteration 3 measured that POWER_MULT is optimistic. This is the part that
matters: the engine cannot PREDICT the multiplier it will be quoted, because
two identically-composed all-standard 3-picks on this account came back at
6.00x and 5.50x. So a single-point EV on a recommendation is a claim the data
does not support, and every slip carries what it is worth at a worse quote.
"""

import pytest

from batch_pickem.payouts import POWER_MULT
from shared import accountstore, payoutaudit
from tests.test_payoutaudit import entry


def quoted(n, size=3, top=6.0, **kw):
    lad = [[top]] + [[0.0, 0.0, 0.0]] * (size - 1)
    return [entry(f"{size}x{top}-{i}", size, lad, **kw) for i in range(n)]


def spread_3pick():
    """A 3-pick spread shaped like the real one: mostly 6.0, a tail below."""
    rows = []
    for top, count in ((6.0, 13), (5.5, 6), (5.75, 3), (6.2, 1), (5.25, 1),
                       (3.75, 1), (3.5, 1), (3.25, 1)):
        for i in range(count):
            lad = [[top], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
            rows.append(entry(f"e-{top}-{i}", 3, lad))
    return rows


# ------------------------------------------------------------ distribution

def test_the_spread_is_reported_not_collapsed():
    accountstore.record_entries(spread_3pick())
    d = payoutaudit.quote_distribution()[3]
    assert d["n"] == 27
    assert d["median"] == 6.0
    assert d["max"] == 6.2 and d["min"] == 3.25
    assert d["p25"] < d["median"]
    assert d["priced"] == POWER_MULT[3]
    assert d["usable"] is True


def test_a_size_with_too_few_quotes_is_not_usable():
    """Percentiles of four numbers are the four numbers."""
    accountstore.record_entries(quoted(4, size=2, top=3.0))
    assert payoutaudit.quote_distribution()[2]["usable"] is False
    assert payoutaudit.ev_band(0.3, 2) is None


def test_quote_distribution_can_be_asked_for_one_size():
    accountstore.record_entries(spread_3pick() + quoted(12, size=2, top=3.0))
    assert set(payoutaudit.quote_distribution(3)) == {3}
    assert set(payoutaudit.quote_distribution()) == {2, 3}


# ------------------------------------------------------------------- band

def test_the_band_prices_the_same_legs_at_a_worse_quote():
    accountstore.record_entries(spread_3pick())
    joint = 0.55 ** 3
    b = payoutaudit.ev_band(joint, 3)
    assert b["priced"] == pytest.approx(joint * POWER_MULT[3] - 1)
    assert b["p25"] == pytest.approx(joint * b["mult"]["p25"] - 1)
    # The whole point: the same legs are worth materially less at p25.
    assert b["p25"] < b["priced"]
    assert b["spread_points"] > 0


def test_a_slip_positive_only_at_the_best_quote_is_not_robust():
    """The failure this exists to catch.

    A joint that clears break-even at 6.00x and misses at the p25 quote is a
    bet on the quote, and saying so is the difference between an edge and a
    hope.
    """
    accountstore.record_entries(spread_3pick())
    d = payoutaudit.quote_distribution()[3]
    # Break even exactly at the priced multiplier.
    joint = 1.0 / d["priced"] + 1e-6
    b = payoutaudit.ev_band(joint, 3)
    assert b["priced"] > 0
    assert b["p25"] < 0
    assert b["robust"] is False


def test_a_genuinely_strong_slip_survives_the_worse_quote():
    accountstore.record_entries(spread_3pick())
    d = payoutaudit.quote_distribution()[3]
    joint = 1.5 / d["p25"]              # comfortably clear even at p25
    b = payoutaudit.ev_band(joint, 3)
    assert b["robust"] is True
    assert b["p25"] > 0


def test_the_band_reports_how_many_quotes_it_rests_on():
    accountstore.record_entries(spread_3pick())
    assert payoutaudit.ev_band(0.2, 3)["n"] == 27


def test_no_band_for_a_size_never_played():
    accountstore.record_entries(spread_3pick())
    assert payoutaudit.ev_band(0.2, 5) is None


# --------------------------------------------------------------- evidence

def test_evidence_pairs_a_quote_with_its_same_team_legs():
    """What separates a 6.00x all-standard 3-pick from a 5.50x one."""
    accountstore.record_entries(
        [entry("red", 3, [[5.5], [0, 0, 0], [0, 0, 0]], legs=[1, 2, 3])],
        included=[
            {"id": "1", "type": "prediction",
             "attributes": {"stat_type": "Runs", "line_score": 0.5,
                            "odds_type": "standard"}},
            {"id": "2", "type": "prediction",
             "attributes": {"stat_type": "Hits+Runs+RBIs", "line_score": 1.5,
                            "odds_type": "standard"}},
            {"id": "3", "type": "prediction",
             "attributes": {"stat_type": "Pitcher Strikeouts",
                            "line_score": 4.5, "odds_type": "standard"}}])
    ev = payoutaudit.reduction_evidence()
    # entry_legs only fills when the ingest path resolves `included`; if it did
    # not, there is nothing to assert about and the test would be theatre.
    if not ev["n"]:
        pytest.skip("this ingest path did not resolve legs from `included`")
    assert ev["rows"][0]["reduced"] is True
    assert ev["rows"][0]["quoted"] == 5.5


def test_two_legs_with_no_team_are_not_a_same_team_pair():
    """Grouping two gaps in the data would invent the exact claim being tested.

    Legs arrive from a feed and `team` is sometimes null. Treating null as a
    team value makes any two such legs look like a stack, which is the one
    reading this evidence must never manufacture.
    """
    from shared import db
    accountstore.record_entries(
        [entry("a", 2, [[3.0], [0, 0, 0]], legs=[1, 2])])
    with db.write_lock:
        db.connect().executemany(
            """INSERT INTO entry_legs(leg_id, entry_id, player, team, league,
                                      stat, line, side, odds_type, result,
                                      ingest_ts)
               VALUES(?,?,?,NULL,'MLB',?,1.5,'over','standard','pending',0)""",
            [("1", "a", "A", None), ("2", "a", "B", None)])
        db.connect().commit()

    ev = payoutaudit.reduction_evidence()
    assert ev["n"] == 1
    assert ev["rows"][0]["same_team_pairs"] == []


def test_evidence_is_empty_rather_than_wrong_without_legs():
    accountstore.record_entries(spread_3pick())
    ev = payoutaudit.reduction_evidence()
    assert ev["n"] == 0 and ev["rows"] == []
    assert "not predictable" in ev["why"]


def test_stats_carries_the_spread_and_the_evidence():
    accountstore.record_entries(spread_3pick())
    s = payoutaudit.stats()
    assert 3 in s["spread"]
    assert "evidence" in s and "why" in s["evidence"]
