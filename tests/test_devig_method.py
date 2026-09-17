"""What the devig method choice costs, and where.

fairvalue uses multiplicative normalisation. That is a modelling decision, it
was never checked, and every probability the engine bets on passes through it.

Measured across the 22,202 two-sided quotes in the archive, swapping it for the
power method moves the fair probability by 0.0029 at p~0.5 and 0.0322 at p~0.1.
So it barely matters where the engine bets and shifts a 10% line by nearly a
third of its own value -- an independent argument for the standard-tier
restriction, unrelated to hit rates or payouts.

These tests pin the shape of that finding rather than the exact numbers, since
the numbers move as the archive grows.
"""

import pytest

from research import fairvalue as F


def dec(p, over=0.07):
    """A two-sided quote whose multiplicative fair probability is ~p.

    Valid only while both implied odds stay above 1.0, which bounds p to
    roughly (over/(1+over), 1 - over/(1+over)) -- about 0.065 to 0.935 at a 7%
    overround. Outside that a "quote" would imply a decimal price below evens
    on both sides, which no book offers.
    """
    ra, rb = p * (1 + over), (1 - p) * (1 + over)
    assert ra < 1.0 and rb < 1.0, (
        f"p={p} with overround {over} implies decimal odds below 1.0")
    return 1.0 / ra, 1.0 / rb


# ------------------------------------------------------------ the two methods

def test_the_methods_agree_at_even_money():
    """At 50/50 there is nothing for them to disagree about."""
    a, b = dec(0.5)
    pm, _, _ = F.devig_decimal(a, b)
    pp = F.devig_power(a, b)
    assert pm == pytest.approx(0.5, abs=1e-9)
    assert abs(pm - pp) < 0.001


def test_they_diverge_on_a_longshot():
    a, b = dec(0.10)
    pm, _, _ = F.devig_decimal(a, b)
    pp = F.devig_power(a, b)
    assert abs(pm - pp) > abs(
        F.devig_decimal(*dec(0.5))[0] - F.devig_power(*dec(0.5)))


def test_power_removes_more_vig_from_the_longshot():
    """The standard objection to multiplicative, stated as a test."""
    a, b = dec(0.10)
    pm, _, _ = F.devig_decimal(a, b)
    pp = F.devig_power(a, b)
    assert pp < pm


def test_both_methods_return_a_probability():
    for p in (0.1, 0.2, 0.5, 0.8, 0.9):
        a, b = dec(p)
        pm, _, _ = F.devig_decimal(a, b)
        assert 0.0 < F.devig_power(a, b) < 1.0
        assert 0.0 < pm < 1.0


def test_a_zero_vig_market_is_unchanged_by_either():
    a, b = dec(0.30, over=0.0)
    pm, _, _ = F.devig_decimal(a, b)
    assert pm == pytest.approx(0.30, abs=1e-6)
    assert F.devig_power(a, b) == pytest.approx(0.30, abs=1e-3)


def test_invalid_odds_are_refused_by_both():
    for fn in (lambda: F.devig_decimal(1.0, 2.0),
               lambda: F.devig_power(1.0, 2.0)):
        with pytest.raises(ValueError):
            fn()


# --------------------------------------------------------- the sensitivity

def test_sensitivity_rises_away_from_even_money():
    """The shape IS the finding: small at 0.5, large at 0.1."""
    quotes = ([dec(0.5)] * 60 + [dec(0.3)] * 60 + [dec(0.1)] * 60)
    rows = {r["band"]: r for r in F.method_sensitivity(quotes)}
    assert rows[0.5]["median_shift"] < rows[0.3]["median_shift"]
    assert rows[0.3]["median_shift"] < rows[0.1]["median_shift"]


def test_the_shift_at_even_money_is_negligible():
    """Where the engine bets, the method choice is worth well under a point."""
    rows = {r["band"]: r for r in F.method_sensitivity([dec(0.5)] * 40)}
    assert rows[0.5]["median_shift"] < 0.005


def test_the_shift_on_a_longshot_is_not_negligible():
    rows = {r["band"]: r for r in F.method_sensitivity([dec(0.1)] * 40)}
    assert rows[0.1]["median_shift"] > 0.02


def test_sensitivity_reports_its_sample():
    rows = F.method_sensitivity([dec(0.5)] * 7)
    assert rows[0]["n"] == 7


def test_a_broken_quote_is_skipped_not_fatal():
    quotes = [dec(0.5), (1.0, 2.0), (0.0, 0.0), dec(0.5)]
    rows = F.method_sensitivity(quotes)
    assert sum(r["n"] for r in rows) == 2


def test_an_absurd_overround_is_excluded():
    """A 60% book margin is a broken feed, not a priced opinion."""
    assert F.method_sensitivity([(1.2, 1.2)]) == []


def test_the_docstring_carries_the_measurement():
    """The number belongs where the decision is made."""
    doc = F.devig_decimal.__doc__
    assert "0.0029" in doc and "0.0322" in doc
    assert "standard tier sits here" in doc
