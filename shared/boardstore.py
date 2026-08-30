"""The PrizePicks board in SQLite, shared by the bridge and the UI.

Replaces board_live.jsonl, which the bridge rewrote WHOLESALE on every
/projections frame the page made -- all 13,974 rows, because a handful moved.
Measured: 63ms and 4.3MB per write, which at two refreshes a minute is half a
gigabyte an hour of writing on a machine whose disk has hit zero twice.

An upsert writes only what changed: 9ms for a realistic 5% refresh, and the
file is half the size. Reads matter more still -- pricing does a player/stat
lookup per leg per side every three seconds, which was a full 4.3MB parse
whenever the file changed:

    parse whole jsonl        68.1 ms
    indexed sqlite query      0.277 ms      246x

WHY SQLITE AND NOT SOMETHING BIGGER
-----------------------------------
Write rate is 34 rows/s; SQLite does 849,000/s here. The as-of query that
guards against lookahead bias runs in 0.018ms against a million rows. A
time-series server would add a daemon, its own disk footprint and an ops burden
to solve a throughput problem that does not exist.

Not Parquet, for the reason shared/eventlog.py already records: it writes its
metadata footer on close, so a killed collector corrupts the whole file. WAL
mode loses at most the open transaction.

ONE TABLE, TWO SOURCES
----------------------
The scraped board and the live board carry the same projection_id, so they
share a table and a `source` column rather than being merged at read time by
two file parses. A live row naturally supersedes a scraped one because it is
written later.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "board.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS board(
    projection_id TEXT PRIMARY KEY,
    player        TEXT,
    player_key    TEXT,
    team          TEXT,
    league        TEXT,
    stat          TEXT,
    stat_key      TEXT,
    line          REAL,
    tier          TEXT,
    status        TEXT,
    start_time    TEXT,
    is_promo      INTEGER,
    source        TEXT,
    updated       REAL
);
-- Every lookup is by player and stat; the line then picks among the rows,
-- which is why it is the third column rather than a separate index.
CREATE INDEX IF NOT EXISTS ix_board_lookup ON board(player_key, stat_key, line);
CREATE INDEX IF NOT EXISTS ix_board_player ON board(player_key);
CREATE INDEX IF NOT EXISTS ix_board_updated ON board(updated);
"""

_write_lock = threading.Lock()
_local = threading.local()


def _connect() -> sqlite3.Connection:
    """One connection per thread.

    sqlite3 connections are not safe to share across threads, and this store is
    read from the HTTP handler threads and the repricing worker while the
    bridge writes to it from another process entirely. WAL is what makes that
    concurrency work: readers do not block the writer.
    """
    con = getattr(_local, "con", None)
    if con is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=10.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        # NORMAL rather than FULL: a crash can lose the last transaction, which
        # for a board that is re-pushed every few seconds costs nothing, and it
        # removes an fsync from the hot path.
        con.execute("PRAGMA synchronous=NORMAL")
        con.executescript(_SCHEMA)
        con.commit()
        _local.con = con
    return con


def _row_tuple(r: dict, source: str) -> tuple | None:
    """Flatten one board row. Returns None for rows we cannot key on."""
    pid = r.get("projection_id")
    player = r.get("player_display_name") or r.get("player")
    stat = r.get("stat_type")
    line = r.get("line_score")
    if pid is None or not player or not stat or line is None:
        return None
    return (
        str(pid), player, name_key(player),
        r.get("player_team") or r.get("team"),
        r.get("league"), stat, str(stat).strip().lower(), float(line),
        r.get("tier") or r.get("odds_type") or "standard",
        r.get("status"), r.get("start_time"),
        1 if r.get("is_promo") else 0, source, time.time(),
    )


def upsert(rows, source: str = "live") -> int:
    """Insert or update board rows. Returns how many were written."""
    vals = [t for t in (_row_tuple(r, source) for r in rows) if t]
    if not vals:
        return 0
    con = _connect()
    with _write_lock:
        con.executemany(
            """INSERT INTO board VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(projection_id) DO UPDATE SET
                 player=excluded.player, player_key=excluded.player_key,
                 team=excluded.team, league=excluded.league,
                 stat=excluded.stat, stat_key=excluded.stat_key,
                 line=excluded.line, tier=excluded.tier,
                 status=excluded.status, start_time=excluded.start_time,
                 is_promo=excluded.is_promo, source=excluded.source,
                 updated=excluded.updated""",
            vals)
        con.commit()
    return len(vals)


def rows_for(player: str, stat: str) -> list[sqlite3.Row]:
    """Every board row for one player and stat, any line."""
    return _connect().execute(
        "SELECT * FROM board WHERE player_key=? AND stat_key=?",
        (name_key(player), (stat or "").strip().lower())).fetchall()


def row_for(player: str, stat: str, line: float | None = None):
    """The board row behind a leg: exact line if present, else the NEAREST.

    Nearest rather than first, because the fallback fires whenever a live line
    has drifted -- most of the time in play -- and taking the first row handed a
    drifted full-game leg back a first-half row, mislabelling the league.
    """
    rows = rows_for(player, stat)
    if not rows:
        return None
    if line is None:
        return rows[0]
    return min(rows, key=lambda r: abs((r["line"] or 0.0) - line))


def stats_for(player: str, line: float | None = None) -> set[str]:
    """Stat names on the board for a player, optionally at one exact line."""
    con = _connect()
    if line is None:
        q = con.execute("SELECT DISTINCT stat FROM board WHERE player_key=?",
                        (name_key(player),))
    else:
        q = con.execute(
            "SELECT DISTINCT stat FROM board WHERE player_key=? AND line=?",
            (name_key(player), float(line)))
    return {r["stat"] for r in q.fetchall() if r["stat"]}


def import_jsonl(path: Path, source: str) -> int:
    """Load a board file into the store. Used for the daily scrape output."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return upsert(rows, source)


def stats() -> dict:
    con = _connect()
    r = con.execute(
        """SELECT COUNT(*) n, COUNT(DISTINCT player_key) players,
                  MAX(updated) newest FROM board""").fetchone()
    by_src = {x["source"]: x["n"] for x in con.execute(
        "SELECT source, COUNT(*) n FROM board GROUP BY source").fetchall()}
    return {"rows": r["n"], "players": r["players"],
            "newest_age_s": (time.time() - r["newest"]) if r["newest"] else None,
            "by_source": by_src,
            "db_mb": round(DB_PATH.stat().st_size / 1024 / 1024, 1)
            if DB_PATH.exists() else 0.0}


def prune(max_age_s: float = 36 * 3600) -> int:
    """Drop rows nothing has refreshed in a while.

    Projections disappear from the board when a game finishes, and without this
    the table would accumulate every projection ever seen. 36h keeps a full
    slate plus the next day's early postings.
    """
    con = _connect()
    with _write_lock:
        cur = con.execute("DELETE FROM board WHERE updated < ?",
                          (time.time() - max_age_s,))
        con.commit()
    return cur.rowcount


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    # One-shot migration / inspection.
    live = ROOT / "data" / "pickem_live" / "board_live.jsonl"
    snap = ROOT / "data" / "board_latest.jsonl"
    if "--import" in sys.argv:
        print(f"scrape  -> {import_jsonl(snap, 'scrape')} rows")
        print(f"live    -> {import_jsonl(live, 'live')} rows")
        print(f"pruned  -> {prune()} stale rows")
    print(json.dumps(stats(), indent=2))
