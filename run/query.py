"""Query the archive. Read-only, with the correct joins already made.

    python -m run.query --list                      # tables, views, row counts
    python -m run.query --describe v_graded_legs    # columns
    python -m run.query --examples                  # canned analyses
    python -m run.query --example tier_rates        # run one
    python -m run.query "SELECT tier, AVG(over_hit) FROM v_graded_legs GROUP BY 1"
    python -m run.query "..." --csv > out.csv

READ-ONLY, ENFORCED BY SQLITE
-----------------------------
The connection is opened with `mode=ro`, so a typo cannot drop a table. This is
not paranoia about the user -- it is that the archive is the one asset here
money cannot recreate, and an exploratory session is exactly where a careless
statement gets pasted.

QUERY THE VIEWS, NOT THE TABLES
-------------------------------
`v_graded_legs` already excludes board rows priced after first pitch. Join
`board` to `outcomes` by hand and you will silently include lines read during
the game, which inflates every hit rate you compute and looks completely
normal. See shared/views.py.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys

from shared import db, views

# Canned analyses. Each one is a question worth asking that is easy to get
# subtly wrong by hand.
EXAMPLES: dict[str, tuple[str, str]] = {
    "tier_rates": (
        "Over-rate by tier AND takeable side -- 'demon 19.4%' is two "
        "populations averaged, and describes neither",
        """
        SELECT tier, sides, forced, legs, games, over_rate, best_side_rate
        FROM v_tier_sides
        WHERE legs >= 50
        ORDER BY legs DESC
        """),
    "stat_rates": (
        "Standard-tier over-rate by stat, with z against a coin flip. "
        "n is GAMES: legs inside one game are not independent",
        """
        SELECT stat_key, legs, games, over_rate, z
        FROM v_stat_edge
        WHERE tier = 'standard' AND games >= 20
        ORDER BY ABS(z) DESC
        """),
    "by_date": (
        "Collection and grading coverage per slate date",
        "SELECT * FROM v_coverage_by_date ORDER BY game_date"),
    "calibration": (
        "Book calibration for the tier the engine BETS. Pooled it is 72% "
        "demon. Watch games, not legs -- legs inside one game are correlated",
        """
        SELECT band, legs, games, predicted, observed, gap
        FROM v_calibration
        WHERE pp_tier = 'standard'
        ORDER BY band
        """),
    "disagreements": (
        "Where PrizePicks moved the line furthest off the book's",
        """
        SELECT game_date, player, stat_key, book_line, pp_line, pp_tier,
               ROUND(fair_prob_over, 3) AS book_p, value, line_gap
        FROM v_closing_lines
        WHERE line_gap > 0
        ORDER BY line_gap DESC
        LIMIT 25
        """),
    "top_players": (
        "Players the board offers most often. STANDARD only: pooled, a "
        "player's over-rate tracks their tier mix and nothing about them",
        """
        SELECT player, league, COUNT(*) AS legs,
               COUNT(DISTINCT stat)    AS stats,
               COUNT(DISTINCT game_id) AS games,
               ROUND(AVG(over_hit), 3) AS over_rate
        FROM v_graded_legs
        WHERE tier = 'standard'
        GROUP BY player_id
        ORDER BY legs DESC
        LIMIT 25
        """),
    "demon_reality": (
        "Demons split by the side the board LET YOU TAKE. An over-only demon "
        "is a forced bet losing ten times in eleven; a both-sides one is a "
        "different animal entirely",
        """
        SELECT COALESCE(wager_sides, '(unknown)') AS sides,
               stat, line,
               COUNT(*)                AS legs,
               COUNT(DISTINCT game_id) AS games,
               ROUND(AVG(over_hit), 3) AS over_rate
        FROM v_graded_legs
        WHERE tier = 'demon' AND is_push = 0
        GROUP BY sides, stat, line
        HAVING legs >= 40
        ORDER BY legs DESC
        LIMIT 25
        """),
    "job_health": (
        "Every job over 14 days: does it run, does it fail, is it slowing down",
        "SELECT * FROM v_job_health ORDER BY age_h"),
    "failures": (
        "Recent job failures, newest first, with the error",
        """
        SELECT started, job, host, seconds, error
        FROM v_runs
        WHERE status = 'failed'
        ORDER BY run_id DESC
        LIMIT 25
        """),
    "orphans": (
        "Runs that started and never finished -- killed by a reboot, a closed "
        "lid or an OOM. Nothing else notices these",
        """
        SELECT started, job, host, age_h
        FROM v_runs
        WHERE status = 'running' AND age_h > 1
        ORDER BY run_id DESC
        """),
    "stream_health": (
        "Every stream SOCKET, not the collector as one number -- a sport "
        "connected and busy but 0% useful is hiding behind an aggregate "
        "that reads healthy",
        "SELECT * FROM v_stream_health"),
    "unlinked": (
        "Board rows that never resolved to a player or game -- the gap in "
        "coverage",
        """
        SELECT league,
               SUM(player_id IS NULL) AS no_player,
               SUM(game_id  IS NULL)  AS no_game,
               COUNT(*)               AS rows
        FROM board
        GROUP BY league
        ORDER BY rows DESC
        """),
}


# The event log is Hive-partitioned gzipped JSONL, which SQLite cannot read at
# all. DuckDB reads it in place -- no import, no server, no daemon -- and is
# the only reason `--events` exists. Optional: absent, everything else works.
EVENTS_GLOB = "data/events/date=*/venue=*/events.jsonl*"


def query_events(sql: str, limit: int | None = 200):
    """Run SQL over the event-log partitions via DuckDB.

    `events` is exposed as a view over every partition, gzipped or not, with
    `date` and `venue` recovered from the directory names -- so
    `WHERE date = '2026-09-03'` reads one directory instead of the archive.

    Deliberately separate from board.db. The event log is append-only tick
    history measured in gigabytes; the SQLite database is current state
    measured in megabytes. Joining them is a real thing to want, and it is
    also how you accidentally scan a year of ticks to answer a question about
    tonight.
    """
    try:
        import duckdb
    except ImportError:
        raise RuntimeError(
            "duckdb is not installed -- pip install duckdb. It reads the "
            "event log in place; nothing else can.") from None

    from shared.eventlog import EVENTS_DIR

    root = EVENTS_DIR.parent.parent
    con = duckdb.connect()
    con.execute(f"""
        CREATE VIEW events AS
        SELECT * FROM read_json_auto('{(root / EVENTS_GLOB).as_posix()}',
                                     union_by_name=true,
                                     filename=true,
                                     hive_partitioning=true)
    """)
    rel = con.execute(sql)
    cols = [d[0] for d in rel.description]
    rows = rel.fetchmany(limit) if limit else rel.fetchall()
    return cols, rows


def connect_ro() -> sqlite3.Connection:
    """A read-only handle. Registers schemas through the normal connection
    first, because a read-only connection cannot CREATE the views."""
    db.connect()          # applies table + view DDL if this is a fresh database
    con = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(con, sql: str, limit: int | None) -> tuple[list[str], list]:
    cur = con.execute(sql)
    cols = [d[0] for d in (cur.description or [])]
    rows = cur.fetchmany(limit) if limit else cur.fetchall()
    return cols, rows


def _print_table(cols, rows) -> None:
    if not cols:
        print("(no columns)")
        return
    if not rows:
        print("  ".join(cols))
        print("(0 rows)")
        return
    txt = [[("" if v is None else str(v)) for v in r] for r in rows]
    w = [max(len(c), *(len(r[i]) for r in txt)) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w[i]) for i, c in enumerate(cols)))
    print("  ".join("-" * w[i] for i in range(len(cols))))
    for r in txt:
        # Right-align anything that parses as a number; columns of figures are
        # unreadable ragged.
        print("  ".join(
            (v.rjust(w[i]) if _numeric(v) else v.ljust(w[i]))
            for i, v in enumerate(r)))
    print(f"\n({len(rows)} rows)")


def _numeric(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def cmd_list(con) -> None:
    print("VIEWS  -- query these; the joins are already correct\n")
    for name, why in views.VIEWS.items():
        try:
            n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        except sqlite3.Error as e:
            n = f"error: {e}"
        print(f"  {name:<22} {str(n):>10}  {why}")
    print("\nTABLES -- raw; joining these by hand skips the lookahead guard\n")
    for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                         "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        name = r[0]
        try:
            n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        except sqlite3.Error:
            n = "?"
        print(f"  {name:<22} {str(n):>10}")


def cmd_describe(con, name: str) -> None:
    info = con.execute(f"PRAGMA table_info({name})").fetchall()
    if not info:
        print(f"no such table or view: {name}", file=sys.stderr)
        return
    print(f"{name}\n")
    for r in info:
        print(f"  {r['name']:<22} {r['type'] or 'ANY'}")


def cmd_examples() -> None:
    print("Canned analyses -- run with --example <name>\n")
    for name, (why, _sql) in EXAMPLES.items():
        print(f"  {name:<16} {why}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sql", nargs="?", help="a SELECT statement")
    ap.add_argument("--list", action="store_true", help="tables and views")
    ap.add_argument("--describe", metavar="NAME", help="columns of a table/view")
    ap.add_argument("--examples", action="store_true", help="list canned analyses")
    ap.add_argument("--example", metavar="NAME", help="run a canned analysis")
    ap.add_argument("--limit", type=int, default=200,
                    help="max rows to print (default 200; 0 for all)")
    ap.add_argument("--events", action="store_true",
                    help="query the EVENT LOG (tick history) instead of "
                         "board.db; needs duckdb")
    ap.add_argument("--csv", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.examples:
        cmd_examples()
        return 0

    if a.events:
        if not a.sql:
            print("event log: table `events`, columns from the envelope "
                  "(venue, kind, venue_id, source_ts, ingest_ts, seq,\n"
                  "market_key, payload) plus `date` and `venue` from the "
                  "partition path.\n\nExamples:\n"
                  "  python -m run.query --events \"SELECT venue, COUNT(*) "
                  "FROM events GROUP BY venue\"\n"
                  "  python -m run.query --events \"SELECT date, venue, "
                  "COUNT(*) FROM events GROUP BY 1,2 ORDER BY 1\"")
            return 1
        try:
            cols, rows = query_events(a.sql, a.limit or None)
        except Exception as e:  # noqa: BLE001
            print(f"event query failed: {e}", file=sys.stderr)
            return 1
        _print_table(cols, rows)
        return 0

    con = connect_ro()

    if a.list:
        cmd_list(con)
        return 0
    if a.describe:
        cmd_describe(con, a.describe)
        return 0

    sql = a.sql
    if a.example:
        if a.example not in EXAMPLES:
            print(f"no such example: {a.example}", file=sys.stderr)
            cmd_examples()
            return 1
        why, sql = EXAMPLES[a.example]
        if not (a.csv or a.json):
            print(f"-- {why}\n")
    if not sql:
        ap.print_help()
        return 1

    try:
        cols, rows = _rows(con, sql, a.limit or None)
    except sqlite3.Error as e:
        # A write attempt lands here as "attempt to write a readonly database",
        # which is the guard doing its job rather than a bug.
        print(f"SQL error: {e}", file=sys.stderr)
        return 1

    if a.csv:
        w = csv.writer(sys.stdout, lineterminator="\n")
        w.writerow(cols)
        w.writerows([list(r) for r in rows])
    elif a.json:
        json.dump([dict(zip(cols, r)) for r in rows], sys.stdout,
                  indent=2, default=str)
        print()
    else:
        _print_table(cols, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
