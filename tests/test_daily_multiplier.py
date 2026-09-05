"""One payout table for the whole daily report.

The report builds Plays in three sections and then ranks them against each
other in TOP PLAYS by EV (`_dedupe_plays`, sorted on `_risk_score`). That
ranking is only meaningful if every section prices the same entry shape with
the same multiplier.

Two of them did. `corr_bets.recommend` reads DEFAULT_PAYOUTS.power[3] and
`section_promos` calls entry_multiplier(3, 0) -- both 6.0, measured off a
captured wager (payouts.py: wager 1749645064, 3-pick $20 -> $120).

Section 2 carried a literal 5.0, in `_complete_pair`'s default argument and
again in `_format_fair_pairs_mlb`, plus a header stating "the standard 5x" and
"Breakeven joint = 0.200" as fact. 5.0 is not in payouts.py at all: it is the
pre-correction figure, still visible in the stale half of the
IMPLIED_GOBLIN_PROB derivation comment ("fair 8x, pays 5x").

The absolute error is one unit of joint -- 17 to 25 EV points on a real
3-pick -- but the ranking error is the one that costs something, because a
correlation play and a promo play land in the same list and only one of them
is priced off the measured table.
"""

import pytest

from batch_pickem import daily
from batch_pickem.corr_bets import Leg
from batch_pickem.payouts import DEFAULT_PAYOUTS, entry_multiplier


@pytest.fixture(autouse=True)
def _clear_plays():
    daily._PLAYS.clear()
    yield
    daily._PLAYS.clear()


def _third(player="Third Guy", team="NYY", prob=0.6):
    return Leg(league="MLB", player=player, team=team, stat="Hits", line=0.5,
               side="over", prob=prob, n_books=3, opp="BOS")


class TestSectionTwoUsesThePricedTable:
    def test_complete_pair_prices_at_the_shared_multiplier(self):
        """The default argument that made Section 2 its own payout table."""
        pair_joint, third_p = 0.30, 0.60
        got = daily._complete_pair(
            "corr-MLB", pair_joint, 50, ["leg a", "leg b"],
            ["Player A", "Player B"], "CHC", [_third(prob=third_p)], None)
        assert got is not None
        ev, j3, _app = got
        assert j3 == pytest.approx(pair_joint * third_p)
        assert ev == pytest.approx(entry_multiplier(3, 0) * j3 - 1.0)

    def test_the_play_it_records_carries_that_ev(self):
        """_PLAYS is what TOP PLAYS ranks, so the stored EV is the one that
        decides whether this entry outranks a promo built at 6.0x."""
        daily._complete_pair(
            "corr-MLB", 0.30, 50, ["leg a", "leg b"],
            ["Player A", "Player B"], "CHC", [_third(prob=0.60)], None)
        assert len(daily._PLAYS) == 1
        p = daily._PLAYS[0]
        assert p.n_legs == 3
        assert p.ev == pytest.approx(entry_multiplier(3, 0) * 0.30 * 0.60 - 1.0)
        # Breakeven is the multiplier the app must display: independent of
        # which multiplier we priced with, and the number the user acts on.
        assert p.breakeven == pytest.approx(1.0 / (0.30 * 0.60))

    def test_no_section_invents_a_multiplier_of_its_own(self):
        """Every 3-pick multiplier in the report resolves to POWER_MULT[3].

        Stated as a property rather than a number so correcting the payout
        table again moves all three sections at once -- which is the whole
        point of there being a table.
        """
        assert entry_multiplier(3, 0) == DEFAULT_PAYOUTS.power[3]
        got = daily._complete_pair(
            "corr-MLB", 0.25, 50, ["a", "b"], ["A", "B"], "CHC",
            [_third(prob=0.5)], None)
        assert got[0] == pytest.approx(DEFAULT_PAYOUTS.power[3] * 0.125 - 1.0)


class TestTheHeaderMatchesTheArithmetic:
    """The prose is what a reader acts on when they do not re-derive the EV.

    It asserted "the standard 5x" and "Breakeven joint = 0.200" -- a claim
    about what PrizePicks pays, contradicting the module that measured it.
    """

    def _header(self):
        return daily._format_fair_pairs_mlb([], top=5, book_legs=[])

    def test_it_names_the_priced_multiplier(self):
        mult = entry_multiplier(3, 0)
        assert f"{mult:g}x" in self._header()

    def test_it_states_the_breakeven_joint_that_multiplier_implies(self):
        text = self._header()
        assert f"{1.0 / entry_multiplier(3, 0):.3f}" in text

    def test_it_does_not_still_claim_5x(self):
        assert "5x" not in self._header()
