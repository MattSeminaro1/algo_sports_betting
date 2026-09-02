"""Push handling: the third outcome that changes the payout table.

Characterisation tests. They pin what the code does TODAY, so an unattended
patch that changes an answer has to change a test too -- which is the point.
Several assertions come straight from numbers `pushes.py` states in its own
docstring; if the code drifts from its documentation, one of them is wrong and
the test says so rather than letting both quietly diverge.
"""

import pytest

from batch_pickem.pushes import (LegProbs, entry_ev,
                                 entry_multiplier_after_pushes,
                                 exact_side_prob, from_book_probability,
                                 grade_entry, integer_valued, is_pushable,
                                 outcome)


class TestPushable:
    def test_whole_number_line_on_integer_stat_can_push(self):
        assert is_pushable(4.0, "Pitcher Strikeouts")

    def test_half_point_line_can_never_push(self):
        assert not is_pushable(4.5, "Pitcher Strikeouts")
        assert not is_pushable(0.5, "Hits")

    @pytest.mark.parametrize("stat", ["Hits", "Runs", "Pitcher Strikeouts",
                                      "Total Bases", "Points"])
    def test_counting_stats_are_integer_valued(self, stat):
        assert integer_valued(stat)

    @pytest.mark.parametrize("stat", ["Hitter Fantasy Score",
                                      "Pitcher Fantasy Score"])
    def test_fantasy_scores_are_not_integer_valued(self, stat):
        assert not integer_valued(stat)

    @pytest.mark.parametrize("line", [6.0, 6.5, 20.0, 20.5])
    def test_a_fractional_stat_is_pushable_at_EVERY_line(self, line):
        """The half-point line offers no protection here, which is the
        counter-intuitive half of this module.

        A fractional stat can land exactly on a half-point: a single plus an
        RBI is 3.0 + 3.5 = 6.5. Brooks Lee did it in 7 of 127 games, and
        treating 6.5 as unpushable graded all 7 as losses."""
        assert is_pushable(line, "Hitter Fantasy Score")

    def test_an_unknown_stat_falls_back_to_the_integer_rule(self):
        """The safe default for the stats that dominate the board."""
        assert is_pushable(4.0, "")
        assert not is_pushable(4.5, "")


class TestOutcome:
    def test_exact_landing_on_a_whole_line_is_a_push_either_side(self):
        # The bug this module exists for: 4 strikeouts on a 4.0 line failed
        # BOTH `v > line` and `v < line`, and was graded a loss on either side.
        assert outcome(4, 4.0, "over", "Pitcher Strikeouts") == "push"
        assert outcome(4, 4.0, "under", "Pitcher Strikeouts") == "push"

    def test_over_and_under_grade_normally_away_from_the_line(self):
        assert outcome(5, 4.0, "over", "Pitcher Strikeouts") == "win"
        assert outcome(3, 4.0, "over", "Pitcher Strikeouts") == "loss"
        assert outcome(3, 4.0, "under", "Pitcher Strikeouts") == "win"
        assert outcome(5, 4.0, "under", "Pitcher Strikeouts") == "loss"

    def test_half_point_line_never_pushes(self):
        for v in (4, 5):
            assert outcome(v, 4.5, "over", "Pitcher Strikeouts") in ("win", "loss")


class TestDemotion:
    """A push DEMOTES the entry rather than protecting it."""

    def test_three_pick_with_one_push_pays_the_two_pick_multiplier(self):
        assert entry_multiplier_after_pushes(3, 1) == pytest.approx(
            entry_multiplier_after_pushes(2, 0))

    def test_no_pushes_leaves_the_multiplier_alone(self):
        assert entry_multiplier_after_pushes(3, 0) > \
               entry_multiplier_after_pushes(3, 1)

    def test_falling_below_the_minimum_entry_size_pays_1_5x_not_a_refund(self):
        """Corrected from captured wagers: a sub-minimum entry pays 1.5x.

        The module docstring said "refunds" until this test was written. The
        difference is not cosmetic -- a refund is EV-neutral on the voided
        stake, 1.5x is a small win, and pricing one as the other misvalues
        every pushable entry."""
        assert entry_multiplier_after_pushes(2, 1) == pytest.approx(1.5)

    def test_the_full_demotion_ladder(self):
        """Pins the table itself. A silent edit here re-prices every entry."""
        assert entry_multiplier_after_pushes(2, 0) == pytest.approx(3.0)
        assert entry_multiplier_after_pushes(3, 0) == pytest.approx(6.0)
        assert entry_multiplier_after_pushes(4, 0) == pytest.approx(10.0)
        assert entry_multiplier_after_pushes(5, 0) == pytest.approx(20.0)
        # Each push steps exactly one rung down the same ladder.
        assert entry_multiplier_after_pushes(5, 1) == pytest.approx(10.0)
        assert entry_multiplier_after_pushes(5, 2) == pytest.approx(6.0)
        assert entry_multiplier_after_pushes(5, 3) == pytest.approx(3.0)
        assert entry_multiplier_after_pushes(5, 4) == pytest.approx(1.5)


