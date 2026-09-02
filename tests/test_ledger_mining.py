"""Recovering entries from wagers embedded in the ledger.

/member_transactions carries the whole wager inside each row's `object`, and
it is far more complete than /v1/entries -- 58 distinct wagers against 7 on the
first real run. It also carries both ends of the lifecycle, which is what makes
ORDER matter.
"""

import json

import pytest

import shared.db as db
from shared.accountstore import (mine_wagers_from_ledger, pnl,
                                 record_transactions)


def wager(wid, result, bet=2000, won=0, ladder=None, parlay=3):
    return {"data": {"id": str(wid), "type": "new_wager", "attributes": {
        "amount_bet_cents": bet, "amount_won_cents": won, "result": result,
        "parlay_count": parlay, "sport": "MLB", "game_mode": "prizepools",
        "created_at": "2026-09-01T18:52:56.515-04:00",
        "amount_to_win_cents": 6000,
        "full_payout_multipliers": ladder or [[6.0], [3.0, 0.0, 0.0]]}}}


def txn(tid, kind, cents, when, obj=None):
    a = {"id": tid, "transaction_type": kind, "amount_cents": cents,
         "created_at": when}
    if obj is not None:
        a["object"] = obj
    return {"data": {"id": str(tid), "type": "member_transaction",
                     "attributes": a}}


class TestMining:
    def test_a_wager_is_recovered_from_a_stake_row(self):
        record_transactions([
            txn(1, "entry_placed", -2000, "2026-09-01T18:52:56-04:00",
                wager("W1", "pending"))])
        res = mine_wagers_from_ledger()
        assert res["written"] == 1
        row = db.connect().execute(
            "SELECT * FROM entries WHERE entry_id='W1'").fetchone()
        assert row["result"] == "pending"
        assert row["source"] == "ledger"

    def test_the_settled_copy_wins_over_the_pending_one(self):
        """The reason mining runs oldest-first. A wager appears twice: as
        placed on the stake row, and settled on the return row. Processing in
        arbitrary order would leave entries frozen at 'pending' with a payout
        already recorded against them."""
        record_transactions([
            txn(1, "entry_placed", -2000, "2026-09-01T10:00:00-04:00",
                wager("W1", "pending")),
            txn(2, "entry_won", 6000, "2026-09-01T22:00:00-04:00",
                wager("W1", "won", won=6000)),
        ])
        mine_wagers_from_ledger()
        row = db.connect().execute(
            "SELECT * FROM entries WHERE entry_id='W1'").fetchone()
        assert row["result"] == "won"
        assert row["amount_won_cents"] == 6000
        assert row["settled"] == 1

    def test_rows_without_an_embedded_wager_are_skipped(self):
        record_transactions([
            txn(1, "deposit", 10000, "2026-09-01T10:00:00-04:00"),
            txn(2, "withdrawal", -5000, "2026-09-01T11:00:00-04:00"),
        ])
        assert mine_wagers_from_ledger()["written"] == 0

    def test_the_payout_ladder_is_kept(self):
        """Ground truth for POWER_MULT, which is a constant in this codebase
        and was already wrong once. The real ladders vary per entry."""
        record_transactions([
            txn(1, "entry_placed", -1000, "2026-09-01T10:00:00-04:00",
                wager("W1", "pending",
                      ladder=[[5.5], [2.7, 0.0, 0.0], [1.3, 0.0, 0.0]]))])
        mine_wagers_from_ledger()
        row = db.connect().execute(
            "SELECT payout_ladder FROM entries WHERE entry_id='W1'").fetchone()
        assert json.loads(row["payout_ladder"])[0] == [5.5]

    def test_mining_twice_is_idempotent(self):
        record_transactions([
            txn(1, "entry_placed", -2000, "2026-09-01T10:00:00-04:00",
                wager("W1", "pending"))])
        mine_wagers_from_ledger()
        mine_wagers_from_ledger()
        assert db.connect().execute(
            "SELECT COUNT(*) FROM entries").fetchone()[0] == 1


class TestSettledVocabulary:
    """Results the ledger surfaced that /v1/entries had never shown."""

    @pytest.mark.parametrize("result", ["partial_win", "cashed_out"])
    def test_they_count_as_settled(self, result):
        """Both were treated as OPEN until real data surfaced them: their
        stake sat in "open stake" forever and their outcome never reached the
        ROI."""
        record_transactions([
            txn(1, "entry_won", 3000, "2026-09-01T10:00:00-04:00",
                wager("W1", result, won=3000))])
        mine_wagers_from_ledger()
        row = db.connect().execute(
            "SELECT settled FROM entries WHERE entry_id='W1'").fetchone()
        assert row["settled"] == 1

    def test_their_stake_reaches_the_roi_denominator(self):
        record_transactions([
            txn(1, "entry_won", 3000, "2026-09-01T10:00:00-04:00",
                wager("W1", "partial_win", bet=2000, won=3000))])
        mine_wagers_from_ledger()
        p = pnl()
        assert p["settled_stake_cents"] == 2000
        assert p["open_stake_cents"] == 0
        assert p["returned_cents"] == 3000
