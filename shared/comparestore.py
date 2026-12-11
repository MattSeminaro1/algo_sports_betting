"""`push_comparisons` -- what the batch and the app each recommended, daily.

THE QUESTION THIS EXISTS FOR: batch_pickem/daily.py and
BoardLive.Recommendations.Shortlist read the same board and are supposed to
reach the same conclusions. They did not, for a long time, and nobody could
see it -- one landed on a phone at 17:00 and the other whenever a button was
pressed, so comparing them meant remembering. run/compare_push.py made a
single comparison a diff instead of a memory; this makes the diff a SERIES.

A one-off comparison answers "do they agree today". A series answers the
questions that actually matter: is the gap closing, did a change help, and
which of them is right when they disagree -- because `legs_json` keeps the
legs, and graded_legs will eventually say what each leg did.

ONE ROW PER RUN, not per leg. The legs are kept as JSON rather than a child
table because nothing joins to them yet and a schema invented ahead of its
first query is usually the wrong one. When the grading join is written, the
legs are all still here.

THE FOUR CATEGORIES, and the third is the one to watch:

    agreed    -- same player, stat, line AND side
    conflict  -- same player and stat, OPPOSITE sides. Both cannot be right,
                 and it means the two disagree about the DIRECTION of an edge
                 rather than merely about what is worth sending.
    batch_only / elixir_only -- one found it, the other did not. Usually a
                 universe difference (a book one side does not query, a promo
                 the matcher cannot see), not a disagreement.
"""

from __future__ import annotations

import json
import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS push_comparisons(
    run_ts        REAL NOT NULL,
    slate_date    TEXT NOT NULL,
    source        TEXT NOT NULL,   -- which Elixir was asked: 'live' | 'tree'
    batch_plays   INTEGER,
    batch_positive INTEGER,
    batch_title   TEXT,
    elixir_plays  INTEGER,
    elixir_positive INTEGER,
    elixir_props  INTEGER,
    elixir_title  TEXT,
    agreed        INTEGER NOT NULL,
    conflict      INTEGER NOT NULL,
    batch_only    INTEGER NOT NULL,
    elixir_only   INTEGER NOT NULL,
    report_age_h  REAL,        -- a stale report compares two SLATES, not two systems
    legs_json     TEXT,
    PRIMARY KEY(run_ts, slate_date)
) WITHOUT ROWID
"""

db.register(_SCHEMA)

# ADDED AFTER THE FIRST ROWS WERE WRITTEN. `db.register` is CREATE TABLE IF
# NOT EXISTS, so a column added to _SCHEMA never reaches a database that
# already has the table -- the insert then fails with "15 columns but 16
# values", which is how this was found.
db.ensure_column("push_comparisons", "report_age_h", "REAL")


# NAMED, NEVER POSITIONAL, and this is not style.
#
# `db.ensure_column` issues ALTER TABLE ADD COLUMN, which APPENDS -- so a
# database created before `report_age_h` existed orders it LAST, while a fresh
# one built from _SCHEMA puts it before `legs_json`. A positional
# `INSERT INTO ... VALUES(?,...)` is therefore correct on exactly one of them.
# It silently wrote the age into legs_json and the JSON into the age column on
# the first real run; nothing errored, and the series read 0.0h.
_COLUMNS = ("run_ts", "slate_date", "source",
            "batch_plays", "batch_positive", "batch_title",
            "elixir_plays", "elixir_positive", "elixir_props", "elixir_title",
            "agreed", "conflict", "batch_only", "elixir_only",
            "report_age_h", "legs_json")


def record(row: dict, con=None) -> int:
    """Store one comparison. Returns 1 when written."""
    con = con or db.connect()
    values = {
        "run_ts": row.get("run_ts") or time.time(),
        "slate_date": row["slate_date"],
        "source": row.get("source", "live"),
        "batch_plays": row.get("batch_plays"),
        "batch_positive": row.get("batch_positive"),
        "batch_title": row.get("batch_title"),
        "elixir_plays": row.get("elixir_plays"),
        "elixir_positive": row.get("elixir_positive"),
        "elixir_props": row.get("elixir_props"),
        "elixir_title": row.get("elixir_title"),
        "agreed": int(row.get("agreed", 0)),
        "conflict": int(row.get("conflict", 0)),
        "batch_only": int(row.get("batch_only", 0)),
        "elixir_only": int(row.get("elixir_only", 0)),
        "report_age_h": row.get("report_age_h"),
        "legs_json": json.dumps(row.get("legs") or {}),
    }
    with db.write_lock:
        con.execute(
            f"INSERT OR REPLACE INTO push_comparisons ({','.join(_COLUMNS)}) "
            f"VALUES({','.join('?' * len(_COLUMNS))})",
            tuple(values[c] for c in _COLUMNS))
        con.commit()
    return 1


def recent(limit: int = 30) -> list[dict]:
    """Newest comparisons first."""
    rows = db.connect().execute(
        "SELECT * FROM push_comparisons ORDER BY run_ts DESC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in rows]
