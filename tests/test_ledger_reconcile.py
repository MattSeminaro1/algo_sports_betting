"""The daily account job must CHECK the ledger, not just re-write it.

The Performance tab's deposits/withdrawals come from two writers: the live
browser capture (BoardLive.Relay) and this batch. The capture only sees pages
the browser happens to open and can store a withdrawal while it is still
pending. reconcile_transactions is the pass that compares PrizePicks' own
ledger against the store and says what it had to fix.
"""

import pytest

from prediction import pp_account
from shared import accountstore, db


def _row(tid, kind="deposit", amount="10.00", status="completed",
         created="2026-09-02T12:00:00-04:00"):
    return {"data": {"id": tid, "type": "member_transaction",
                     "attributes": {"amount": amount, "transaction_type": kind,
                                    "status": status, "created_at": created}}}


def test_clean_store_reports_nothing_to_fix():
    accountstore.record_transactions([_row("a"), _row("b")])
    rep = accountstore.reconcile_transactions([_row("a"), _row("b")],
                                              month="2026-09")
    assert (rep["missing"], rep["changed"], rep["extra"]) == (0, 0, 0)
    assert rep["unchanged"] == 2


def test_missing_and_changed_rows_are_counted_then_fixed():
    accountstore.record_transactions([_row("a", status="pending")])
    feed = [_row("a", status="completed"), _row("b", kind="withdrawal")]
    rep = accountstore.reconcile_transactions(feed, month="2026-09")
    assert rep["missing"] == 1 and rep["examples"]["missing"] == ["b"]
    assert rep["changed"] == 1 and rep["examples"]["changed"] == ["a"]

    again = accountstore.reconcile_transactions(feed, month="2026-09")
    assert (again["missing"], again["changed"]) == (0, 0)


def test_extra_rows_are_reported_and_never_deleted():
    accountstore.record_transactions([_row("a"), _row("ghost")])
    rep = accountstore.reconcile_transactions([_row("a")], month="2026-09")
    assert rep["extra"] == 1 and rep["examples"]["extra"] == ["ghost"]
    n = db.connect().execute(
        "SELECT COUNT(*) n FROM transactions WHERE txn_id='ghost'").fetchone()
    assert n["n"] == 1


def test_extra_uses_the_feeds_local_month_not_utc():
    # 23:30 on Aug 31 in -04:00 is September in UTC. The feed filed it under
    # August, so a September page that lacks it must NOT call it extra.
    accountstore.record_transactions(
        [_row("late", created="2026-08-31T23:30:00-04:00")])
    rep = accountstore.reconcile_transactions([], month="2026-09")
    assert rep["extra"] == 0


def test_lifetime_gap():
    accountstore.record_transactions([_row("a", amount="25.00"),
                                      _row("w", kind="withdrawal")])
    assert accountstore.lifetime_deposit_gap(4000)["gap_cents"] == 1500
    assert accountstore.lifetime_deposit_gap(None)["gap_cents"] is None


class _Ledger:
    """A signed-in scraper answering /users/current, entries and month pages."""

    def __init__(self, months, deposited):
        self.months, self.deposited, self.asked = months, deposited, []

    def __call__(self, *a, **kw):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def warm_up(self):
        pass

    def get_json(self, url):
        import re

        if url.endswith("/users/current"):
            return {"data": {"attributes": {"credit": 1,
                                            "deposited_amount": self.deposited}}}
        if "/v1/entries" in url:
            return {"data": []}
        m = re.search(r"month=(\w+)&year=(\d+)", url)
        key = f"{m.group(2)}-{m.group(1)}"
        self.asked.append(key)
        return [_row(r) for r in self.months.get(key, [])]


@pytest.fixture()
def frozen(monkeypatch):
    import datetime as real_dt

    class FixedDateTime(real_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return real_dt.datetime(2026, 9, 15, 12, 0)

    monkeypatch.setattr(pp_account.datetime, "datetime", FixedDateTime)


def test_daily_reports_reconcile_and_skips_deep_walk_when_totals_agree(
        monkeypatch, frozen):
    sc = _Ledger({"2026-September": ["s1"], "2026-August": ["a1"]}, 20.00)
    monkeypatch.setattr(pp_account, "PrizePicksScraper", sc)
    res = pp_account.daily()
    rec = res["reconcile"]
    assert rec["missing"] == 2 and rec["corrected"] == 2
    assert rec["deep_walk"] is False and rec["ok"] is True
    assert rec["lifetime_deposits"]["gap_cents"] == 0
    assert sc.asked == ["2026-September", "2026-August"]


def test_daily_walks_deeper_when_lifetime_deposits_are_short(
        monkeypatch, frozen):
    sc = _Ledger({"2026-September": ["s1"], "2026-August": ["a1"],
                  "2026-June": ["old"]}, 30.00)
    monkeypatch.setattr(pp_account, "PrizePicksScraper", sc)
    rec = pp_account.daily()["reconcile"]
    assert rec["deep_walk"] is True
    assert "2026-June" in sc.asked
    assert rec["missing"] == 3
    assert rec["lifetime_deposits"]["gap_cents"] == 0


def test_deep_walk_sees_past_a_long_break_in_betting(monkeypatch, frozen):
    """The real 2026-09-16 case: bets in 2026-06..09, then nothing back to
    2025-07. The early-stopping walk quit after four empty months and never
    reached 2025, leaving the lifetime-deposit gap looking unexplainable."""
    sc = _Ledger({"2026-September": ["s1"], "2026-August": ["a1"],
                  "2026-June": ["j1"], "2025-July": ["old1"],
                  "2025-January": ["old2"]}, 50.00)
    monkeypatch.setattr(pp_account, "PrizePicksScraper", sc)
    rec = pp_account.daily()["reconcile"]
    assert "2025-January" in sc.asked
    assert rec["lifetime_deposits"]["gap_cents"] == 0
    assert rec["missing"] == 5


class _LedgerWithEnd(_Ledger):
    """Answers 404 for any month before 2025, the way the real endpoint does."""

    def get_json(self, url):
        import re

        m = re.search(r"year=(\d+)", url)
        if m and int(m.group(1)) < 2025:
            self.asked.append(url)
            raise pp_account.ScrapeError(f"HTTP 404 for {url}")
        return super().get_json(url)


def test_a_404_ends_the_walk_and_is_not_a_failed_month(monkeypatch, frozen):
    sc = _LedgerWithEnd({"2026-September": ["s1"], "2025-January": ["old"]},
                        99.00)
    monkeypatch.setattr(pp_account, "PrizePicksScraper", sc)
    rec = pp_account.daily()["reconcile"]
    assert rec["history_ends"] == "2024-12"
    assert rec["failed_months"] == []
    assert rec["ok"] is True
    # Stopped at the first 404 rather than asking for 2024-11, -10, ...
    assert sum("year=2024" in a for a in sc.asked) == 1
    # The gap is real and still reported: deposits older than the ledger.
    assert rec["lifetime_deposits"]["gap_cents"] == 7900
