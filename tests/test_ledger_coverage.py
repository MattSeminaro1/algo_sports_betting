"""The ledger's month coverage, and what the transactions table shows.

/member_transactions pages by MONTH -- ?month=September&year=2026 -- with no
cursor and no next link. The store therefore holds exactly the months that were
fetched, and a total over them is not a lifetime total.
"""

import datetime

import pytest

from shared.accountstore import ledger_coverage, record_transactions, transactions


def row(i, t, cents, when):
    return {"data": {"id": str(i), "type": "member_transaction",
                     "attributes": {"id": i, "transaction_type": t,
                                    "amount_cents": cents, "created_at": when}}}


def iso(days_ago):
    return (datetime.datetime.now().astimezone()
            - datetime.timedelta(days=days_ago)).isoformat()


class TestTransactionsTableShowsOnlyWhatItCanDisplay:
    def test_bet_flow_is_excluded_by_default(self):
        """87 of 125 rows were stakes and returns, which have no deposited or
        withdrawn value. Rendering them left two thirds of the table blank,
        which reads as broken data rather than as rows with no column."""
        record_transactions([
            row(1, "deposit", 10000, iso(1)),
            row(2, "withdrawal", -5000, iso(1)),
            row(3, "entry_placed", -2000, iso(1)),
            row(4, "entry_won", 6000, iso(1)),
        ])
        kinds = {t["kind"] for t in transactions("all")}
        assert kinds == {"deposit", "withdrawal"}

    def test_the_whole_ledger_is_still_reachable(self):
        record_transactions([
            row(1, "deposit", 10000, iso(1)),
            row(3, "entry_placed", -2000, iso(1)),
        ])
        assert len(transactions("all", kinds=None)) == 2


class TestCoverage:
    def test_it_reports_which_months_are_held(self):
        record_transactions([
            row(1, "deposit", 100, "2026-08-15T10:00:00-04:00"),
            row(2, "deposit", 100, "2026-09-01T10:00:00-04:00"),
        ])
        cov = ledger_coverage()
        assert cov["months"] == ["2026-08", "2026-09"]
        assert cov["first"] == "2026-08" and cov["last"] == "2026-09"

    def test_a_gap_is_visible_rather_than_smoothed_over(self):
        """Months are listed, not summarised as a range. A range would imply
        continuity the month-paged fetch cannot promise."""
        record_transactions([
            row(1, "deposit", 100, "2026-05-15T10:00:00-04:00"),
            row(2, "deposit", 100, "2026-09-01T10:00:00-04:00"),
        ])
        assert ledger_coverage()["months"] == ["2026-05", "2026-09"]

    def test_an_empty_ledger_reports_nothing_rather_than_raising(self):
        cov = ledger_coverage()
        assert cov["months"] == [] and cov["first"] is None


class TestMonthWalk:
    def test_the_url_shape_matches_what_the_app_calls(self):
        """Pinned because it is the whole mechanism: no cursor, no next link,
        so an incorrect month name silently returns nothing rather than
        erroring."""
        from prediction.pp_account import TXN_URL, _MONTHS
        assert TXN_URL.endswith("/member_transactions")
        assert _MONTHS[8] == "September"
        assert len(_MONTHS) == 12
        url = f"{TXN_URL}?month={_MONTHS[9 - 1]}&year=2026"
        assert url.endswith("?month=September&year=2026")
