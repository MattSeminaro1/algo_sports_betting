"""What actually happened: the observed value of a stat in a finished game.

THE VALUE, NEVER THE VERDICT
----------------------------
One row holds `Busch, hits, 2` -- not `won` or `lost`. This is the single
decision the whole archive turns on.

Store the value and every line grades retroactively: both sides, every rung of
the PrizePicks ladder, demon and goblin tiers, and any grading rule invented
later. Store a verdict and the information is gone -- you can never re-ask what
would have happened at 1.5 when you recorded the outcome of a bet at 2.5, and
no amount of later cleverness recovers it. `settle_board.py` already gets this
right by reading Kalshi's expiration_value ("Samuel Basallo: 0 total bases");
this is that idea given a table and a stable key.

KEYED BY IDENTITY, NOT NAMES
----------------------------
(game_id, player_id) come from shared/identity.py, so a join to the board is
exact by construction. Nothing here fuzzy-matches a name -- see that module for
why "Will Smith" makes name-keyed joins unsafe.

ONE ROW PER SOURCE, ON PURPOSE
------------------------------
`source` is in the primary key, so MLB's box score and Kalshi's settlement of
the same stat both persist rather than one overwriting the other. Two
independent observers of one number are the cheapest parser test that exists:
when they disagree, one of them is broken, and `disagreements()` finds it
without anybody having to suspect it first. `value_for` picks by SOURCE_RANK
when a single answer is wanted.

POINT-IN-TIME
-------------
Nothing here is safe to join to a board row without bounding it by the game's
start. An outcome is the most contaminating column in the database: joined
carelessly it hands a backtest the answer. Use `graded_legs()`, or copy the
`b.ingest_ts < g.commence_time` clause it carries.
"""

from __future__ import annotations

