"""Reading the payout PrizePicks actually quoted, instead of assuming it.

Every EV in this system is a probability times a payout, and the payout came
from a hardcoded table that has been wrong before -- 6.0x for a 3-pick while the
app quoted 5.5x, overstating every three-leg EV by 9%.

It never had to be guessed. `entries.payout_ladder` is the real ladder for a real
entry and the account batch (prediction/pp_account.py) had stored 480 of them unread. Measured 2026-10-06:

    2-leg   modal 3.0x  (53 of 129)   priced 3.0    +0%
    3-leg   modal 5.5x  (36 of 108)   priced 6.0    +8%

So the assumed 6.0 is not even the modal payout, and 2-leg -- where the table
happens to be right -- is the proof that the comparison is meaningful rather
than an artifact of reading the field wrong.
"""

import json

import pytest

from run.real_odds import observed, top_multiple


class TestReadingTheLadder:
    """The stored shape is inconsistent across captures, so the parse is the
    part that can silently produce a plausible wrong number."""

    def test_the_all_correct_rung_is_element_zero(self):
        lad = [[5.5], [2.7, 0.0, 0.0], [1.3, 0.0, 0.0]]
        assert top_multiple(json.dumps(lad)) == 5.5

    def test_an_int_rung_reads_the_same_as_a_float(self):
        """The same ladder is captured as 6 and as 6.0 on different days --
        grouping them separately would split one real payout into two."""
        assert top_multiple(json.dumps([[6], [3, 0, 0], [1.5, 0, 0]])) == 6.0
        assert top_multiple(json.dumps([[6.0], [3.0, 0.0, 0.0]])) == 6.0

    def test_a_bare_number_rung_is_handled(self):
        assert top_multiple(json.dumps([12.0, 3.6, 2.9])) == 12.0

    def test_a_flex_ladder_takes_the_top_and_not_the_consolation(self):
        """A 4-leg flex pays 12x for all four and 1.5x for three. Taking the
        wrong element would understate the payout by eight times."""
        lad = [[12.0, 1.5, 0.0], [3.6, 1.25, 0.0], [2.9, 0.0, 0.0]]
        assert top_multiple(json.dumps(lad)) == 12.0

    @pytest.mark.parametrize("junk", [
        None, "", "not json", "[]", "{}", json.dumps([]),
        json.dumps(["0", "1", "2"]),   # what `pickem` rows actually store
        json.dumps([[0]]),             # a rung of zero is not a payout
        json.dumps([[1.0]]),           # nor is a stake returned
    ])
    def test_junk_is_refused_rather_than_averaged_in(self, junk):
        """`pickem` entries store '0','1','2' in this column -- a capture bug,
        not a payout. Coercing those to numbers would drag the observed table
        toward zero and make the priced one look generous."""
        assert top_multiple(junk) is None


class TestTheObservedTable:
    def _entry(self, mode, legs, ladder):
        from shared import db

        with db.write_lock:
            db.connect().execute(
                "INSERT INTO entries(entry_id, game_mode, parlay_count, "
                "payout_ladder, amount_bet_cents, ingest_ts) "
                "VALUES(?,?,?,?,?,?)",
                (f"e{id(ladder)}{legs}{mode}", mode, legs,
                 json.dumps(ladder), 100, 0.0))
            db.connect().commit()

    def test_it_counts_each_real_multiple(self):
        from shared import accountstore  # noqa: F401

        self._entry("prizepools", 3, [[5.5], [2.7, 0.0]])
        self._entry("prizepools", 3, [[5.5], [2.7, 0.0]])
        self._entry("prizepools", 3, [[6.0], [3.0, 0.0]])

        counts = observed()[("prizepools", 3)]

        assert counts[5.5] == 2
        assert counts[6.0] == 1

    def test_modes_are_kept_apart(self):
        """prizepools and power plays are different products with different
        ladders. Pooling them would invent an average payout nobody is offered.
        """
        from shared import accountstore  # noqa: F401

        self._entry("prizepools", 2, [[3.0]])
        self._entry("pickem", 2, [[2.0]])

        obs = observed()

        assert ("prizepools", 2) in obs
        assert obs[("prizepools", 2)][3.0] == 1
        assert obs.get(("pickem", 2), {}).get(3.0, 0) == 0
