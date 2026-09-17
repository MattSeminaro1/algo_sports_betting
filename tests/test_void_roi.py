"""A voided entry is not a bet that lost, and two functions must agree on that.

PrizePicks refunds a void as a SEPARATE ledger transaction. The entry row keeps
its stake and carries amount_won_cents = 0, so anything that sums the entries
table books a returned stake as a total loss.

perfstats.summary() always excluded voids. accountstore.pnl() did not. Both
feed /performance, and on real data they read:

    pnl()             54 entries, $740 staked   ROI  +3.1%
    perfstats         46 entries, $625 staked   ROI +22.1%

A factor of seven, on one page, with nothing saying why. The cause was two
independent copies of the same list of result strings, so the fix is one copy
and these tests.
"""

import pytest

from research import perfstats
from shared import accountstore, db


def entry(eid, result, bet, won, **kw):
    """A settled entry as /v1/entries returns it."""
    return {
        "id": eid,
        "attributes": {
            "result": result,
            "amount_bet_cents": bet,
            "amount_won_cents": won,
            "parlay_count": 3,
            "sport": "MLB",
            "created_at": "2026-08-20T17:00:00.000-04:00",
            **kw,
        },
    }


@pytest.fixture()
def book():
    """Two winners, two losers, and one void -- the shape that diverged."""
    accountstore.record_entries([
        entry("w1", "won", 2000, 6000),
        entry("w2", "won", 1000, 3000),
        entry("l1", "lost", 2000, 0),
        entry("l2", "lost", 1000, 0),
        entry("v1", "refunded", 5000, 0),      # stake returned by the ledger
    ])


# ------------------------------------------------------------ one definition

def test_the_void_list_has_a_single_definition():
    assert perfstats.VOID is accountstore.VOID


@pytest.mark.parametrize("result", accountstore.VOID)
def test_every_void_result_is_also_settled(result):
    """A void is finished. If it were not in _SETTLED its stake would sit in
    "open stake" forever, which is the bug the ROI fix would otherwise move
    rather than remove."""
    assert result in accountstore._SETTLED


# ------------------------------------------------------------- the agreement

def test_the_two_summaries_report_the_same_roi(book):
    a = accountstore.pnl()["roi"]
    p = perfstats.summary()["roi"]
    assert a == pytest.approx(p)


def test_a_void_is_in_neither_side_of_roi(book):
    """$6000 staked on real bets returning $9000 = +50%.

    Counting the $5000 void as a loss gives ($9000-$11000)/$11000 = -18.2%,
    which is the number pnl() used to report.
    """
    s = accountstore.pnl()
    assert s["settled_stake_cents"] == 6000
    assert s["returned_cents"] == 9000
    assert s["roi"] == pytest.approx(0.5)


def test_the_voided_money_is_still_reported(book):
    """Excluded from ROI is not the same as hidden -- $5000 did leave the
    balance and come back, and a page that never mentions it invites the
    reader to wonder where it went."""
    s = accountstore.pnl()
    assert s["voided"] == 1
    assert s["voided_cents"] == 5000


def test_a_void_still_counts_as_an_entry(book):
    """It happened. It is only excluded from the ROI arithmetic."""
    s = accountstore.pnl()
    assert s["entries"] == 5
    assert s["settled"] == 5
    assert s["staked_cents"] == 11000       # gross, including the void


def test_open_stake_is_untouched_by_the_void_exclusion():
    accountstore.record_entries([
        entry("open", "pending", 2500, 0),
        entry("v", "cancelled", 1000, 0),
    ])
    s = accountstore.pnl()
    assert s["open_stake_cents"] == 2500
    assert s["settled_stake_cents"] == 0
    assert s["roi"] is None                 # nothing was actually risked


def test_a_book_of_only_voids_has_no_roi_rather_than_zero():
    """Zero would read as "broke even on real bets", which never happened."""
    accountstore.record_entries([entry("v1", "refunded", 5000, 0)])
    assert accountstore.pnl()["roi"] is None
    assert perfstats.summary()["roi"] is None


# --------------------------------------------------- the zero-stake free bet

def test_a_zero_stake_entry_cannot_divide_by_zero():
    """One real entry was placed with amount_bet_cents = 0 and won $10.

    promo_tag true, is_gift false -- a genuinely free entry, and a different
    field from the `is_gift` that was checked and rejected as a funding
    signal. It contributes return with no stake, so it lifts ROI without ever
    appearing in the denominator.
    """
    accountstore.record_entries([
        entry("free", "won", 0, 1000, promo_tag=True),
        entry("real", "lost", 1000, 0),
    ])
    s = accountstore.pnl()
    assert s["settled_stake_cents"] == 1000
    assert s["returned_cents"] == 1000
    assert s["roi"] == pytest.approx(0.0)   # not +infinity, not a crash


# ------------------------------------------- the ranged view sees the same

def test_a_bounded_range_still_finds_its_entries(book):
    """Guards a POSITIONAL BINDING trap, not the void rule.

    The void markers live in performance()'s SELECT list, ahead of the WHERE
    clause in the SQL text, and SQLite binds `?` by position in that text. Pass
    the window bounds first and the date bounds are compared against result
    strings instead: every bounded range silently returns zero entries while
    "all" -- which has no WHERE clause and so no misalignment -- looks fine.

    That is the third positional-binding bug in this file's history, and the
    first two were INSERTs. This is the read side of the same mistake.
    """
    d = accountstore.performance("2026-08")
    assert d["entries"] == 5
    assert d["settled"] == 5
    assert d["roi"] == pytest.approx(0.5)


def test_the_range_and_the_total_agree_when_the_range_covers_everything(book):
    ranged = accountstore.performance("all")
    total = accountstore.pnl()
    assert ranged["settled_stake_cents"] == total["settled_stake_cents"]
    assert ranged["returned_cents"] == total["returned_cents"]
    assert ranged["voided"] == total["voided"]


def test_a_range_excludes_voids_the_same_way(book):
    d = accountstore.performance("2026-08")
    assert d["voided"] == 1 and d["voided_cents"] == 5000
    assert d["settled_stake_cents"] == 6000      # the void is not in here


def test_a_range_with_no_entries_reports_none_not_zero():
    """An empty month has no ROI. Zero would read as "broke even"."""
    d = accountstore.performance("2026-01")
    assert d["entries"] == 0 and d["roi"] is None


def test_free_entries_are_countable(book):
    """So the page can say how much of the record was never at risk."""
    accountstore.record_entries([entry("free", "won", 0, 1000, promo_tag=True)])
    n = db.connect().execute(
        "SELECT COUNT(*) FROM entries WHERE settled=1 AND amount_bet_cents=0"
    ).fetchone()[0]
    assert n == 1