class TestEntryEV:
    def test_a_push_lowers_ev_versus_the_same_edge_with_no_push(self):
        """The direction that costs money.

        Pricing a pushable entry as though it always pays the full multiplier
        OVERSTATES it. Same conditional win rate, one with a push rate: the
        pushable version must be worth less.
        """
        clean = [LegProbs(0.57, 0.0, 0.43)] * 3
        pushy = [from_book_probability(0.57, 0.15)] * 3
        assert entry_ev(pushy)["ev"] < entry_ev(clean)["ev"]

    def test_a_high_push_rate_can_flip_a_winning_entry_negative(self):
        """The direction that costs money, at the rate where it bites.

        57% legs are +11.1% with no push and go negative around a 30% push
        rate -- which the board reaches: measured push rates on whole-number
        legs ran to a 50% maximum."""
        assert entry_ev([from_book_probability(0.57, 0.0)] * 3)["ev"] > 0
        assert entry_ev([from_book_probability(0.57, 0.30)] * 3)["ev"] < 0

    def test_push_any_is_a_probability(self):
        """It was not. `push_any` summed P(subset pushes) over every subset
        with no factor for the others NOT pushing, giving (1+q)^n - 1 -- which
        reported 119.7% at a 30% push rate, rendered on the slip page as
        "P(any push)"."""
        for rate in (0.05, 0.15, 0.30, 0.50):
            got = entry_ev([from_book_probability(0.57, rate)] * 3)["push_any"]
            assert 0.0 <= got <= 1.0
            assert got == pytest.approx(1.0 - (1.0 - rate) ** 3)

    def test_no_push_rate_means_no_push(self):
        assert entry_ev([LegProbs(0.57, 0.0, 0.43)] * 3)["push_any"] == \
               pytest.approx(0.0)

    def test_push_any_rises_with_the_push_rate(self):
        low = entry_ev([from_book_probability(0.57, 0.05)] * 3)
        high = entry_ev([from_book_probability(0.57, 0.30)] * 3)
        assert 0.0 < low["push_any"] < high["push_any"] < 1.0

    def test_breakeven_win_rate_rises_with_the_push_rate(self):
        """Pins the table in the module docstring, which was stale: those
        figures were computed against the old 5.5x payout and never revised
        when it became 6.0x."""
        def breakeven(push):
            lo, hi = 0.40, 0.80
            for _ in range(60):
                mid = (lo + hi) / 2
                if entry_ev([from_book_probability(mid, push)] * 3)["ev"] < 0:
                    lo = mid
                else:
                    hi = mid
            return (lo + hi) / 2

        b0, b10, b20, b30 = (breakeven(p) for p in (0.0, 0.10, 0.20, 0.30))
        assert b0 < b10 < b20 < b30
        assert b0 == pytest.approx(0.5503, abs=0.0005)
        assert b10 == pytest.approx(0.5559, abs=0.0005)
        assert b20 == pytest.approx(0.5624, abs=0.0005)
        assert b30 == pytest.approx(0.5701, abs=0.0005)


class TestExactSideProb:
    def test_same_line_over_is_the_book_probability(self):
        assert exact_side_prob(1.5, "over", 1.5, 0.55, "Hits") == \
               pytest.approx(0.55)

    def test_same_line_under_is_the_complement(self):
        assert exact_side_prob(1.5, "under", 1.5, 0.55, "Hits") == \
               pytest.approx(0.45)

    def test_a_line_no_rung_can_reach_returns_none_not_a_guess(self):
        """None rather than an interpolation is the whole contract: a made-up
        point estimate between rungs is indistinguishable from a real one."""
        assert exact_side_prob(7.5, "over", 1.5, 0.55, "Hits") is None

    def test_p_over_falls_as_the_line_rises(self):
        a = exact_side_prob(0.5, "over", 0.5, 0.60, "Hits")
        b = exact_side_prob(1.5, "over", 1.5, 0.40, "Hits")
        assert a > b


class TestGradeEntry:
    def test_all_hits_pays_out(self):
        assert grade_entry(["win", "win", "win"])["profit"] > 0

    def test_one_miss_loses_the_stake(self):
        r = grade_entry(["win", "win", "loss"], stake=20.0)
        assert r["profit"] == pytest.approx(-20.0)

    def test_a_push_demotes_rather_than_voiding_the_entry(self):
        """Two winners and a push is a paid 2-pick, not a loss and not a
        full-price 3-pick."""
        r = grade_entry(["win", "win", "push"], stake=20.0)
        assert r["profit"] > 0
        assert r["payout"] < grade_entry(["win", "win", "win"],
                                         stake=20.0)["payout"]

    def test_pushing_below_the_minimum_size_pays_1_5x(self):
        r = grade_entry(["win", "push"], stake=20.0)
        assert r["multiplier"] == pytest.approx(1.5)
        assert r["payout"] == pytest.approx(30.0)
        assert r["profit"] == pytest.approx(10.0)

    def test_a_loss_beats_a_push_to_the_result(self):
        """One miss kills the entry however many others pushed."""
        assert grade_entry(["loss", "push", "push"], stake=20.0)["profit"] \
            == pytest.approx(-20.0)
