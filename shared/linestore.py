"""Closing lines: what the sportsbooks said, frozen at first pitch.

WHAT WAS BEING THROWN AWAY
--------------------------
Every daily run matched the PrizePicks board against 3 books and wrote
`matched_latest.jsonl` -- the devigged consensus probability, the book's line,
the dispersion across books, and the PrizePicks line beside it. Then the next
run overwrote the file.

That is the most valuable row in the system. A sportsbook's devigged line is
the closest thing to a true probability anyone can buy, and the whole thesis of
this project is that a PrizePicks line which disagrees with it is an edge.
Discarding it daily meant that thesis could never be tested on more than one
slate at a time.

THE CLOSING LINE, AND WHY IT FREEZES
------------------------------------
One row per (game, player, stat), updated as long as the game has not started
and refused afterwards. The last pre-game write is therefore the closing line
-- the sharpest number the market produced, and the standard benchmark for
whether a bet had value.

The freeze is the correctness property, not an optimisation. An in-play quote
is priced with the outcome partly known: a batter already 2-for-2 is quoted
differently, and letting that overwrite the pre-game number would make the book
look clairvoyant and every "beat the closing line" measurement worthless. Same
family of bug as grading a board row scraped after tip.

WHAT IT IS FOR
--------------
Two questions, neither answerable before:

  * are the books calibrated? Bucket fair_prob_over and compare to the rate
    those legs actually hit. If they are, book probability is usable as truth.
  * does PrizePicks disagree with them profitably? pp_line against book_line on
    the same player and stat, graded by what happened.
"""

from __future__ import annotations

