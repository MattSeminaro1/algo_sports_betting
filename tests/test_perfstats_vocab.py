"""Every query in perfstats must read the same book.

The previous commit made summary() alias-aware and left six sibling queries
binding the raw canonical tuple with `result IN (?,?,?,?)`. That was worse than
the state before it: the module had at least been uniformly alias-blind, so the
fix is what made summary() disagree with by(), cumulative(), streaks() and
_settled_rows() -- all of which land in ONE /performance payload assembled at
prediction/pickem_ui.py.

verdict() was the worst of them. bootstrap_roi() and null_test() resample
_settled_rows() while `observed` comes from summary(), so with an alias present
the p-value was computed against a different population than the statistic it
was judging.

These tests pin the agreement rather than any one query's wording.
"""

import pathlib
import re

import pytest

# accountstore, not for use: it REGISTERS the `entries` table. perfstats only
# reads it, so without this the schema never exists and every query here fails
# with "no such table". Lazy registration has caught four test files now.
from research import perfstats
from shared import accountstore, db, results  # noqa: F401


def entry(eid, result, bet, won, to_win=None, size=3, sport="MLB",
          created="2026-08-20T17:00:00.000-04:00"):
    con = db.connect()
    con.execute(
        "INSERT OR REPLACE INTO entries "
        "(entry_id, result, settled, amount_bet_cents, amount_won_cents, "
        " amount_to_win_cents, parlay_count, sport, created_at, created_ts, "
        " ingest_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (eid, result, 1, bet, won, to_win if to_win is not None else bet * 3,
         size, sport, created, 1786000000.0, 1786000000.0))
    con.commit()


@pytest.fixture()
def aliased_book():
    """The same outcomes, spelled the two ways the two sources spell them.

    `loss`/`cashout` come off the ledger sweep, `lost`/`cashed_out` off
    /v1/entries. accountstore._SETTLED has always accepted both.
    """
    entry("a", "won", 2000, 6000)
    entry("b", "lost", 2000, 0)
    entry("c", "loss", 2000, 0)          # same outcome, ledger spelling
    entry("d", "cashout", 2000, 3000)    # same outcome, ledger spelling


# ------------------------------------------------- no query may go it alone

def test_no_raw_result_comparison_survives():
    """Guards the SEVENTH query, not the six that were fixed.

    Any `result IN (...)` or `result = '...'` written directly in SQL here is
    alias-blind and case-sensitive by construction.
    """
    src = pathlib.Path(perfstats.__file__).read_text(encoding="utf-8")
    # Strip comments and docstrings -- prose about the bug is not the bug.
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    code = "\n".join(l for l in code.splitlines()
                     if not l.strip().startswith("#"))
    bad = re.findall(r"result\s+IN\s*\(|result\s*=\s*'", code)
    assert not bad, f"raw result comparison in perfstats: {bad}"


def test_every_settled_query_uses_the_shared_fragment():
    src = pathlib.Path(perfstats.__file__).read_text(encoding="utf-8")
    # One fragment, one arg list, used together everywhere.
    assert src.count("_SETTLED_SQL") >= 6
    assert src.count("_SETTLED_ARGS") >= 6


# ---------------------------------------------- the queries agree with each other

def test_summary_and_settled_rows_see_the_same_entries(aliased_book):
    """_settled_rows feeds the bootstrap; summary feeds the headline."""
    assert len(perfstats._settled_rows()) == perfstats.summary()["settled"] == 4


def test_by_size_totals_match_summary(aliased_book):
    s = perfstats.summary()
    rows = perfstats.by("size")
    assert sum(r["n"] for r in rows) == s["settled"]
    assert sum(r["staked"] for r in rows) == s["staked_cents"]
    assert sum(r["returned"] for r in rows) == s["returned_cents"]


def test_cumulative_totals_match_summary(aliased_book):
    s = perfstats.summary()
    cum = perfstats.cumulative()
    assert cum, "cumulative saw nothing while summary saw four entries"
    assert cum[-1]["cum_cents"] == s["net_cents"]


def test_streaks_sees_every_settled_entry(aliased_book):
    st = perfstats.streaks()
    assert st["n"] == perfstats.summary()["settled"]


