"""The vocabulary of entry results. One definition, imported everywhere.

WHY THIS IS ITS OWN MODULE, AND WHY IT IMPORTS NOTHING
------------------------------------------------------
Three separate bugs come from the same root, and all three are fixed by this
file existing:

1. accountstore and perfstats each kept their own copy of the void list. They
   drifted, and /performance showed +3.1% and +22.1% at once.

2. Unifying them by having perfstats do `VOID = accountstore.VOID` at module
   scope made it worse in a new way. accountstore runs db.ensure_column() nine
   times at import, so merely importing perfstats opened data/board.db -- and
   pytest's isolation fixture is per-test, so collection began issuing DDL
   against the LIVE betting database and lost a race to a concurrent holder
   ("database is locked", 15 collection errors).

3. That same module-scope read broke the running UI. pickem_ui imports inside
   its request handlers, so the server held the OLD accountstore in sys.modules
   while loading the NEW perfstats.py from disk, and `accountstore.VOID` did
   not exist yet: AttributeError on the live page, with 1,165 tests green.

A constants module with NO imports and NO side effects cannot do any of that.
Import it from anywhere, in any order, in any half-reloaded process.

SETTLED IS HERE TOO, AND THAT IS THE POINT
------------------------------------------
Unifying VOID alone left the identical trap one field over: accountstore
counted `loss` and `cashout` as settled and perfstats did not, so the same two
entries priced at +50% and +200% on the same page. Aliases are the cause --
the ledger sweep and /v1/entries spell the same outcome differently -- so the
fix is to canonicalise rather than to keep two lists in step by hand.
"""

from __future__ import annotations

# Canonical spelling for each alias the two sources use. The ledger sweep
# writes `loss` and `cashout`; /v1/entries writes `lost` and `cashed_out`.
_ALIASES = {
    "loss": "lost",
    "cashout": "cashed_out",
    "canceled": "cancelled",
}

# Finished, and the money came back: not a bet in either direction. Counting
# these as losses understates the record and as wins overstates it.
VOID = ("refunded", "cancelled", "void")

# Finished, and the money moved. `partial_win` and `cashed_out` were missing
# until the ledger sweep surfaced them in real data, so two finished entries
# sat in "open stake" forever and never reached the ROI.
WON_OR_LOST = ("won", "lost", "partial_win", "cashed_out")

# Every result that means the entry is over.
SETTLED = WON_OR_LOST + VOID


def canonical(result: str | None) -> str:
    """Lowercased, with aliases folded. `None` becomes "".

    Case matters and did not used to: SQLite compares with BINARY collation, so
    `'Refunded' NOT IN ('refunded', ...)` is TRUE and a capitalised void was
    counted as a bet that lost its whole stake -- the exact bug the void
    exclusion exists to fix, re-entering through a shift key.
    """
    r = (result or "").strip().lower()
    return _ALIASES.get(r, r)


def is_void(result: str | None) -> bool:
    return canonical(result) in VOID


def is_settled(result: str | None) -> bool:
    return canonical(result) in SETTLED


def spellings(values: tuple[str, ...]) -> tuple[str, ...]:
    """Every spelling of the given canonical results, for a SQL IN-list.

    Expanding the VALUES is the safe half of canonicalising in SQL. Folding the
    COLUMN instead would mean nested REPLACE()s, and REPLACE is a substring
    operation -- it rewrites any result that merely CONTAINS an alias, which is
    a trap waiting for the first result string nobody has seen yet.
    """
    out = list(values)
    for alias, real in _ALIASES.items():
        if real in values and alias not in out:
            out.append(alias)
    return tuple(out)


def sql_in(column: str, values: tuple[str, ...]) -> str:
    """A SQL test for `column` being one of `values`, all spellings, NULL-safe.

    Pairs with `spellings(values)` as the bound parameters -- pass them at the
    position matching where this fragment lands in the SQL TEXT, because SQLite
    binds `?` by text position and getting that wrong has now caused three bugs
    here.

    LOWER because SQLite compares with BINARY collation, so `'Refunded' NOT IN
    ('refunded', ...)` is TRUE and a capitalised void was counted as a bet that
    lost its whole stake. COALESCE because `NULL NOT IN (...)` is NULL rather
    than TRUE, so a CASE on it falls through to ELSE and the row disappears
    from every branch at once -- stake, return, void count and open stake
    alike.
    """
    return (f"LOWER(COALESCE({column}, '')) IN "
            f"({','.join('?' * len(spellings(values)))})")
