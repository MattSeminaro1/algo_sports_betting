"""Raw two-sided book quotes, one row per (player, market, line, book).

WHY RAW AND NOT THE MEDIAN
--------------------------
`matched_latest.jsonl` stores what the matcher concluded -- a `fair_prob_over`,
an `n_books` count and a list of book NAMES -- and throws the prices away. That
was found the hard way: asked to show the odds each book was posting, the file
that should have had them could not, because it had already medianed them into
one number at write time.

What is lost with them: recomputing dispersion a different way, dropping a book
judged unreliable, asking whether one book is consistently late or consistently
wide, and any backtest of "what if only these two books counted". Every one of
those questions needs the quote, not the conclusion.

So the store keeps the American prices exactly as the book posted them. The
median is a view over this table, computed at read time, and cheap: a rung is a
GROUP BY over a handful of rows.

CURRENT STATE, NOT TICK HISTORY
-------------------------------
One row per (player, market, line, book), upserted. This is a snapshot of what
every book is showing right now, which is what pricing a slip needs and what a
restart needs to come back without paying for a reseed.

Tick history belongs in `shared/eventlog.py`, which already exists for exactly
that, is append-only and crash-safe, and orders replay by ingest_ts. Duplicating
it here would give a second, worse answer to a solved problem. (The ParlayAPI
stream is not yet wired into the eventlog -- `run/collect.py` logs only Kalshi
and DKeX. That is the natural follow-on.)

TWO TIMESTAMPS, FOR THE REASON envelope.py GIVES
------------------------------------------------
`ingest_ts` is when we received it; `source_ts` is when the book priced it.
The feed hands us `price_age_s` at delivery, which the in-memory store kept
verbatim -- so a quote that arrived ten minutes ago still reported the age it
had on arrival, and the age column, which the live UI treats as the number that
decides whether an in-play quote means anything, silently froze.

Storing the derived `source_ts` instead makes age a subtraction against now,
correct however long the row sits.
"""

from __future__ import annotations

import time

from shared import db
from shared.names import name_key

_SCHEMA = """
-- WITHOUT ROWID: the primary key IS the identity of a quote, and every read is
-- a prefix scan of it (player+market, then line). A rowid table would keep a
-- second copy of the same columns in an index for nothing.
CREATE TABLE IF NOT EXISTS quotes(
    player_key     TEXT NOT NULL,
    market         TEXT NOT NULL,
    line           REAL NOT NULL,
    book           TEXT NOT NULL,
    player         TEXT,
    over_american  REAL,
    under_american REAL,
    sport          TEXT,
    commence_time  TEXT,
    source_ts      REAL,
    ingest_ts      REAL NOT NULL,
    PRIMARY KEY(player_key, market, line, book)
) WITHOUT ROWID;
-- Pruning and staleness reporting scan by recency; nothing else needs an index,
-- since the primary key already covers every lookup this store serves.
CREATE INDEX IF NOT EXISTS ix_quotes_ingest ON quotes(ingest_ts);
"""

db.register(_SCHEMA)

_COLS = ("player_key", "market", "line", "book", "player", "over_american",
         "under_american", "sport", "commence_time", "source_ts", "ingest_ts")


def row_tuple(q: dict, sport: str | None = None,
              now: float | None = None) -> tuple | None:
    """Flatten one quote. None for rows that cannot be keyed or devigged.

    A one-sided quote is refused here rather than stored and filtered later:
    it cannot be devigged, so it is not a price, and letting it into the table
    would put rows in `n_books` counts that no rung can use.

    An explicit `source_ts` on the row WINS over `price_age_s`. It has to: a
    caller holding quotes in memory has already resolved the age once, and
    recomputing from a `price_age_s` that is no longer on the row silently
    restamps every quote with the time it happened to be written. That bug shipped
    and made all 4,709 stored quotes report as seconds old regardless of when the
    book actually priced them -- the dangerous direction, since the age column is
    what the live UI uses to decide whether an in-play quote means anything.
    """
    player, market, book = q.get("player"), q.get("market"), q.get("book")
    line, over, under = q.get("line"), q.get("over_american"), q.get("under_american")
    if not player or not market or not book or line is None:
        return None
    if over is None or under is None:
        return None
    now = time.time() if now is None else now
    # An explicitly-None source_ts means "we know we do not know when this was
    # priced" and is preserved as NULL, so the age column reads as unknown
    # rather than as fresh. Only an ABSENT key falls through to price_age_s.
    if "source_ts" in q:
        src = q["source_ts"]
    else:
        age = q.get("price_age_s")
        src = (now - float(age)) if age is not None else now
    return (name_key(player), market, float(line), str(book), player,
            float(over), float(under), sport, q.get("commence_time"),
            float(src) if src is not None else None, now)


