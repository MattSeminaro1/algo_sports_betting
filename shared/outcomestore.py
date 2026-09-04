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
SELECT b.projection_id, b.player, b.player_id, b.league, b.stat, b.stat_key,
       b.line, b.tier, o.value, o.source, g.commence_time, b.updated
FROM board b
JOIN outcomes o ON o.player_id = b.player_id
               AND o.game_id  = b.game_id
               AND o.stat_key = b.stat_key
JOIN games g ON g.game_id = b.game_id
WHERE b.player_id IS NOT NULL AND b.game_id IS NOT NULL
  AND b.updated < CAST(strftime('%s', g.commence_time) AS REAL)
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
