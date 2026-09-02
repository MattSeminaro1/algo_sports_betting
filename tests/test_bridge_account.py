"""The bridge routing account responses into accountstore.

This is what keeps the Performance page current without polling: the app
fetches these itself whenever you open it, and the bridge was already seeing
them and discarding them.

Fixtures are shaped like the real captured payloads (JSON:API), not invented.
"""

import json

import pytest

from prediction.pickem_bridge import PickemBridge, _looks_like_ledger


@pytest.fixture
def bridge():
    # capture=False: no raw-frame file is written for a unit test.
    return PickemBridge(capture=False)


def frame(url, doc):
    return {"kind": "fetch", "url": url, "data": json.dumps(doc)}


USERS_DOC = {"data": {"type": "user", "id": "u1", "attributes": {
    "credit": 41.5, "withdrawable_credit": 41.5, "deposited_amount": 3444.5,
    "amount_won": 2840.67, "number_of_entries": 210, "entries_won": 61,
    # PII the endpoint really returns -- none of it may reach a column.
    "email": "someone@example.com", "first_name": "A", "last_name": "B",
    "date_of_birth": "1990-01-01", "address": "1 Somewhere",
    "phone_number": "+15550000000"}}}

ENTRIES_DOC = {"data": [{"type": "new_wager", "id": "1",
                         "attributes": {"uuid": "TESTENTRY1", "result": "pending",
                                        "amount_bet_cents": 2000,
                                        "amount_won_cents": 0,
                                        "parlay_count": 3,
                                        "created_at": "2026-09-01T13:15:46.958-04:00"}}]}


class TestRouting:
    def test_users_current_becomes_a_balance_snapshot(self, bridge, monkeypatch):
        seen = {}
        monkeypatch.setattr("shared.accountstore.record_account",
                            lambda a, **k: seen.update(a) or True)
        assert bridge._store_account(
            frame("https://api.prizepicks.com/users/current", USERS_DOC)) == 1
        assert seen["deposited_amount"] == 3444.5
        assert bridge.account_rows == 1

    def test_entries_become_entry_rows(self, bridge, monkeypatch):
        got = {}
        monkeypatch.setattr("shared.accountstore.record_entries",
                            lambda rows, **k: got.setdefault("rows", rows) and len(rows))
        n = bridge._store_account(
            frame("https://api.prizepicks.com/v1/entries?per_page=50", ENTRIES_DOC))
        assert n == 1
        assert got["rows"][0]["attributes"]["uuid"] == "TESTENTRY1"

    @pytest.mark.parametrize("url", [
        "https://api.prizepicks.com/transactions",
        "https://api.prizepicks.com/v1/wallet/transactions",
        "https://api.prizepicks.com/payments?page=1",
    ])
    def test_anything_ledger_shaped_is_captured(self, bridge, monkeypatch, url):
        """The transaction endpoint has never been observed. Whatever the
        cashier page calls should land the first time it is opened, without
        anyone having to identify it first."""
        calls = []
        monkeypatch.setattr("shared.accountstore.record_transactions",
                            lambda rows, **k: calls.append(rows) or len(rows))
        doc = {"data": [{"id": "t1", "attributes": {"type": "deposit",
                                                    "amount_cents": 5000,
                                                    "created_at": "2026-09-01T10:00:00-04:00"}}]}
        assert bridge._store_account(frame(url, doc)) == 1
        assert calls


class TestLedgerDetectionByBody:
    """The URL is guessed; the body is evidence.

    Eight guessed endpoint names all missed, so a list whose rows carry a
    direction word AND an amount is treated as transactions whatever the route
    is called.
    """

    @pytest.mark.parametrize("rows", [
        [{"id": "1", "attributes": {"type": "deposit", "amount_cents": 5000}}],
        [{"id": "1", "attributes": {"kind": "withdrawal", "amount": 50.0}}],
        [{"id": "1", "type": "cashout", "attributes": {"amount_cents": 100}}],
        [{"id": "1", "attributes": {"transaction_type": "Deposit",
                                    "amount_cents": 1}}],
    ])
    def test_ledger_shapes_are_recognised(self, rows):
        assert _looks_like_ledger(rows)

    def test_an_entries_list_is_NOT_mistaken_for_a_ledger(self):
        """The trap: entries carry amounts too. They must not be double-stored
        as transactions, which would count every bet as money leaving the
        account on top of the entry row already recording it."""
        assert not _looks_like_ledger(ENTRIES_DOC["data"])

    @pytest.mark.parametrize("rows", [
        [], None, "nope", [{"id": "1"}],
        [{"id": "1", "attributes": {"type": "deposit"}}],       # no amount
        [{"id": "1", "attributes": {"amount_cents": 500}}],     # no direction
        [{"id": "1", "attributes": {"type": "league", "name": "MLB"}}],
    ])
    def test_non_ledger_shapes_are_refused(self, rows):
        assert not _looks_like_ledger(rows)

    def test_an_unguessable_url_still_gets_captured(self, bridge, monkeypatch):
        """The whole point: a route nobody predicted still lands."""
        calls = []
        monkeypatch.setattr("shared.accountstore.record_transactions",
                            lambda rows, **k: calls.append(rows) or len(rows))
        doc = {"data": [{"id": "t1", "attributes": {
            "type": "deposit", "amount_cents": 5000,
            "created_at": "2026-09-01T10:00:00-04:00"}}]}
        assert bridge._store_account(
            frame("https://api.prizepicks.com/v3/account/history", doc)) == 1
        assert calls


class TestItNeverBreaksCapture:
    """A passenger on the capture path. A PrizePicks schema change must not
    take down slip capture, which is what you are watching when it happens."""

    def test_a_non_json_body_is_ignored(self, bridge):
        assert bridge._store_account(
            {"url": "https://api.prizepicks.com/users/current",
             "data": "<html>maintenance</html>"}) == 0

    def test_a_missing_body_is_ignored(self, bridge):
        assert bridge._store_account(
            {"url": "https://api.prizepicks.com/users/current"}) == 0

    def test_an_unexpected_shape_is_ignored(self, bridge):
        assert bridge._store_account(
            frame("https://api.prizepicks.com/users/current",
                  {"data": "not-an-object"})) == 0

    def test_an_empty_attributes_block_writes_nothing(self, bridge):
        assert bridge._store_account(
            frame("https://api.prizepicks.com/users/current",
                  {"data": {"attributes": {}}})) == 0

    def test_an_unrelated_endpoint_is_ignored(self, bridge):
        assert bridge._store_account(
            frame("https://api.prizepicks.com/leagues",
                  {"data": [{"id": "7"}]})) == 0

    def test_a_store_error_is_swallowed(self, bridge, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("database is locked")
        monkeypatch.setattr("shared.accountstore.record_account", boom)
        assert bridge._store_account(
            frame("https://api.prizepicks.com/users/current", USERS_DOC)) == 0


class TestNoPersonalDataIsStored:
    def test_only_money_and_counts_reach_the_columns(self):
        """/users/current carries email, legal name, DOB, address and phone.

        This database is read by a web UI reachable from a phone; storing a
        date of birth behind one bearer token would be a bad trade for data no
        page displays.
        """
        from shared.accountstore import record_account
        import shared.db as db

        attrs = USERS_DOC["data"]["attributes"]
        record_account(attrs)
        row = db.connect().execute(
            "SELECT * FROM account_snapshots ORDER BY ts DESC LIMIT 1").fetchone()
        stored = " ".join(str(v) for v in tuple(row)).lower()
        for pii in ("someone@example.com", "1990-01-01", "somewhere",
                    "+15550000000"):
            assert pii.lower() not in stored
