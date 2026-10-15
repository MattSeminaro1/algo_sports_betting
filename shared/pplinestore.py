"""`pp_line_history` -- one row every time a PrizePicks line appears, moves or goes.

WHY A TABLE OF ITS OWN. `board` holds the CURRENT line per projection and
overwrites it; `line_moves` is the Elixir matcher's record of PrizePicks
against a BOOK, written only for props it could match. Neither says "this
standard line opened at 24.5, went to 26.5 at 14:10 and was pulled at 19:55"
for every prop on the board, which is the question run.poll_board exists to
answer every ten minutes.

INSERT ONLY, same rule as shared/movestore.py: a state's validity ends where
the next row for the same projection_id begins. `event` is 'open' (first
sighting), 'move' (line changed), or 'pulled' (gone from the feed before its
game started), or 'return' (a line marked pulled seen again -- since
2026-10-15 05:00; before that a return was logged as another 'open').

A RETURN IS USUALLY NOT PRIZEPICKS. Measured 2026-10-15 02:00-04:40 CDT: of
3,383 pulls, 907 came back, every one at the line it left with, after 200-250
minutes away for CFB (the feed refreshes some leagues' rows that rarely
overnight; the measurement window capped what could be seen). The 2-hour
pull window is not widened for it, because the 17:00 report reads the live
union and a longer window keeps genuinely pulled lines in it. So the history
says so instead: a 'pulled' followed by a 'return' at the same line is the
feed, not a pull, and any analysis of pulls should drop those pairs.

STABLE IDS ARE WHAT MAKE THIS A SERIES. batch_pickem/parlay_board.py keys a
standard line WITHOUT its line value, so a move updates one projection rather
than retiring it for a new one; demon/goblin rungs keep the line in the id
because a ladder holds several at once, so for those a "move" reads as one
rung pulled and another opened.
"""

from __future__ import annotations

import time

from shared import db

# The first moment pull/re-open events can be trusted: 2026-10-15 02:00 CDT.
# parlay_board.PULL_AFTER_S went from 30 minutes to 2 hours at 00:04, and the
# lines the old window had wrongly removed kept coming back as `open` for up
# to ~90 minutes after that. Before it, the feed's roughly hourly refresh logged as fake pulls and
# re-opens (5,849 of the first 9,557 pulls re-opened). `move` rows are fine
# either side of it; filter pull and re-open analysis on observed_ts >= this.
RELIABLE_FROM_TS = 1792047600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pp_line_history(
    hist_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    projection_id  TEXT NOT NULL,
    source         TEXT,            -- board source that saw it (parlayapi)
    league         TEXT,
    player         TEXT,
    stat_key       TEXT,
    tier           TEXT,
    event          TEXT NOT NULL,   -- open | move | pulled | return
    line           REAL,            -- the line from this moment on (NULL when pulled)
    prev_line      REAL,
    start_time     TEXT,
    observed_ts    REAL NOT NULL,
    book_line      REAL,            -- books' consensus line that same poll
    book_p_over    REAL             -- books' P(over) AT `line` that same poll
);
CREATE INDEX IF NOT EXISTS ix_pp_line_history_series
    ON pp_line_history(projection_id, observed_ts);
CREATE INDEX IF NOT EXISTS ix_pp_line_history_seen
    ON pp_line_history(observed_ts);
