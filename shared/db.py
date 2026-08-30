"""One SQLite connection per thread, shared by every table module.

`boardstore` opened its own connection and carried its own PRAGMAs, which was
right when it was the only table. It is not any more -- quotes land here next,
and bets, settlements and transactions after that -- and four copies of the
same connection boilerplate is four places to forget WAL.

ONE FILE, NOT ONE PER TABLE
---------------------------
Every table lives in `data/board.db`. The name is now narrower than the
contents, but renaming it buys nothing today and costs a migration.

The reason to share a file rather than open `quotes.db`, `bets.db` and so on is
that the questions being asked next span tables: "best bets to place" is the
board joined to quotes, "deposited vs withdrawn" is transactions joined to
settlements. SQLite can only join within one connection's databases, and one
file also means one WAL, one checkpoint and one thing to back up or mount into
a container.

SCHEMAS ARE REGISTERED, NOT APPLIED PER CONNECTION
--------------------------------------------------
`CREATE TABLE IF NOT EXISTS` describes the database, not the connection, so the
DDL only has to run once per process however many threads connect. Modules
register their schema at import; the first connection applies whatever has not
been applied yet, and a module imported later applies its own immediately.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "board.db"

# One write lock for the whole file. SQLite serialises writers anyway; holding
# a Python lock keeps the executemany batches whole and the errors legible
# instead of surfacing as `database is locked` under contention.
write_lock = threading.Lock()

_local = threading.local()
_schemas: list[str] = []
_applied: set[int] = set()
_meta_lock = threading.Lock()


def register(schema: str) -> None:
    """Register idempotent DDL to apply to the database."""
    with _meta_lock:
        if schema not in _schemas:
            _schemas.append(schema)
    if getattr(_local, "con", None) is not None:
        _apply_pending(_local.con)


def _apply_pending(con: sqlite3.Connection) -> None:
    with _meta_lock:
        pending = [s for s in _schemas if id(s) not in _applied]
    for s in pending:
        con.executescript(s)
    if pending:
        con.commit()
        with _meta_lock:
            _applied.update(id(s) for s in pending)


def connect() -> sqlite3.Connection:
    """This thread's connection.

    sqlite3 connections are not safe to share across threads, and these stores
    are read from the HTTP handler threads and the repricing worker while the
    bridge writes from another process entirely. WAL is what makes that work:
    readers do not block the writer.
    """
    con = getattr(_local, "con", None)
    if con is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=10.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        # NORMAL rather than FULL: a crash can lose the last transaction, which
        # for data re-pushed every few seconds costs nothing, and it removes an
        # fsync from the hot path.
        con.execute("PRAGMA synchronous=NORMAL")
        _local.con = con
        _apply_pending(con)
    return con


def ensure_column(table: str, column: str, decl: str) -> bool:
    """Add a column if the table lacks it. True when one was added.

    SQLite has no ADD COLUMN IF NOT EXISTS, and the schema strings registered
    above are CREATE-only -- they describe a fresh database and say nothing to
    one that already exists. Tables here are written continuously, so dropping
    and recreating is not an option; this is how a live table gains a field.
    """
    con = connect()
    cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
    if not cols or column in cols:
        return False
    with write_lock:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        con.commit()
    return True


def checkpoint(mode: str = "TRUNCATE") -> dict:
    """Fold the WAL back into the database and shrink it.

    Left alone this does not happen: SQLite checkpoints when the last reader
    finishes, and this process holds long-lived reader connections that never
    do. The WAL was observed at 6.7MB against a 6.4MB database, growing without
    bound -- harmless until the disk fills, which has happened here twice.

    TRUNCATE rather than PASSIVE because the point is to reclaim the space, not
    just to fold the pages in.
    """
    con = connect()
    with write_lock:
        row = con.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    wal = DB_PATH.with_name(DB_PATH.name + "-wal")
    return {"busy": row[0], "wal_pages": row[1], "checkpointed": row[2],
            "wal_mb": round(wal.stat().st_size / 1024 / 1024, 2)
            if wal.exists() else 0.0}


def db_mb() -> float:
    return (round(DB_PATH.stat().st_size / 1024 / 1024, 1)
            if DB_PATH.exists() else 0.0)