import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outcomes(
    game_id    TEXT NOT NULL,
    player_id  TEXT NOT NULL,
    stat_key   TEXT NOT NULL,     -- lowercased PrizePicks stat: 'total bases'
    source     TEXT NOT NULL,     -- mlb_statsapi | kalshi | ...
    value      REAL NOT NULL,     -- the observed number. NEVER a win/loss.
    settled_ts REAL,              -- when the SOURCE says it settled (may be
                                  -- NULL: a box score carries no end time)
    ingest_ts  REAL NOT NULL,     -- when we wrote it, for lookahead discipline
    PRIMARY KEY(game_id, player_id, stat_key, source)
) WITHOUT ROWID;
-- Grading walks a whole game at once; disagreement checks walk the key.
CREATE INDEX IF NOT EXISTS ix_outcomes_game ON outcomes(game_id);
CREATE INDEX IF NOT EXISTS ix_outcomes_player ON outcomes(player_id, stat_key);
"""

db.register(_SCHEMA)

# ---------------------------------------------------------------------------
# THE GRADED ARCHIVE, MATERIALISED
#
# This table exists because the first version did not have it, and the archive
# was silently destroyed every evening.
#
# `graded_legs` was a VIEW joining `board` to `outcomes`. But `board` is not
# history -- it is a current-state cache, and batch_pickem/scrape.py calls
# boardstore.prune() on every run: DELETE FROM board WHERE updated < 36h ago.
# So each 17:00 scrape deleted the rows the view depended on, and a query that
# had returned 31,521 legs the day before returned 0, with nothing anywhere
# reporting an error. The counts in `outcomes` kept climbing the whole time,
# which made it look healthy.
#
# The lesson is not "do not prune". Pruning is right for a live board cache.
# The mistake was building a permanent record on top of a table whose contract
# is explicitly temporary.
#
# So grading is captured into an immutable fact table while the board still
# holds the rows, and never deleted. It is append-only and idempotent:
# re-running costs nothing and cannot corrupt what is already there.
#
# It is also fully rebuildable -- `run.backfill` re-derives it from data/raw,
# which is why those payloads are the most protected thing in the backup.
# ---------------------------------------------------------------------------

_GRADED_SCHEMA = """
CREATE TABLE IF NOT EXISTS graded_legs(
    projection_id  TEXT PRIMARY KEY,   -- PrizePicks' own id for one offered line
    game_id        TEXT NOT NULL,
    player_id      TEXT NOT NULL,
    stat_key       TEXT NOT NULL,
    league         TEXT,
    player         TEXT,               -- denormalised on purpose: this is an
    team           TEXT,               -- immutable fact row, and the identity
    stat           TEXT,               -- tables it came from can be repaired
    line           REAL NOT NULL,      -- later without rewriting history
    tier           TEXT,
    value          REAL NOT NULL,
    outcome_source TEXT,
    over_hit       INTEGER NOT NULL,
    is_push        INTEGER NOT NULL,
    commence_time  TEXT,
    game_date      TEXT,
    board_seen_ts  REAL NOT NULL,      -- when the line was observed, PRE-GAME
    graded_ts      REAL NOT NULL,
    -- Which sides the board allowed. `over_hit` is the rate the OVER landed,
    -- which is the rate YOUR BET landed only when the over was takeable -- so
    -- without this the tier rates blend populations. Demons split on it into
    -- over-only (over hits 9.1%) and both-sides (27.7%), and two thirds of
    -- this table is demons.
    wager_sides    TEXT
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_graded_game ON graded_legs(game_id);
CREATE INDEX IF NOT EXISTS ix_graded_player ON graded_legs(player_id, stat_key);
CREATE INDEX IF NOT EXISTS ix_graded_date ON graded_legs(game_date);
CREATE INDEX IF NOT EXISTS ix_graded_tier ON graded_legs(tier, stat_key);
"""

db.register(_GRADED_SCHEMA)
# The live table predates this column. Backfilled by settle_outcomes from the
# board rows that are still present; older legs whose board rows have been
# pruned keep NULL, which reads correctly as "the side was never captured".
db.ensure_column("graded_legs", "wager_sides", "TEXT")

# The live join, run while `board` still holds the rows. Same lookahead clause
# as before -- a board row refreshed DURING a game was priced against an
# outcome that had already happened.
_MATERIALISE_SQL = """
INSERT OR IGNORE INTO graded_legs
SELECT
    b.projection_id, b.game_id, b.player_id, b.stat_key, b.league, b.player,
    t.name, b.stat, b.line, b.tier, o.value, o.source,
    CASE WHEN o.value > b.line THEN 1 ELSE 0 END,
    CASE WHEN o.value = b.line THEN 1 ELSE 0 END,
    g.commence_time, date(g.commence_time), b.updated, ?, b.wager_sides
FROM board b
JOIN outcomes o ON o.player_id = b.player_id
               AND o.game_id  = b.game_id
               AND o.stat_key = b.stat_key
JOIN games g   ON g.game_id = b.game_id
LEFT JOIN players p ON p.player_id = b.player_id
LEFT JOIN teams   t ON t.team_id  = p.team_id
WHERE b.player_id IS NOT NULL
  AND b.game_id  IS NOT NULL
  AND b.updated < CAST(strftime('%s', g.commence_time) AS REAL)
"""


# Ground truth can be corrected: a box score is amended, or a disputed stat is
# resolved in favour of the other source. What must NEVER change is the
# pre-game record -- the line offered and when we saw it. So the outcome is
# refreshed and the observation is not.
_REFRESH_SQL = """
UPDATE graded_legs AS gl
SET value = (SELECT o.value FROM outcomes o
             WHERE o.game_id = gl.game_id AND o.player_id = gl.player_id
               AND o.stat_key = gl.stat_key
             ORDER BY CASE o.source WHEN 'mlb_statsapi' THEN 0
                                    WHEN 'kalshi' THEN 2 ELSE 1 END
             LIMIT 1),
    over_hit = CASE WHEN (SELECT o.value FROM outcomes o
                          WHERE o.game_id = gl.game_id
                            AND o.player_id = gl.player_id
                            AND o.stat_key = gl.stat_key LIMIT 1) > gl.line
                    THEN 1 ELSE 0 END,
    is_push  = CASE WHEN (SELECT o.value FROM outcomes o
                          WHERE o.game_id = gl.game_id
                            AND o.player_id = gl.player_id
                            AND o.stat_key = gl.stat_key LIMIT 1) = gl.line
                    THEN 1 ELSE 0 END
WHERE EXISTS (SELECT 1 FROM outcomes o
              WHERE o.game_id = gl.game_id AND o.player_id = gl.player_id
                AND o.stat_key = gl.stat_key AND o.value <> gl.value)
"""


# Fill wager_sides on legs archived before the column existed, from whatever
# board rows are still present. Separate from _REFRESH_SQL because that one is
# about CORRECTING an outcome, and this is about a field that was never
# captured -- conflating them would let a board row rewrite a graded result.
#
# Only fills NULLs. The board is pruned at 36h, so this reaches recent legs
# only; older ones keep NULL, which reads correctly as "never captured" rather
# than being guessed at.
_BACKFILL_SIDES_SQL = """
UPDATE graded_legs AS gl
SET wager_sides = (SELECT b.wager_sides FROM board b
                   WHERE b.projection_id = gl.projection_id)
WHERE gl.wager_sides IS NULL
  AND EXISTS (SELECT 1 FROM board b
              WHERE b.projection_id = gl.projection_id
                AND b.wager_sides IS NOT NULL)
"""


def materialize_graded() -> int:
    """Capture every gradeable board line into the permanent archive.

    Additive and idempotent -- safe to run as often as you like. Returns how
    many legs were NEWLY captured; corrections are applied silently.

    Must run while the board still holds the rows: after settlement and before
    the next scrape prunes them. run.backfill and run.settle_outcomes both
    call it.
    """
    from shared import boardstore  # noqa: F401 -- registers `board`

    con = db.connect()
    with db.write_lock:
        n = con.execute(_MATERIALISE_SQL, (time.time(),)).rowcount
        # A corrected box score should reach the archive. The pre-game line and
        # the time we saw it are deliberately untouched -- those are what the
        # row exists to preserve, and rewriting them would let a late refresh
        # launder a post-game price into history.
        con.execute(_REFRESH_SQL)
        con.execute(_BACKFILL_SIDES_SQL)
        con.commit()
    return n

# Lower wins in value_for(). An official league feed IS the box score; Kalshi's
# expiration_value is a human-readable string someone parsed, so it ranks below
# the source it was derived from -- while still being kept, because it is the
# cross-check.
SOURCE_RANK = {
    "mlb_statsapi": 0,
    "nhl_api": 0,
    "nfl_api": 0,
    "espn": 1,
    "kalshi": 2,
}
UNKNOWN_RANK = 5


def _rank(source: str) -> int:
    return SOURCE_RANK.get(source, UNKNOWN_RANK)


def record(game_id: str, player_id: str, stat_key: str, value: float,
           source: str, settled_ts: float | None = None) -> bool:
    """Write one observed value. Returns False when the row is unusable."""
    return record_many([{
        "game_id": game_id, "player_id": player_id, "stat_key": stat_key,
        "value": value, "source": source, "settled_ts": settled_ts,
    }]) == 1


def record_many(rows) -> int:
    """Batch upsert. Rows missing any key field are dropped, not guessed."""
    now = time.time()
    vals = []
    for r in rows:
        gid, pid = r.get("game_id"), r.get("player_id")
        stat, src = (r.get("stat_key") or "").strip().lower(), r.get("source")
        v = r.get("value")
        if not gid or not pid or not stat or not src or v is None:
            continue
        vals.append((gid, pid, stat, src, float(v), r.get("settled_ts"), now))
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            """INSERT INTO outcomes VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(game_id, player_id, stat_key, source) DO UPDATE SET
                 value=excluded.value, settled_ts=excluded.settled_ts,
                 ingest_ts=excluded.ingest_ts""",
            vals)
        con.commit()
    return len(vals)


def value_for(game_id: str, player_id: str, stat_key: str,
              source: str | None = None) -> float | None:
    """The observed value, from the highest-ranked source that has one."""
    con = db.connect()
    if source:
        r = con.execute(
            """SELECT value FROM outcomes
               WHERE game_id=? AND player_id=? AND stat_key=? AND source=?""",
            (game_id, player_id, (stat_key or "").strip().lower(),
             source)).fetchone()
        return r["value"] if r else None
    rows = con.execute(
        """SELECT source, value FROM outcomes
           WHERE game_id=? AND player_id=? AND stat_key=?""",
        (game_id, player_id, (stat_key or "").strip().lower())).fetchall()
    if not rows:
        return None
    return min(rows, key=lambda r: _rank(r["source"]))["value"]


def grade(game_id: str, player_id: str, stat_key: str, line: float,
          side: str) -> str | None:
    """'win' / 'loss' / 'push' for one leg, or None when nothing is settled.

    The grading rule lives in batch_pickem.pushes, which already knows that
    over and under are not symmetric at a whole-number line. This function
    only supplies the value -- which is the whole point of storing values.
    """
    from batch_pickem.pushes import outcome

    v = value_for(game_id, player_id, stat_key)
    if v is None:
        return None
    return outcome(v, float(line), side, stat_key)


def disagreements(tolerance: float = 0.0) -> list[dict]:
    """Keys where two sources report different values.

    Nothing else in the system can find a broken parser this cheaply: the two
    feeds are independent, so a mismatch is a bug in one of them and never a
    property of the game.
    """
    rows = db.connect().execute(
        """SELECT game_id, player_id, stat_key,
                  MIN(value) AS lo, MAX(value) AS hi, COUNT(*) AS n
           FROM outcomes
           GROUP BY game_id, player_id, stat_key
           HAVING n > 1 AND (hi - lo) > ?""", (tolerance,)).fetchall()
    out = []
    for r in rows:
        srcs = db.connect().execute(
            """SELECT source, value FROM outcomes
               WHERE game_id=? AND player_id=? AND stat_key=?
               ORDER BY source""",
            (r["game_id"], r["player_id"], r["stat_key"])).fetchall()
        out.append({"game_id": r["game_id"], "player_id": r["player_id"],
                    "stat_key": r["stat_key"], "spread": r["hi"] - r["lo"],
                    "values": {s["source"]: s["value"] for s in srcs}})
    return out


# The join every backtest needs, with the clause every backtest forgets.
#
# `b.updated < g_commence` is not a detail: without it a board row scraped
# DURING or AFTER a game -- which happens on every live refresh -- is priced
# against an outcome that had already occurred. The result is a model that
# looks brilliant in testing and loses money in production, and the failure is
# invisible because the arithmetic is all correct.
GRADED_LEGS_SQL = """
SELECT projection_id, player, player_id, league, team, stat, stat_key,
       line, tier, value, outcome_source AS source, commence_time,
       board_seen_ts AS updated, game_id, game_date, over_hit, is_push,
       -- Without this every consumer sees `tier` and no side, which is the
       -- blended number: demons read 19.4%, an average of an over-only
       -- population at 9.1% and a both-sides one at 27.7% describing neither.
       wager_sides
FROM graded_legs
"""


def graded_legs(limit: int = 1000) -> list:
    """Board rows joined to what happened, excluding any priced after tip.

    Returns raw rows; call `batch_pickem.pushes.outcome` on (value, line, side)
    for a verdict. Requires the board to have been written through the identity
    layer -- until then this returns nothing, which is the correct answer
    rather than a wrong one.
    """
    # Imported here rather than at module scope so this store stays importable
    # on its own, while the join can still assume every table it names exists:
    # schemas register on import, and a missing one is an OperationalError
    # rather than an empty result.
    from shared import boardstore, identity  # noqa: F401

    return db.connect().execute(GRADED_LEGS_SQL + " LIMIT ?",
                                (limit,)).fetchall()


def stats() -> dict:
    con = db.connect()
    row = con.execute(
        """SELECT COUNT(*) AS n, COUNT(DISTINCT game_id) AS games,
                  COUNT(DISTINCT player_id) AS players,
                  COUNT(DISTINCT stat_key) AS stats FROM outcomes""").fetchone()
    by_source = {r["source"]: r["n"] for r in con.execute(
        "SELECT source, COUNT(*) AS n FROM outcomes GROUP BY source")}
    return {"outcomes": row["n"], "games": row["games"],
            "players": row["players"], "stat_keys": row["stats"],
            "by_source": by_source}
