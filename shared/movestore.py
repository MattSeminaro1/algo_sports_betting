"""`line_moves` -- one row every time a line or a price actually CHANGED.

THE QUESTION THIS EXISTS FOR: how do the PrizePicks and book lines move as
game time approaches, and what happened? Answering it used to need the JSONL
archive (movement) joined to board.db (results) through DuckDB, because
SQLite cannot read the archive. Two stores, a rebuild step, and a file DBeaver
had to be pointed at separately.

The movement is computed in Elixir at match time and was only ever written to
JSONL. It can equally be written here, and then the whole question is one
live SQLite view -- see `v_edge` in shared/views.py.

WHY THIS IS SMALL. The archive keeps every OBSERVATION: the same quote
re-arrives every few seconds, so a line held for six hours is ~300 identical
rows. Measured over one real day: 269,471 observations collapse to 6,725
actual changes -- 40x. That is the whole reason this table is viable in
SQLite at all, and it loses nothing, because 300 identical rows say exactly
what one row plus the next row's timestamp says.

INSERT ONLY, NEVER UPDATE. A state's validity ends where the next state for
the same (projection_id, book) begins, which the view computes with LEAD().
Storing an explicit `last_seen` would mean an UPDATE on every observation --
270k a day rather than 6,725 -- which is the write volume this table exists to
avoid, and it would hold a write lock against the Elixir relay for no gain.

The peak real write rate measured on a live day was 0.56/sec.

WHAT IS NOT HERE: the result. `line_moves` records what was OFFERED and at
what price -- a fact, true forever. Whether the over hit is a verdict relative
to a line, and belongs in a view joined to `graded_legs`. That is the repo's
first rule (store the value, not the verdict) and the reason this table never
needs rewriting when grading changes.

A ROW WITHOUT `projection_id` CANNOT BE GRADED, AND 77,358 OF THEM WERE
DELETED ON 2026-09-23. Do not put them back.

The matcher only began emitting `projection_id` on 2026-09-19. Everything
before that -- 2026-09-12 to 09-19, 38% of the table -- also lacked
`player_id`, `stat_key`, `board_source`, both american prices, and (for 87% of
them) `start_time` and `secs_to_game`. So those rows could not be joined to
`graded_legs` by projection OR by identity, could not be re-devigged or
checked for price coherence, and carried no time-to-game. They were a book
number with a timestamp and nothing to tie it to.

THEY ARE NOT RECOVERABLE BY REPLAY, and that is the point worth knowing:
`data/events` is authoritative and still holds those days, but the ARCHIVE
lacks the fields too -- the matcher was not writing them yet -- so
run/backfill_moves.py would rebuild exactly the same unusable rows. The
watermark is MAX(first_seen), so it will not try.

The deletion cost nothing that analysis could reach and returned 100 MB
(230.8 -> 130.0). A row that cannot be tied to a projection cannot answer the
question this table exists for.
"""

from __future__ import annotations

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS line_moves(
    move_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    -- PrizePicks' own key: one per player per stat PER GAME, so it is already
    -- the game-player-stat identity and two games for one player can never
    -- merge. NULL only for a board row that predates identity resolution.
    projection_id  TEXT,
    player         TEXT,
    player_id      TEXT,
    league         TEXT,
    sport          TEXT,
    stat_key       TEXT,
    market         TEXT,
    -- board_line is the raw PrizePicks number; pp_line is the one you would
    -- actually BET, which differs whenever a flash sale replaced it.
    board_line     REAL,
    pp_line        REAL,
    tier           TEXT,
    board_source   TEXT,
    book           TEXT,
    book_line      REAL,
    -- The two prices fair_prob was devigged FROM. Keeping the derived number
    -- while discarding its inputs makes every later question about HOW it was
    -- derived unanswerable.
    over_american  INTEGER,
    under_american INTEGER,
    fair_prob      REAL,
    edge           REAL,
    pp_side        TEXT,
    start_time     TEXT,
    -- Seconds to first pitch AT THE MOMENT THIS STATE BEGAN. Negative once
    -- underway. Stamped here rather than derived later because deriving it
    -- needs the games table, which is MLB-only.
    secs_to_game   INTEGER,
    first_seen     REAL
);

-- The two access patterns: one series over time (the movement question), and
-- "what is on the board right now" (the betting question).
CREATE INDEX IF NOT EXISTS ix_line_moves_series
    ON line_moves(projection_id, book, first_seen);
CREATE INDEX IF NOT EXISTS ix_line_moves_seen
    ON line_moves(first_seen);
"""

db.register(_SCHEMA)

# The column order the positional INSERT below depends on. Elixir writes this
# same list (BoardLive.Relay.Store.record_move/2) -- a row written by either
# side is identical, the way every other shared table here already works.
COLUMNS = [
    "projection_id", "player", "player_id", "league", "sport", "stat_key",
    "market", "board_line", "pp_line", "tier", "board_source", "book",
    "book_line", "over_american", "under_american", "fair_prob", "edge",
    "pp_side", "start_time", "secs_to_game", "first_seen",
]

_INSERT = (f"INSERT INTO line_moves({', '.join(COLUMNS)}) "
           f"VALUES({', '.join('?' * len(COLUMNS))})")

# What makes two observations "the same state". Everything else (secs_to_game,
# first_seen) changes on every observation by definition, so including it would
# defeat the deduplication entirely.
STATE_FIELDS = ("pp_line", "book_line", "over_american", "under_american")


def state_of(row: dict) -> tuple:
    """The comparable state of an observation. Equal states are not re-written."""
    return tuple(row.get(f) for f in STATE_FIELDS)


def record(rows: list[dict], con=None) -> int:
    """Append changed states. The CALLER decides what changed -- see state_of.

    Deliberately not doing the change detection here: the only writer at
    volume is Elixir, which already holds the previous state per series in
    memory. Re-deriving it with a SELECT per observation would be 270k reads
    a day to avoid 6,725 writes.
    """
    if not rows:
        return 0

    # `owned` still gates the COMMIT -- a caller that passed its own
    # connection owns the transaction, and committing inside its BEGIN
    # would end it early. It no longer gates a CLOSE: db.connect() hands
    # back a thread-local CACHED connection, so closing it leaves every
    # later caller in this thread holding a closed handle. That is how
    # sync_lineups orphaned its run log for two days -- runlog._finish()
    # got the closed connection, its UPDATE raised, and _finish swallows.
    owned = con is None
    con = con or db.connect()
    con.executemany(_INSERT, [[r.get(c) for c in COLUMNS] for r in rows])
    if owned:
        con.commit()

    return len(rows)


def prune(keep_days: int = 120, con=None) -> int:
    """Drop states older than `keep_days`, returning how many went.

    Unlike `board`, this is NOT pruned aggressively: it is the movement
    history, and its whole value is being long enough to see a pattern. At the
    measured 6,725 rows a day, 120 days is about 800k rows -- tens of
    megabytes, which SQLite does not notice.
    """
    import time

    cutoff = time.time() - keep_days * 86400
    # `owned` still gates the COMMIT -- a caller that passed its own
    # connection owns the transaction, and committing inside its BEGIN
    # would end it early. It no longer gates a CLOSE: db.connect() hands
    # back a thread-local CACHED connection, so closing it leaves every
    # later caller in this thread holding a closed handle. That is how
    # sync_lineups orphaned its run log for two days -- runlog._finish()
    # got the closed connection, its UPDATE raised, and _finish swallows.
    owned = con is None
    con = con or db.connect()
    n = con.execute("DELETE FROM line_moves WHERE first_seen < ?",
                    (cutoff,)).rowcount
    if owned:
        con.commit()

    return n
