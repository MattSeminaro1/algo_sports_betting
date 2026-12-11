"""Build data/analysis.duckdb -- one flat table of every line, priced and graded.

    python -m run.build_analysis_db            # rebuild
    python -m run.build_analysis_db --days 30  # only recent partitions

THE POINT. The numbers needed to answer "was this bet good" live in two stores
that cannot see each other: the movement, the countdown and the book price are
JSONL in data/events (SQLite cannot read it), and the result is in board.db
(DuckDB will not find it by itself). Every question worth asking spans both,
so every question needed a join written by hand, correctly, every time.

This writes the join down once as `v_edge`, in a DuckDB file DBeaver can open
directly. board.db is ATTACHed read-only, so nothing here can damage the one
asset money cannot recreate.

REBUILD, DON'T APPEND. The file is derived -- delete it and run this and you
have it back. That is deliberate: an incrementally-updated cache that drifts
from its source is worse than no cache, because it looks authoritative.

WHAT `v_edge` IS NOT. One row is one OBSERVATION, not one bet: the same
projection re-arrives every few seconds and each arrival is a row, which is
what makes line movement visible. Counting rows counts observations. Use
`v_edge_latest` (one row per projection, the last look before the game) when
the question is "how did these bets do".
"""

from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data" / "events"
OUT = ROOT / "data" / "analysis.duckdb"

# The columns asked for, in the order asked for: (output name, expression).
#
# `id` is projection_id -- PrizePicks issues one per player per stat per GAME,
# so it is already the game-player-stat key, verified unique across all 4,734
# rows of graded_legs. Building a composite string key instead would be a
# second identity scheme competing with the one that already works.
#
# An expression naming a column the archive does not carry YET becomes
# `NULL AS <name>` instead of failing the build. The archive's shape grows
# over time (projection_id from 2026-09-19, the American prices and
# board_source from the deploy after it), and a build that refuses to run
# until every column exists everywhere is a build that never runs.
EDGE_COLUMNS = [
    ("id", "m.projection_id"),
    ("player", "m.player"),
    ("league", "m.league"),
    ("stats", "m.stat_key"),
    ("board_line", "m.pp_base_line"),
    ("tier", "m.pp_tier"),
    ("board_source", "m.board_source"),
    ("market", "m.market"),
    ("book", "m.book"),
    ("book_line", "m.book_line"),
    ("over_american", "m.over_american"),
    ("under_american", "m.under_american"),
    ("sport", "m.sport"),
    ("time_to_game_hrs", "ROUND(m.secs_to_game / 3600.0, 3)"),
    ("fair_prob", "m.fair_prob_over"),
    ("edge", "m.line_edge"),
    ("pp_line", "m.pp_line"),
    ("pp_side", "m.pp_side"),
    # THE RESULT, and NULL is a real answer here: the game has not been graded
    # yet, or it is not MLB (grading runs through the MLB-only games table).
    # A 0 would claim the under hit.
    ("result", "g.over_hit"),
    ("actual_value", "g.value"),
    ("is_push", "g.is_push"),
    ("pp_start_time", "m.pp_start_time"),
    ("player_id", "m.player_id"),
    ("observed_at", 'm."at"'),
]

V_EDGE_TAIL = """
FROM matched m
-- LEFT, not INNER: an ungraded row still carries the movement, which is most
-- of the value and all of today's. An inner join would silently empty the
-- table every evening and refill it the next morning.
LEFT JOIN boarddb.graded_legs g
       ON g.projection_id = m.projection_id
WHERE m.secs_to_game IS NOT NULL
"""


# A bare NULL infers as INTEGER, so a column that is all-NULL today would come
# back as a different TYPE once the archive starts carrying it -- board_source
# flipping INTEGER -> VARCHAR under a saved DBeaver query. Cast the
# placeholder to what the column will actually be.
NULL_TYPES = {
    "board_source": "VARCHAR",
    "over_american": "INTEGER",
    "under_american": "INTEGER",
}


def _edge_sql(present: set[str], date_filter: str = "") -> tuple[str, list[str]]:
    """The v_edge SELECT, with absent archive columns degraded to NULL."""
    parts, missing = [], []
    for name, expr in EDGE_COLUMNS:
        if expr.startswith("m.") and expr[2:].strip('"') not in present:
            parts.append(f"    NULL::{NULL_TYPES.get(name, 'VARCHAR')} AS {name}")
            missing.append(name)
        else:
            parts.append(f"    {expr} AS {name}")
    # A TABLE, not a view. An ATTACHed database does not survive closing the
    # file, so a view referencing `boarddb.graded_legs` resolves at build time
    # and then fails for the next process to open it -- which is DBeaver, the
    # entire point of the file. Materializing bakes the join in, and makes
    # every later query read columnar storage instead of re-parsing JSONL.
    return ("CREATE OR REPLACE TABLE v_edge AS\nSELECT\n"
            + ",\n".join(parts) + V_EDGE_TAIL + date_filter), missing