"""

db.register(_SCHEMA)
# The live table predates the two book columns (added 2026-10-15).
for _col in ("book_line", "book_p_over"):
    db.ensure_column("pp_line_history", _col, "REAL")

_COLS = ("projection_id", "source", "league", "player", "stat_key", "tier",
         "event", "line", "prev_line", "start_time", "observed_ts")


def diff(previous: dict[str, dict], current: dict[str, dict],
         removed: dict[str, float | None] | None = None) -> list[dict]:
    """History rows for what changed between two polls.

    `previous` is {projection_id: {line, league, player, stat_key, tier,
    start_time}} for every row this source had LIVE before the poll (status
    not 'removed'); `current` is {projection_id: board row} from the poll
    itself. `removed` is {projection_id: line} for rows already marked
    pulled; one of those seen again is a 'return', with prev_line the line it
    left at. Pure, so the rules are testable without a database.
    """
    removed = removed or {}
    out = []
    for pid, row in current.items():
        line = row.get("line_score")
        base = {"projection_id": pid, "league": row.get("league"),
                "player": row.get("player_display_name"),
                "stat_key": (row.get("stat_type") or "").strip().lower(),
                "tier": row.get("tier"), "start_time": row.get("start_time")}
        prev = previous.get(pid)
        if prev is None and pid in removed:
            out.append({**base, "event": "return", "line": line,
                        "prev_line": removed[pid]})
        elif prev is None:
            out.append({**base, "event": "open", "line": line, "prev_line": None})
        elif prev.get("line") is not None and line != prev["line"]:
            out.append({**base, "event": "move", "line": line,
                        "prev_line": prev["line"]})
    for pid, prev in previous.items():
        if pid not in current:
            out.append({"projection_id": pid, "event": "pulled", "line": None,
                        "prev_line": prev.get("line"),
                        **{k: prev.get(k) for k in ("league", "player",
                                                    "stat_key", "tier",
                                                    "start_time")}})
    return out


def record(rows: list[dict], source: str, observed_ts: float | None = None) -> int:
    if not rows:
        return 0
    ts = time.time() if observed_ts is None else float(observed_ts)
    con = db.connect()
    with db.write_lock:
        con.executemany(
            f"INSERT INTO pp_line_history({', '.join(_COLS)}) "
            f"VALUES({', '.join('?' * len(_COLS))})",
            [tuple({**r, "source": source, "observed_ts": ts}.get(c)
                   for c in _COLS) for r in rows])
        con.commit()
    return len(rows)


# WHERE THE BOOKS WERE WHEN PRIZEPICKS MOVED. The question this table exists
# for is whether PrizePicks follows the books, and on 2026-10-15 only 91 of 653
# standard moves had any book quote nearby in line_moves -- the live app
# matches far fewer props than the poller, which prices ~7,800 a poll. So each
# poll stamps its own history rows with that poll's match: the consensus line,
# and P(over) at the PrizePicks line (the exact-line price, or the line-shift
# estimate when the books quoted another line; None when it was guarded).
# Written once, by the poll that inserted the row, so still a point-in-time
# record and not a backfill.
def annotate(observed_ts: float, matched) -> int:
    """Fill book_line / book_p_over on the rows this poll wrote."""
    by_key = {}
    for m in matched:
        p = (m.fair_prob_over if m.line_match
             else (m.shift_prob_over if m.shift_guard is None else None))
        by_key[(m.league, m.player, (m.pp_stat or "").strip().lower(),
                m.pp_tier, m.pp_line)] = (m.book_line, p)
    con = db.connect()
    rows = con.execute(
        "SELECT hist_id, league, player, stat_key, tier, line FROM "
        "pp_line_history WHERE observed_ts = ? AND line IS NOT NULL",
        (float(observed_ts),)).fetchall()
    upd = [(*by_key[k], r[0]) for r in rows
           if (k := (r[1], r[2], r[3], r[4], r[5])) in by_key]
    if upd:
        with db.write_lock:
            con.executemany("UPDATE pp_line_history SET book_line = ?, "
                            "book_p_over = ? WHERE hist_id = ?", upd)
            con.commit()
    return len(upd)


def prune(keep_days: int = 120) -> int:
    """Same horizon as line_moves: long enough to see a pattern."""
    cutoff = time.time() - keep_days * 86400
    con = db.connect()
    with db.write_lock:
        n = con.execute("DELETE FROM pp_line_history WHERE observed_ts < ?",
                        (cutoff,)).rowcount
        con.commit()
    return n