import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS closing_lines(
    game_id        TEXT NOT NULL,
    player_id      TEXT NOT NULL,
    stat_key       TEXT NOT NULL,   -- PrizePicks stat, lowercased: joins the
                                    -- board and outcomes without translation
    market         TEXT,            -- canonical book market key
    book_line      REAL,
    fair_prob_over REAL,            -- devigged consensus across books
    n_books        INTEGER,
    dispersion     REAL,            -- spread across books; a consensus of one
                                    -- wide pair is not a consensus
    pp_line        REAL,            -- what PrizePicks showed at the same moment
    pp_tier        TEXT,
    line_match     INTEGER,         -- 1 when the book priced the SAME line, so
                                    -- the devig is valid AT that line
    commence_time  TEXT,
    observed_ts    REAL NOT NULL,   -- when this quote was taken; always
                                    -- pre-game, by construction
    shift_prob_over REAL,           -- P(over) AT pp_line when the books quoted
    shift_method   TEXT,            -- only other lines: batch_pickem/line_shift
    shift_sd       REAL,
    shift_guard    TEXT,            -- why not to trust it; NULL = passed
    PRIMARY KEY(game_id, player_id, stat_key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_closing_player ON closing_lines(player_id, stat_key);
CREATE INDEX IF NOT EXISTS ix_closing_game ON closing_lines(game_id);
"""

db.register(_SCHEMA)

# P(over) AT pp_line when the books quoted only other lines -- the forward
# record batch_pickem/line_shift.calibration() grades. Added 2026-10-14; NULL
# on every row before that, and on every line_match row. In _SCHEMA for a fresh
# database; ensure_column for the live one, which predates them.
for _col, _decl in (("shift_prob_over", "REAL"), ("shift_method", "TEXT"),
                    ("shift_sd", "REAL"), ("shift_guard", "TEXT")):
    db.ensure_column("closing_lines", _col, _decl)

_COLS = ("game_id", "player_id", "stat_key", "market", "book_line",
         "fair_prob_over", "n_books", "dispersion", "pp_line", "pp_tier",
         "line_match", "commence_time", "observed_ts", "shift_prob_over",
         "shift_method", "shift_sd", "shift_guard")


def record_many(rows, observed_ts: float | None = None) -> dict:
    """Upsert closing lines, refusing any quote taken after its game started.

    `observed_ts` is WHEN THE QUOTE WAS TAKEN, defaulting to now.

    The comparison is observed_ts against first pitch, NOT now against first
    pitch. Those coincide for a live run and diverge completely for a backfill:
    a match file written at 17:00 for an 18:40 game holds perfectly good
    pre-game quotes, and testing `now` would refuse every one of them the
    moment the game ended. Same distinction boardstore.upsert draws, for the
    same reason -- what matters is when we knew it, never when we filed it.

    Returns {"written": n, "frozen": n}. `frozen` counts rows declined because
    the quote postdates first pitch: not an error, and the number to watch. It
    should be near zero on a job that runs before the games and near total on
    one that does not.
    """
    observed_ts = time.time() if observed_ts is None else float(observed_ts)
    vals, frozen = [], 0
    for r in rows:
        gid, pid = r.get("game_id"), r.get("player_id")
        stat = (r.get("stat_key") or "").strip().lower()
        if not gid or not pid or not stat:
            continue
        ts = _commence_epoch(r.get("commence_time"))
        if ts is not None and observed_ts >= ts:
            frozen += 1
            continue
        vals.append((gid, pid, stat, r.get("market"), r.get("book_line"),
                     r.get("fair_prob_over"), r.get("n_books"),
                     r.get("dispersion"), r.get("pp_line"), r.get("pp_tier"),
                     1 if r.get("line_match") else 0, r.get("commence_time"),
                     observed_ts, r.get("shift_prob_over"),
                     r.get("shift_method"), r.get("shift_sd"),
                     r.get("shift_guard")))
    if vals:
        con = db.connect()
        with db.write_lock:
            con.executemany(
                f"""INSERT INTO closing_lines({','.join(_COLS)})
                    VALUES({','.join('?' * len(_COLS))})
                    ON CONFLICT(game_id, player_id, stat_key) DO UPDATE SET
                      market=excluded.market, book_line=excluded.book_line,
                      fair_prob_over=excluded.fair_prob_over,
                      n_books=excluded.n_books, dispersion=excluded.dispersion,
                      pp_line=excluded.pp_line, pp_tier=excluded.pp_tier,
                      line_match=excluded.line_match,
                      commence_time=excluded.commence_time,
                      observed_ts=excluded.observed_ts,
                      shift_prob_over=excluded.shift_prob_over,
                      shift_method=excluded.shift_method,
                      shift_sd=excluded.shift_sd,
                      shift_guard=excluded.shift_guard""",
                vals)
            con.commit()
    return {"written": len(vals), "frozen": frozen}


def _commence_epoch(iso) -> float | None:
    if not iso:
        return None
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(iso).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


# Book probability joined to what happened. Requires line_match: a devig is
# only valid AT the line the book priced, so comparing a book's 1.5 to a
# PrizePicks 6.5 and calling the result a probability for 6.5 is nonsense.
#
# ONE OUTCOME ROW PER CLOSING LINE. `outcomes` is keyed by source as well, so
# a stat observed by both the box score and Kalshi joins TWICE -- and every
# consumer here counts legs: run.measure buckets them for calibration and
# computes a Brier score over them. A leg with two feeds would carry double
# weight in both, which is the same "big pile of legs from almost no games"
# error this module's callers are built to refuse, arriving through the join
# instead of through the sample.
def _graded_lines_sql() -> str:
    from shared import outcomestore

    return f"""
SELECT c.game_id, c.player_id, c.stat_key, c.book_line, c.fair_prob_over,
       c.n_books, c.dispersion, c.pp_line, c.pp_tier, o.value
FROM closing_lines c
JOIN outcomes o ON o.game_id = c.game_id AND o.player_id = c.player_id
               AND o.stat_key = c.stat_key
               AND {outcomestore.best_source_clause(
                   'o', 'c.game_id', 'c.player_id', 'c.stat_key')}
WHERE c.fair_prob_over IS NOT NULL
"""


def graded_lines(limit: int = 500_000, line_matched_only: bool = True) -> list:
    """Closing book probabilities beside the actual result.

    `line_matched_only` keeps only rows where the book priced the SAME line
    PrizePicks offered. Required for CALIBRATION -- a devig is a probability at
    the line it was taken at, so checking a book's 1.5 against a 6.5 result is
    meaningless -- and fatal for the DISAGREEMENT test, which by definition
    needs the rows where the two lines differ. Asking for both from one filtered
    query is how that section came out reporting "0 lines differ of 112": the
    filter had already excluded every case it existed to find.
    """
    from shared import outcomestore  # noqa: F401  -- registers `outcomes`

    sql = _graded_lines_sql()
    if line_matched_only:
        sql += " AND c.line_match = 1"
    return db.connect().execute(sql + " LIMIT ?", (limit,)).fetchall()


def stats() -> dict:
    con = db.connect()
    r = con.execute(
        """SELECT COUNT(*) n, COUNT(DISTINCT game_id) games,
                  COUNT(DISTINCT player_id) players,
                  SUM(line_match) matched
           FROM closing_lines""").fetchone()
    return {"lines": r["n"], "games": r["games"], "players": r["players"],
            "line_matched": r["matched"] or 0}