def test_verdict_judges_the_population_it_measured(aliased_book):
    """observed comes from summary(), the resampling from _settled_rows().

    If those disagree the p-value answers a question nobody asked.
    """
    for i in range(8):                       # clear the 10-entry floor
        entry(f"x{i}", "lost", 1000, 0)
    v = perfstats.verdict()
    assert v.get("n") == perfstats.summary()["settled"]
    assert v.get("observed") == pytest.approx(perfstats.summary()["roi"])


# ------------------------------------------------------ aliases and casing

# -------------------------------------------- two definitions, both named

def test_both_win_definitions_are_reported():
    """summary()['won'] counts a clean win; streaks() counts partial_win and
    cashed_out as wins too. Both render on /performance and they disagree --
    38.2% beside 23 of 55 on the live book. Reporting one and hiding the
    other is what made that invisible."""
    entry("w", "won", 1000, 3000)
    entry("p", "partial_win", 1000, 1500)
    entry("c", "cashed_out", 1000, 1200)
    entry("l", "lost", 1000, 0)

    s = perfstats.summary()
    assert s["won"] == 1 and s["win_rate"] == pytest.approx(0.25)
    assert s["won_any"] == 3 and s["win_rate_any"] == pytest.approx(0.75)


def test_streaks_uses_the_same_tuple_summary_reports():
    """One constant, so the two halves of the page cannot drift apart again
    without it moving.

    A streak length is not a count, so these are not the same number in
    general -- the invariant is that both sides call the SAME results wins.
    Three win-ish outcomes in a row give a run of 3 under ANY_WIN and a run of
    1 under the clean-win definition.
    """
    entry("a", "won", 1000, 3000, created="2026-08-20T10:00:00.000-04:00")
    entry("b", "partial_win", 1000, 1500,
          created="2026-08-20T11:00:00.000-04:00")
    entry("c", "cashed_out", 1000, 1200,
          created="2026-08-20T12:00:00.000-04:00")
    entry("d", "lost", 1000, 0, created="2026-08-20T13:00:00.000-04:00")

    st = perfstats.streaks()
    assert st["longest_win"] == 3          # not 1: partial/cashout are wins
    assert st["longest_loss"] == 1
    assert perfstats.summary()["won_any"] == 3


def test_the_two_definitions_agree_when_nothing_is_partial():
    entry("w", "won", 1000, 3000)
    entry("l", "lost", 1000, 0)
    s = perfstats.summary()
    assert s["won"] == s["won_any"] == 1


def test_a_ledger_spelling_counts_as_a_win(aliased_book):
    """`cashout` is `cashed_out`; counting it as a loss is a real misreport."""
    assert perfstats.summary()["won"] == 1        # only 'won' is a clean win
    rows = {r["bucket"]: r for r in perfstats.by("size")}
    assert rows[3]["n"] == 4


def test_capitalised_results_are_not_dropped():
    entry("A", "Won", 1000, 3000)
    entry("B", "LOST", 1000, 0)
    assert perfstats.summary()["settled"] == 2


def test_pending_is_matched_case_insensitively():
    con = db.connect()
    con.execute(
        "INSERT OR REPLACE INTO entries (entry_id, result, settled, "
        "amount_bet_cents, amount_won_cents, parlay_count, ingest_ts) "
        "VALUES ('p','Pending',0,2500,0,3,1786000000.0)")
    con.commit()
    s = perfstats.summary()
    assert s["pending"] == 1 and s["pending_cents"] == 2500


def test_a_null_stake_does_not_null_the_whole_sum():
    """SUM ignores NULLs, but `amount_won - amount_bet` is NULL if either is,
    so one bad row used to erase a whole day from cumulative()."""
    con = db.connect()
    con.execute(
        "INSERT OR REPLACE INTO entries (entry_id, result, settled, "
        "amount_bet_cents, amount_won_cents, parlay_count, created_at, "
        "ingest_ts) VALUES ('n','won',1,NULL,3000,3,"
        "'2026-08-20T17:00:00.000-04:00',1786000000.0)")
    con.commit()
    entry("ok", "lost", 1000, 0)
    cum = perfstats.cumulative()
    assert cum and cum[-1]["cum_cents"] == 2000     # 3000 - 0 - 1000
