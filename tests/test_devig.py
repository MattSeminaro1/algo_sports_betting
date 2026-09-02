"""Devigging: turning two American prices into a fair probability.

This is the first step of every book-derived number in the system, so an error
here is invisible and everywhere at once.
"""

import pytest

from shared.devig import (american_to_decimal, american_to_prob,
                          devig_two_way, no_vig_fair_odds)


class TestAmericanConversion:
    @pytest.mark.parametrize("american,expected", [
        (100, 0.50),      # even money
        (-110, 0.5238),   # the standard -110 juice
        (-200, 0.6667),
        (200, 0.3333),
        (-500, 0.8333),
    ])
    def test_implied_probability(self, american, expected):
        assert american_to_prob(american) == pytest.approx(expected, abs=1e-4)

    @pytest.mark.parametrize("american,expected", [
        (100, 2.0), (-110, 1.9091), (200, 3.0), (-200, 1.5),
    ])
    def test_decimal_odds(self, american, expected):
        assert american_to_decimal(american) == pytest.approx(expected, abs=1e-4)

    def test_negative_and_positive_of_equal_strength_are_complements(self):
        assert american_to_prob(-150) + american_to_prob(150) == \
            pytest.approx(1.0, abs=1e-9)


class TestDevig:
    def test_a_symmetric_market_devigs_to_fifty_fifty(self):
        r = devig_two_way(-110, -110)
        assert r.prob_over == pytest.approx(0.5, abs=1e-9)

    def test_devigging_removes_the_overround(self):
        """Raw implied probabilities sum above 1; fair ones sum to exactly 1."""
        raw = american_to_prob(-110) + american_to_prob(-110)
        assert raw > 1.0
        r = devig_two_way(-110, -110)
        assert r.prob_over + (1 - r.prob_over) == pytest.approx(1.0)

    def test_the_favoured_side_keeps_the_higher_probability(self):
        r = devig_two_way(-200, +170)
        assert r.prob_over > 0.5

    def test_fair_probability_sits_below_the_raw_implied(self):
        """Vig inflates both sides, so removing it must lower the favourite."""
        r = devig_two_way(-200, +170)
        assert r.prob_over < american_to_prob(-200)

    def test_the_result_is_always_a_probability(self):
        for over, under in [(-110, -110), (-2000, 1200), (150, -180),
                            (-105, -115), (100, -120)]:
            p = devig_two_way(over, under).prob_over
            assert 0.0 < p < 1.0

    def test_no_vig_fair_odds_returns_DECIMAL_odds_not_american(self):
        """Named `odds`, and they are decimal -- 1/p, not an American price.

        Pinned because the two are silently interchangeable at a call site:
        both are floats, and passing 1.84 to a function expecting American
        gives a plausible-looking 98% instead of 54%.
        """
        over, under = no_vig_fair_odds(-130, 110)
        r = devig_two_way(-130, 110)
        assert 1.0 / over == pytest.approx(r.prob_over, abs=1e-9)
        assert 1.0 / under == pytest.approx(r.prob_under, abs=1e-9)
        # Both above 1.0, which is what makes them decimal odds.
        assert over > 1.0 and under > 1.0

    def test_fair_odds_carry_no_overround(self):
        over, under = no_vig_fair_odds(-130, 110)
        assert 1.0 / over + 1.0 / under == pytest.approx(1.0, abs=1e-9)


class TestDevigMethods:
    def test_methods_agree_on_a_symmetric_market(self):
        """No asymmetry to distribute, so every method must give 0.5."""
        for m in ("multiplicative", "power"):
            assert devig_two_way(-110, -110, m).prob_over == \
                pytest.approx(0.5, abs=1e-6)

    def test_methods_differ_on_a_lopsided_market(self):
        """Where they disagree is exactly where the favourite-longshot bias
        lives, which is why the method is a parameter rather than a constant."""
        mult = devig_two_way(-500, 350, "multiplicative").prob_over
        powr = devig_two_way(-500, 350, "power").prob_over
        assert mult != pytest.approx(powr, abs=1e-6)
        assert 0.0 < powr < 1.0