# ONE ROW PER BET, for "how did these do". v_edge is one row per observation,
# so averaging over it weights a projection by how often it was quoted --
# a line watched for nine hours counts nine times more than one seen once.
V_EDGE_LATEST = """
CREATE OR REPLACE TABLE v_edge_latest AS
SELECT * EXCLUDE (rn) FROM (
    SELECT *, ROW_NUMBER() OVER (
        PARTITION BY id, book
        -- The last look BEFORE the game: smallest non-negative countdown.
        -- Ordering by observed_at instead would pick an in-game quote, which
        -- prices a different thing entirely.
        ORDER BY CASE WHEN time_to_game_hrs >= 0 THEN time_to_game_hrs
                      ELSE 1e9 END ASC
    ) AS rn
    FROM v_edge
) WHERE rn = 1
"""


def build(days: int | None) -> int:
    try:
        import duckdb
    except ImportError:
        print("duckdb is not installed -- pip install duckdb", file=sys.stderr)
        return 1

    pattern = str(EVENTS / "date=*" / "venue=*" / "matched.jsonl*")
    if not glob.glob(pattern):
        print(f"no matched.jsonl partitions under {EVENTS}", file=sys.stderr)
        return 1

    # Rebuilt from scratch every time -- see the module docstring.
    OUT.unlink(missing_ok=True)
    con = duckdb.connect(str(OUT))

    # `matched` ALWAYS points at the glob, never at a fixed file list, even
    # under --days. It is a view, so it re-reads at query time -- which makes
    # it the one live thing in this file. Baking in today's three paths would
    # freeze it to those three dates: tomorrow it would silently omit the
    # newest partition while still looking current, because the files it does
    # name keep growing.
    #
    # --days limits what gets MATERIALIZED into v_edge instead (a WHERE on the
    # partition date), which is the thing that is actually expensive.
    src = f"'{Path(pattern).as_posix()}'"
    date_filter = ""
    if days:
        keep = sorted({Path(p).parent.parent.name.removeprefix("date=")
                       for p in glob.glob(pattern)})[-days:]
        date_filter = ("  AND m.date IN ("
                       + ", ".join(f"'{d}'" for d in keep) + ")\n")

    con.execute(f"""
        CREATE OR REPLACE VIEW matched AS
        SELECT * FROM read_json_auto({src}, union_by_name=true,
                                     filename=true, hive_partitioning=true,
                                     -- SCAN EVERY ROW TO INFER THE SCHEMA.
                                     -- The archive's shape changed over time:
                                     -- projection_id begins partway through
                                     -- 2026-09-19's own file, and the default
                                     -- sample reads only the head of it. So
                                     -- the column was inferred away and the
                                     -- join to results failed to bind at all.
                                     -- A missing column here is not a NULL,
                                     -- it is a build error.
                                     sample_size=-1)
    """)

    from shared import db as _db
    con.execute("INSTALL sqlite; LOAD sqlite;")
    # READ_ONLY is not optional: this file is opened by a human in a GUI, and
    # board.db is the one asset here that money cannot recreate.
    con.execute(f"ATTACH '{_db.DB_PATH}' AS boarddb (TYPE sqlite, READ_ONLY)")

    present = {r[0] for r in con.execute("DESCRIBE matched").fetchall()}
    sql, missing = _edge_sql(present, date_filter)
    con.execute(sql)
    con.execute(V_EDGE_LATEST)

    n, graded = con.execute(
        "SELECT COUNT(*), COUNT(result) FROM v_edge").fetchone()
    bets = con.execute("SELECT COUNT(*) FROM v_edge_latest").fetchone()[0]
    newest = con.execute("SELECT MAX(observed_at) FROM v_edge").fetchone()[0]

    # `matched` is a view over JSONL paths and stays useful (raw access to
    # every archived field). `boarddb` must go: its rows are already baked
    # into v_edge, and leaving the attachment in the catalog means the next
    # process to open this file tries to re-attach a SQLite database through
    # an extension it may not have loaded.
    con.execute("DETACH boarddb")
    con.close()

    print(f"{OUT}")
    print(f"  v_edge         {n:>10,} observations ({graded:,} carrying a result)")
    print(f"  v_edge_latest  {bets:>10,} bets (one per projection per book)")
    print(f"  matched                   live view over the archive -- "
          "re-reads on every query")
    print(f"\n  SNAPSHOT. v_edge and v_edge_latest are tables, frozen at this "
          f"build.\n  Newest observation in them: {newest} UTC. Re-run to "
          "refresh.")
    if missing:
        print(f"\n  NULL (not yet in the archive): {', '.join(missing)}")
        print("  These are written from the deploy that added them onward; "
              "older rows cannot be backfilled.")
    print("\nOpen in DBeaver: New Connection -> DuckDB -> Path above.")
    print("Close DBeaver's connection before rebuilding -- DuckDB takes an "
          "exclusive lock.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, help="only the newest N partitions")
    return build(ap.parse_args().days)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