def upsert(quotes, sport: str | None = None) -> int:
    """Insert or update quotes. Returns how many rows were written."""
    now = time.time()
    vals = [t for t in (row_tuple(q, sport, now) for q in quotes) if t]
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            f"""INSERT INTO quotes({','.join(_COLS)})
                VALUES({','.join('?' * len(_COLS))})
                ON CONFLICT(player_key, market, line, book) DO UPDATE SET
                  player=excluded.player,
                  over_american=excluded.over_american,
                  under_american=excluded.under_american,
                  sport=COALESCE(excluded.sport, quotes.sport),
                  commence_time=excluded.commence_time,
                  source_ts=excluded.source_ts,
                  ingest_ts=excluded.ingest_ts""",
            vals)
        con.commit()
    return len(vals)


def quotes_for(player: str, market: str,
               max_age_s: float | None = None) -> list[dict]:
    """Every book's current quote for one player and market.

    `age_seconds` is computed against now, not stored: see the module docstring.
    """
    rows = db.connect().execute(
        "SELECT * FROM quotes WHERE player_key=? AND market=? ORDER BY line, book",
        (name_key(player), market)).fetchall()
    now = time.time()
    out = []
    for r in rows:
        age = now - r["source_ts"] if r["source_ts"] is not None else None
        if max_age_s is not None and age is not None and age > max_age_s:
            continue
        out.append({"book": r["book"], "line": r["line"],
                    "over_american": r["over_american"],
                    "under_american": r["under_american"],
                    "age_seconds": age,
                    "commence_time": r["commence_time"],
                    "ingest_age_s": now - r["ingest_ts"]})
    return out


def sport_coverage(max_age_s: float) -> dict[str, int]:
    """Rows per sport written within `max_age_s`.

    This is what decides whether a restart has to pay for a REST reseed, and it
    is keyed on ingest_ts, NOT source_ts. The question is "was something
    maintaining this store until moments ago", not "are the prices fresh": a
    line no book has moved in an hour has an hour-old source_ts and is still
    the current price. Measured on one REST pull, quote ages ran from 490s to
    3535s, so judging warmth by source_ts would re-buy prices identical to the
    ones already held.
    """
    cutoff = time.time() - max_age_s
    return {r["sport"] or "?": r["n"] for r in db.connect().execute(
        "SELECT sport, COUNT(*) n FROM quotes WHERE ingest_ts >= ? GROUP BY sport",
        (cutoff,)).fetchall()}


def all_quotes(max_age_s: float | None = None) -> list[dict]:
    """Every quote in the store, for warming an in-memory cache on start.

    `max_age_s` bounds ingest_ts for the reason `sport_coverage` gives.
    """
    con = db.connect()
    if max_age_s is None:
        rows = con.execute("SELECT * FROM quotes").fetchall()
    else:
        rows = con.execute("SELECT * FROM quotes WHERE ingest_ts >= ?",
                           (time.time() - max_age_s,)).fetchall()
    now = time.time()
    return [{"player_key": r["player_key"], "market": r["market"],
             "book": r["book"], "line": r["line"], "player": r["player"],
             "over_american": r["over_american"],
             "under_american": r["under_american"],
             "sport": r["sport"], "commence_time": r["commence_time"],
             "age_seconds": (now - r["source_ts"]
                             if r["source_ts"] is not None else None)}
            for r in rows]


def prune(max_age_s: float = 36 * 3600) -> int:
    """Drop quotes nothing has refreshed in a while.

    Same 36h as the board: a full slate plus the next day's early postings.
    Without it the table keeps every line every book ever posted.
    """
    con = db.connect()
    with db.write_lock:
        cur = con.execute("DELETE FROM quotes WHERE ingest_ts < ?",
                          (time.time() - max_age_s,))
        con.commit()
    return cur.rowcount


def stats() -> dict:
    con = db.connect()
    r = con.execute(
        """SELECT COUNT(*) n, COUNT(DISTINCT player_key) players,
                  COUNT(DISTINCT book) books, MAX(ingest_ts) newest
           FROM quotes""").fetchone()
    by_book = {x["book"]: x["n"] for x in con.execute(
        "SELECT book, COUNT(*) n FROM quotes GROUP BY book ORDER BY n DESC"
    ).fetchall()}
    return {"rows": r["n"], "players": r["players"], "books": r["books"],
            "newest_age_s": (time.time() - r["newest"]) if r["newest"] else None,
            "by_book": by_book, "by_sport": sport_coverage(24 * 3600),
            "db_mb": db.db_mb()}


if __name__ == "__main__":
    import json
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    if "--prune" in sys.argv:
        print(f"pruned -> {prune()} stale quotes")
    if "--checkpoint" in sys.argv:
        print(f"checkpoint -> {json.dumps(db.checkpoint())}")
    print(json.dumps(stats(), indent=2))
