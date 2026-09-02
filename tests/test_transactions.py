"""Transaction classification, against the vocabulary the feed actually uses.

Every type here was read off 185 captured /member_transactions rows. The
previous version guessed at names and got one actively wrong, which is why
these are pinned rather than inferred.
"""

import pytest

from shared.accountstore import (classify, performance, record_transactions,
                                 sign_disagrees, unwrap_transactions)


class TestClassification:
    @pytest.mark.parametrize("t,expected", [
        ("deposit", "deposit"),
        ("withdrawal", "withdrawal"),
        ("entry_placed", "stake"),
        ("entry_unsettled", "stake"),
        ("entry_won", "return"),
        ("entry_refunded", "return"),
        ("cashout", "return"),
    ])
    def test_the_seven_observed_types(self, t, expected):
        assert classify(t) == expected

    def test_cashout_is_a_RETURN_not_a_withdrawal(self):
        """The bug this replaced. "cashout" reads like money leaving, and it is
        the opposite: cashing a BET out early pays into the balance (+1187 on
        the captured row). Counting it as a withdrawal overstates money out and
        hides a betting return."""
        assert classify("cashout") == "return"
        assert classify("cashout") != "withdrawal"

    def test_an_entry_stake_is_not_a_withdrawal(self):
        """Placing a bet moves money inside the account, not out of it.
        Folding stakes into "withdrawn" would make it enormous and wrong."""
        assert classify("entry_placed") == "stake"

    def test_case_and_dashes_are_tolerated(self):
        assert classify("Deposit") == "deposit"
        assert classify("entry-placed") == "stake"

    @pytest.mark.parametrize("t", ["", None, "bonus_credit", "mystery"])
    def test_anything_unknown_is_other_not_a_guess(self, t):
        assert classify(t) == "other"


class TestSignCheck:
    def test_the_observed_signs_agree(self):
        assert not sign_disagrees("deposit", 1000)
        assert not sign_disagrees("withdrawal", -12500)
        assert not sign_disagrees("stake", -1000)
        assert not sign_disagrees("return", 6000)

    def test_a_contradicting_sign_is_reported(self):
        assert sign_disagrees("withdrawal", 12500)
        assert sign_disagrees("deposit", -1000)

    def test_unknown_kinds_and_zeroes_are_not_flagged(self):
        assert not sign_disagrees("other", -5)
        assert not sign_disagrees("deposit", 0)


class TestEnvelope:
    def test_the_member_transactions_shape_is_unwrapped(self):
        """A LIST of {"data": {...}}, not {"data": [...]}. Getting this wrong
        silently dropped every transaction: doc.get() raises on a list, the
        caller swallowed it, and the page said "no transaction history yet"
        while 185 rows sat in the capture."""
        doc = [{"data": {"id": "1", "type": "member_transaction",
                         "attributes": {"transaction_type": "deposit",
                                        "amount_cents": 1000}}},
               {"data": {"id": "2", "type": "member_transaction",
                         "attributes": {"transaction_type": "withdrawal",
                                        "amount_cents": -500}}}]
        rows = unwrap_transactions(doc)
        assert len(rows) == 2
        assert rows[0]["attributes"]["transaction_type"] == "deposit"

    def test_the_ordinary_jsonapi_shape_still_works(self):
        doc = {"data": [{"id": "1", "attributes": {
            "transaction_type": "deposit", "amount_cents": 1000}}]}
        assert len(unwrap_transactions(doc)) == 1

    @pytest.mark.parametrize("junk", [None, [], {}, "nope", [1, 2, 3]])
    def test_junk_yields_nothing_rather_than_raising(self, junk):
        assert unwrap_transactions(junk) == []


def _row(i, t, cents, when):
    return {"data": {"id": str(i), "type": "member_transaction",
                     "attributes": {"id": i, "transaction_type": t,
                                    "amount_cents": cents,
                                    "created_at": when}}}


class TestTotalsUseOnlyMoneyCrossingTheBoundary:
    def test_deposits_and_withdrawals_exclude_bet_flow(self):
        import datetime
        now = datetime.datetime.now().astimezone()
        iso = now.isoformat()
        record_transactions([
            _row(1, "deposit", 10000, iso),
            _row(2, "withdrawal", -12500, iso),
            _row(3, "entry_placed", -2000, iso),
            _row(4, "entry_won", 6000, iso),
            _row(5, "cashout", 1187, iso),
        ])
        p = performance("all")
        assert p["deposits_cents"] == 10000
        assert p["withdrawals_cents"] == 12500      # stored positive
        # The stake and the two returns must not appear in either total.
        assert p["ledger_staked_cents"] == 2000
        assert p["ledger_returned_cents"] == 6000 + 1187
        assert p["net_deposited_cents"] == 10000 - 12500

    def test_amounts_are_stored_positive_with_direction_in_kind(self):
        import datetime
        record_transactions([_row(9, "withdrawal", -12500,
                                  datetime.datetime.now().astimezone().isoformat())])
        p = performance("all")
        assert p["withdrawals_cents"] > 0
