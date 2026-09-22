"""`lineups` -- who is actually starting today, written for Elixir to read.

THE QUESTION IT ANSWERS: is this player in tonight's posted lineup? A prop on
a player who gets scratched is not a bet with bad odds, it is not a bet at all
-- the leg voids and the entry re-prices a size down, which is a different
outcome from the one every EV number here describes.

batch_pickem/lineups.py already fetches this from MLB's free feed, but it
returns an in-process dataclass: the batch report can see it and the live app
cannot. The Elixir side has no MLB Stats client and should not grow one, so
the fetch stays in Python and the ANSWER lands in board.db, which both sides
already read.

MLB ONLY, for the same reason `games` is: run/sync_games.py is the only
schedule client in the repo. An NFL prop is therefore never "unconfirmed"
here -- it is unknowable, which is a different thing and must not be reported
as the same. Absence of a row means "no lineup posted for this league or not
yet", never "benched"; see BoardLive.Lineups for how that distinction is kept
on the reading side.

POSTED LINEUPS CHANGE. A lineup posted at noon is not final; scratches happen
up to first pitch. Rows carry `updated` so a reader can tell how stale the
confirmation is, and the sync job is meant to run repeatedly through the
afternoon rather than once.
"""

from __future__ import annotations

import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lineups(
    game_date   TEXT NOT NULL,
    player_key  TEXT NOT NULL,
    -- 'hitter' (in a posted batting order) or 'pitcher' (a probable starter).
    -- Kept apart because they are confirmed by different evidence: a posted
    -- lineup is near-certain, a probable pitcher is an announcement.
    role        TEXT NOT NULL,
    team        TEXT,
    -- Batting-order slot 1-9, NULL for pitchers. This is the conditioning
    -- information a raw distribution lacks: slot sets expected plate
    -- appearances, and a 9th-hitter prop is a different bet from a leadoff
    -- one at the same line.
    slot        INTEGER,
    expected_pa REAL,
    updated     REAL NOT NULL,
    PRIMARY KEY (game_date, player_key)
);

CREATE INDEX IF NOT EXISTS ix_lineups_date ON lineups(game_date);
"""

db.register(_SCHEMA)

COLUMNS = ["game_date", "player_key", "role", "team", "slot", "expected_pa", "updated"]

_UPSERT = f"""
INSERT INTO lineups({', '.join(COLUMNS)})
VALUES({', '.join('?' * len(COLUMNS))})
ON CONFLICT(game_date, player_key) DO UPDATE SET
    role=excluded.role, team=excluded.team, slot=excluded.slot,
    expected_pa=excluded.expected_pa, updated=excluded.updated
"""


def record(rows: list[dict], con=None) -> int:
    """Upsert today's confirmations. Re-running replaces, never duplicates."""
    if not rows:
        return 0

    now = time.time()
    # `owned` still gates the COMMIT -- a caller that passed its own
    # connection owns the transaction, and committing inside its BEGIN
    # would end it early. It no longer gates a CLOSE: db.connect() hands
    # back a thread-local CACHED connection, so closing it leaves every
    # later caller in this thread holding a closed handle. That is how
    # sync_lineups orphaned its run log for two days -- runlog._finish()
    # got the closed connection, its UPDATE raised, and _finish swallows.
    owned = con is None
    con = con or db.connect()
    con.executemany(_UPSERT, [
        [r.get("game_date"), r.get("player_key"), r.get("role"),
         r.get("team"), r.get("slot"), r.get("expected_pa"),
         r.get("updated", now)]
        for r in rows])
    if owned:
        con.commit()

    return len(rows)


def prune(keep_days: int = 7, con=None) -> int:
    """Yesterday's lineup answers nothing about tonight."""
    import datetime

    cutoff = (datetime.date.today()
              - datetime.timedelta(days=keep_days)).isoformat()
    # `owned` still gates the COMMIT -- a caller that passed its own
    # connection owns the transaction, and committing inside its BEGIN
    # would end it early. It no longer gates a CLOSE: db.connect() hands
    # back a thread-local CACHED connection, so closing it leaves every
    # later caller in this thread holding a closed handle. That is how
    # sync_lineups orphaned its run log for two days -- runlog._finish()
    # got the closed connection, its UPDATE raised, and _finish swallows.
    owned = con is None
    con = con or db.connect()
    n = con.execute("DELETE FROM lineups WHERE game_date < ?",
                    (cutoff,)).rowcount
    if owned:
        con.commit()

    return n
