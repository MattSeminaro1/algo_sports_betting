"""The month walk must be able to see past a gap in betting history.

/member_transactions pages by MONTH -- ?month=September&year=2026 -- with no
cursor, so the only way to reach older history is to ask for each month by
name. The walk stops after four consecutive empty months, which is right for
the daily job and wrong for a one-off recovery: bet in January and again in
August, and a walk from September sees July, June, May and April empty, halts,
and never asks about January.

That mattered here. The store held August and September only, because the
bridge captures recorded whichever months the app happened to open -- and the
walk that would have gone further has never run against a live session, every
attempt since 2026-09-02 failing with NotSignedIn.
"""

import pytest

from prediction import pp_account


class FakeScraper:
    """Answers month URLs from a set of months that have data."""

    def __init__(self, months_with_data):
        self.have = set(months_with_data)
        self.asked = []

    def get_json(self, url):
        import re

        m = re.search(r"month=(\w+)&year=(\d+)", url)
        key = f"{m.group(2)}-{m.group(1)}"
        self.asked.append(key)
        if key not in self.have:
            return {"data": []}
        return {"data": [{
            "id": f"{key}-1", "type": "member_transaction",
            "attributes": {"amount": "10.00", "transaction_type": "deposit",
                           "created_at": f"{m.group(2)}-01-01T12:00:00Z"},
        }]}


@pytest.fixture()
def frozen(monkeypatch):
    """Pin 'now' to September 2026 so the walk order is deterministic."""
    import datetime as real_dt

    class FixedDateTime(real_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return real_dt.datetime(2026, 9, 15, 12, 0)

    monkeypatch.setattr(pp_account.datetime, "datetime", FixedDateTime)


def test_the_early_stop_cannot_see_past_a_gap(frozen):
    """The bug, stated as a test. January exists and is never asked for."""
    sc = FakeScraper(["2026-September", "2026-August", "2026-January"])
    pp_account.backfill_transactions(sc, months_back=24, stop_after_empty=4)

    assert "2026-July" in sc.asked          # it did look
    assert "2026-January" not in sc.asked   # ...but gave up first
    assert sc.asked[-1] == "2026-April"     # four empties: Jul Jun May Apr


def test_full_walks_past_the_gap(frozen):
    """stop_after_empty=0 is what --full passes."""
    sc = FakeScraper(["2026-September", "2026-August", "2026-January"])
    out = pp_account.backfill_transactions(sc, months_back=24,
                                           stop_after_empty=0)
    assert "2026-January" in sc.asked
    assert "2026-01" in out["months"]
    assert out["rows"] >= 3


def test_full_still_respects_months_back(frozen):
    """'Never stop early' must not mean 'walk forever'."""
    sc = FakeScraper(["2026-September"])
    pp_account.backfill_transactions(sc, months_back=5, stop_after_empty=0)
    assert len(sc.asked) == 5


def test_the_walk_rolls_back_through_the_year(frozen):
    sc = FakeScraper([])
    pp_account.backfill_transactions(sc, months_back=15, stop_after_empty=0)
    assert sc.asked[0] == "2026-September"
    # December of the PREVIOUS year, not of this one.
    assert "2025-December" in sc.asked
    assert "2026-December" not in sc.asked


def test_the_default_still_stops_early(frozen):
    """The daily job wants the shortcut -- this is not a behaviour change for
    it, only a new option for recovery."""
    sc = FakeScraper(["2026-September"])
    pp_account.backfill_transactions(sc, months_back=36)
    assert len(sc.asked) == 5      # Sep, then four empties


def test_a_month_that_errors_counts_as_empty_not_as_data(frozen):
    """A ScrapeError must not reset the empty run, or one flaky month would
    make the walk continue forever against a dead session."""
    class Flaky(FakeScraper):
        def get_json(self, url):
            self.asked.append(url)
            raise pp_account.ScrapeError("boom")

    sc = Flaky([])
    pp_account.backfill_transactions(sc, months_back=36, stop_after_empty=4)
    assert len(sc.asked) == 4


def test_the_cli_exposes_full():
    import inspect

    src = inspect.getsource(pp_account)
    assert '"--full"' in src
    assert "stop_after_empty=0 if args.full else 4" in src


def test_the_login_wait_is_configurable():
    """Five minutes is tight if you start it and walk away, and a timeout
    changes nothing -- so the retry costs a whole round trip."""
    import inspect

    src = inspect.getsource(pp_account)
    assert '"--wait"' in src
    assert "login(wait_minutes=args.wait)" in src
    assert inspect.signature(pp_account.login).parameters["wait_minutes"]
