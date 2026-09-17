"""The result vocabulary: one definition, and it must not touch a database.

A review of the previous commit found that unifying VOID alone left the
identical trap one field over. accountstore counted `loss` and `cashout` as
settled; perfstats did not; the same two entries priced at +50% and +200% on
the same page. And the way VOID had been unified -- perfstats reading
`accountstore.VOID` at module scope -- introduced two new failures of its own:

  * importing perfstats opened data/board.db, because accountstore calls
    db.ensure_column() nine times at import. pytest's isolation fixture is
    per-TEST, so collection began issuing DDL against the live betting
    database and lost a race to a concurrent holder.

  * the running UI died on `accountstore.VOID` -- its request handlers import
    lazily, so the process held an OLD accountstore in sys.modules while
    loading the NEW perfstats.py from disk.

shared/results.py imports nothing and has no side effects, which is what makes
all three impossible rather than merely fixed.
"""

import pytest

from research import perfstats
from shared import accountstore, db, results


# ------------------------------------------------ no imports, no side effects

def test_results_imports_nothing_from_the_project():
    """The property that makes it safe in a half-reloaded process."""
    import pathlib
    import re

    src = pathlib.Path(results.__file__).read_text(encoding="utf-8")
    bad = re.findall(r"^\s*(?:from|import)\s+(shared|run|prediction|batch_pickem)\b",
                     src, re.M)
    assert not bad, f"results.py imports project modules: {bad}"


def test_importing_perfstats_does_not_open_the_database(tmp_path):
    """Proven in a SUBPROCESS -- in-process, something else has already
    connected and the check would pass for the wrong reason.

    THE CHILD IS REPOINTED AT A TEMP FILE BEFORE THE IMPORT. conftest's
    redirect and its production_db_untouched guard are both in-process and
    cannot reach a subprocess, so the obvious version of this test would --
    at the exact moment the regression it guards against returned -- connect
    to the LIVE betting database, run ensure_column DDL against it, and only
    then report the problem. A test that has to damage production in order to
    detect a hazard is worse than the hazard.
    """
    import pathlib
    import subprocess
    import sys

    probe = tmp_path / "probe.db"
    # A Path, not a str: db.connect() does DB_PATH.parent.mkdir(...), so a
    # string would make the child die with AttributeError and the assertion
    # that fired would be `returncode == 0` -- a traceback instead of the
    # explanatory message, exactly when the regression had come back.
    code = (
        "import pathlib\n"
        "import shared.db as db\n"
        f"db.DB_PATH = pathlib.Path(r'{probe}')\n"
        "import research.perfstats\n"
        "print('CONNECTED' if getattr(db._local, 'con', None) else 'CLEAN')\n"
    )
    root = pathlib.Path(perfstats.__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, cwd=str(root))
    assert r.returncode == 0, r.stderr
    assert "CLEAN" in r.stdout, (
        f"importing perfstats connected to the database; pytest collection "
        f"would then touch production data. stdout={r.stdout!r}")
    # Belt and braces: a clean import creates no file even at the safe path.
    assert not probe.exists()


# --------------------------------------------------------- one vocabulary

def test_both_modules_agree_on_void():
    assert perfstats.VOID is results.VOID
    assert accountstore.VOID is results.VOID


def test_both_modules_agree_on_settled():
    """The half that was left unfixed. accountstore._SETTLED minus the voids
    must be exactly what perfstats counts as a decided entry -- otherwise the
    two ROIs on /performance are computed over different books."""
    decided = {results.canonical(r) for r in accountstore._SETTLED
               if results.canonical(r) not in results.VOID}
    assert decided == set(perfstats.SETTLED)


def test_every_alias_is_settled():
    for spelling in results.spellings(results.SETTLED):
        assert results.is_settled(spelling), spelling


@pytest.mark.parametrize("alias,canon", [("loss", "lost"),
                                         ("cashout", "cashed_out"),
                                         ("canceled", "cancelled")])
def test_the_aliases_fold(alias, canon):
    assert results.canonical(alias) == canon


def test_case_and_whitespace_fold():
    assert results.canonical("  Refunded ") == "refunded"
    assert results.is_void("REFUNDED")


def test_none_is_not_settled_and_not_void():
    assert results.canonical(None) == ""
    assert not results.is_settled(None) and not results.is_void(None)


def test_spellings_expands_only_the_aliases_it_needs():
    assert set(results.spellings(("won",))) == {"won"}
    assert set(results.spellings(("lost",))) == {"lost", "loss"}


# --------------------------------------------------- the SQL agrees with it

def entry(eid, result, bet, won, settled=1):
    """Written by direct SQL on purpose.

    record_entries() lowercases and forces settled=0 on a null result, so it
    cannot produce the rows these tests are about. Those rows are still
    reachable -- by the ledger sweep, by a future writer, by any migration --
    and `entries.settled` is INTEGER with no NOT NULL and no default.
    """
    con = db.connect()
    con.execute(
        "INSERT OR REPLACE INTO entries "
        "(entry_id, result, settled, amount_bet_cents, amount_won_cents, "
        " parlay_count, created_ts, ingest_ts) VALUES (?,?,?,?,?,?,?,?)",
        (eid, result, settled, bet, won, 3, 1786000000.0, 1786000000.0))
    con.commit()


def test_a_capitalised_void_is_still_a_void():
    """SQLite compares with BINARY collation, so `'Refunded' NOT IN
    ('refunded',...)` is TRUE -- and the entry was counted as a bet that lost
    its entire stake. The exact bug the void exclusion exists to fix, back
    through a shift key."""
    entry("w", "won", 1000, 3000)
    entry("v", "Refunded", 5000, 0)
    s = accountstore.pnl()
    assert s["voided"] == 1
    assert s["settled_stake_cents"] == 1000        # not 6000
    assert s["roi"] == pytest.approx(2.0)


def test_a_null_result_does_not_vanish_from_every_branch():
    """`NULL NOT IN (...)` is NULL, so the CASE fell to ELSE and the row was
    in neither settled_stake, nor returned, nor voided, nor open_stake -- its
    money simply stopped being accounted for anywhere."""
    entry("n", None, 5000, 4000, settled=1)
    s = accountstore.pnl()
    assert s["settled_stake_cents"] == 5000
    assert s["returned_cents"] == 4000
    assert s["staked_cents"] == 5000


def test_a_null_stake_cannot_add_return_with_no_denominator():
    """_int() returns None whenever the payload omits amount_bet_cents.
    `NULL = 0` is NULL, so such a row was not counted as free either -- it
    contributed its return to the numerator and nothing to the denominator,
    the precise thing free_entries exists to flag."""
    entry("z", "won", None, 3000)
    entry("r", "lost", 1000, 0)
    d = accountstore.performance("all")
    assert d["free_entries"] == 1
    assert d["settled_stake_cents"] == 1000
    assert d["roi"] == pytest.approx(2.0)


def test_a_voided_zero_stake_entry_is_not_called_free():
    """The page says a free entry means "the return counts, the stake cannot".
    A refund returned nothing, so saying that about it is simply false."""
    entry("v", "refunded", 0, 0)
    entry("r", "lost", 1000, 0)
    assert accountstore.performance("all")["free_entries"] == 0


def test_the_alias_spellings_reach_the_same_roi():
    """`loss` and `cashout` come off the ledger sweep; `lost` and
    `cashed_out` come off /v1/entries. Same outcomes, same book."""
    entry("a", "loss", 1000, 0)
    entry("b", "cashout", 1000, 1500)
    a = accountstore.pnl()
    p = perfstats.summary()
    assert a["settled_stake_cents"] == 2000
    assert a["roi"] == pytest.approx(p["roi"])
    assert p["settled"] == 2


def test_the_two_summaries_agree_on_a_mixed_book():
    """The +50%/+200% split, as a standing guard."""
    entry("w", "won", 2000, 6000)
    entry("l", "loss", 2000, 0)
    assert accountstore.pnl()["roi"] == pytest.approx(perfstats.summary()["roi"])
