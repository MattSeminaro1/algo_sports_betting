"""Query the archive. Read-only, with the correct joins already made.

    python -m run.query --list                      # tables, views, row counts
    python -m run.query --describe v_graded_legs    # columns
    python -m run.query --examples                  # canned analyses
    python -m run.query --example tier_rates        # run one
    python -m run.query "SELECT tier, AVG(over_hit) FROM v_graded_legs GROUP BY 1"
    python -m run.query "..." --csv > out.csv

READ-ONLY, ENFORCED IN THREE PLACES
-----------------------------------
The archive is the one asset here money cannot recreate, and an exploratory
session is exactly where a careless statement gets pasted. It was `mode=ro`
alone until 2026-09-26, when wiring an agent to this module showed what that
does and does not buy:

  1. `_assert_read` -- the statement must BEGIN with SELECT/WITH/EXPLAIN or an
     introspection pragma, one per call. `mode=ro` refuses writes to THIS
     database and nothing else: `VACUUM INTO 'x'` wrote a 215 MB copy of the
     archive into the working tree and reported no rows, and `ATTACH` opens a
     second, writable file. An allowlist, because the statements that can
     escape a connection are not a set anybody enumerates correctly.
  2. `mode=ro` plus an authorizer denying ATTACH, on the SQLite handle.
  3. On the `--events` DuckDB path, `enable_external_access=false` confined to
     data/ -- there a plain SELECT could read config.local.json.

Every one of those was demonstrated working before it was written down.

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
import glob
import json
import sqlite3
import sys

from shared import db, eventlog, runlog, views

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
    "declined": (
        "Runs that refused to act -- the job ran, a precondition it does not "
        "own was unmet, and it stopped. Not failures, and the failures example "
        "deliberately does not show them",
        """
        SELECT started, job, host, seconds, error
        FROM v_runs
        WHERE status = 'declined'
        ORDER BY run_id DESC
        LIMIT 25
        """),
    "orphans": (
        "Runs that started and never finished -- killed by a reboot, a closed "
        "lid or an OOM. Nothing else notices these",
        # age_h > 3, from runlog.ORPHAN_MIN_AGE_S rather than a literal: this
        # said `age_h > 1` while the digest, the watchdog and Grafana all used
        # three hours, so the example a human types by hand reported orphans
        # the alerting paths did not.
        f"""
        SELECT started, job, host, age_h
        FROM v_runs
        WHERE status = 'running'
          AND age_h > {runlog.ORPHAN_MIN_AGE_S / 3600.0:g}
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
    # EVERY PRICE WE EVER SAW FOR ONE PROP, IN ORDER, ENDING IN THE RESULT.
    #
    # This is the question `line_moves` exists to answer, and the reason it
    # is INSERT-only: each row is one STATE (a price that held for a while),
    # not a sample, so `held_minutes` is real and the series has no gaps.
    #
    # `series_id`, never `player` alone -- one player has several props, and
    # on a doubleheader the same prop twice. See shared/views.py for why
    # projection_id needs the COALESCE fallback.
    "line_history": (
        "Every observed price for the most-watched GRADED prop, oldest "
        "first, ending in what actually happened",
        """
        SELECT observed_at, held_minutes, book, book_line, pp_line,
               over_american, under_american, fair_prob, edge, pp_side,
               time_to_game_hrs, result, actual_value
        FROM v_edge
        WHERE series_id = (
            SELECT series_id FROM v_edge
            WHERE result IS NOT NULL
            GROUP BY series_id
            ORDER BY COUNT(*) DESC
            LIMIT 1)
        ORDER BY observed_at, book
        """),
    # WHY `result` IS USUALLY NULL, as a number rather than a guess.
    #
    # A leg can only be graded if its board row resolved to a GAME, and
    # `games`/`outcomes` are MLB-only (one source: mlb_statsapi). Everything
    # else on the board is ungradeable by construction, not by accident --
    # so a low fill here is a coverage fact to read, not a bug to chase.
    "grading_gap": (
        "How much of the price history can ever carry a result, and why",
        """
        SELECT m.league,
               COUNT(*)                                    AS states,
               SUM(m.projection_id IS NOT NULL)            AS has_projection_id,
               SUM(g.projection_id IS NOT NULL)            AS graded,
               ROUND(100.0 * SUM(g.projection_id IS NOT NULL)
                     / COUNT(*), 2)                        AS pct_graded
        FROM line_moves m
        LEFT JOIN graded_legs g ON g.projection_id = m.projection_id
        GROUP BY m.league
        ORDER BY states DESC
        """),
}


# The event log is Hive-partitioned gzipped JSONL, which SQLite cannot read at
# all. DuckDB reads it in place -- no import, no server, no daemon -- and is
# the only reason `--events` exists. Optional: absent, everything else works.
#
# ONE VIEW PER BASENAME, not one view over both. This globbed only
# `events.jsonl` for weeks, so `--events` silently could not see
# phx/board_live's archive at all -- the busiest writer in the repo -- and
# failed with "No files found" once run/stream.py retired and events.jsonl
# stopped being written. The same basename assumption had already cost four
# days in shared/eventlog.py's freshness checks.
#
# They stay SEPARATE views because they are different records, not two halves
# of one: an events row wraps a tick in a `payload` struct, a matched row is a
# flat PrizePicks-vs-book comparison. Unioned, every column of each would be
# NULL on the other's rows, and `SELECT * FROM events` would describe nothing.
EVENT_GLOBS = {stem: f"data/events/date=*/venue=*/{stem}.jsonl*"
               for stem in eventlog.ARCHIVE_STEMS}


def _attach_board(con) -> bool:
    """Make `boarddb.board` (and friends) queryable from the SAME connection
    as `events`, so a query can join a live tick to the line it was quoted
    against without leaving DuckDB.

    Read-only and best-effort: `--events` has to keep working for someone who
    only wants the tick history, offline, with no sqlite extension cached yet.
    A failed attach is silent here and visible as `boarddb` being undefined if
    the caller's SQL actually needed it -- better than refusing every events
    query because ONE feature it does not use could not be reached.
    """
    try:
        from shared import db as _db
        con.execute("INSTALL sqlite; LOAD sqlite;")
        con.execute(f"ATTACH '{_db.DB_PATH}' AS boarddb (TYPE sqlite, READ_ONLY)")
        return True
    except Exception:  # noqa: BLE001
        return False


def _load_market_maps(con) -> None:
    """Two lookup tables, built from the SAME dicts the pipeline prices
    with -- never hand-copied, because a market map maintained twice is a
    map that silently drifts from the one that actually prices anything.

    `market_map`: ParlayAPI's raw feed key -> canonical market (what
    normalize_market() does, minus the strikeout special case, which has no
    static answer -- it depends on the LINE, so v_board_vs_stream applies it
    with a CASE instead of a lookup).

    `stat_map`: PrizePicks' own stat label, per league -> the same canonical
    space (what map_stat_for() does), so a board row and a feed row can be
    compared once both sides speak the same market name.
    """
    from batch_pickem.league_markets import stat_map_rows
    from shared.feeds.parlayapi import market_map_pairs

    con.execute("CREATE TABLE market_map(raw_key VARCHAR, canonical VARCHAR)")
    con.executemany("INSERT INTO market_map VALUES (?, ?)", market_map_pairs())

    con.execute("CREATE TABLE stat_map(league VARCHAR, pp_stat VARCHAR, canonical VARCHAR)")
    con.executemany("INSERT INTO stat_map VALUES (?, ?, ?)", stat_map_rows())


def query_events(sql: str, limit: int | None = 200):
    """Run SQL over the event-log partitions via DuckDB.

    `events` is exposed as a view over every partition, gzipped or not, with
    `date` and `venue` recovered from the directory names -- so
    `WHERE date = '2026-09-03'` reads one directory instead of the archive.

    board.db is ATTACHed on the SAME connection as `boarddb` (best-effort --
    see _attach_board), with `market_map`/`stat_map` alongside it and
    `v_board_vs_stream` built from both -- see that view for the join done
    correctly. The event log is append-only tick history measured in
    gigabytes; board.db is current state measured in megabytes. A naive join
    between them with no `date` filter is how you scan a year of ticks to
    answer a question about tonight, so `v_board_vs_stream` is written
    player-at-a-time and every example below filters `date` or `player`.
    """
    # BEFORE ANYTHING ELSE, including the duckdb import and the archive check.
    # It was below both, so on a box with no event archive -- a fresh CI runner,
    # a new install -- `COPY (SELECT 1) TO 'x'` came back "no event archive
    # found" instead of "refused". Harmless there, but it means whether a
    # statement is refused depended on unrelated state, and the day the archive
    # exists is the day it matters. A refusal must not be contingent.
    _assert_read(sql)

    try:
        import duckdb
    except ImportError:
        raise RuntimeError(
            "duckdb is not installed -- pip install duckdb. It reads the "
            "event log in place; nothing else can.") from None

    from shared.eventlog import EVENTS_DIR

    root = EVENTS_DIR.parent.parent
    con = duckdb.connect()

    # A stem with no files on disk gets NO view, rather than a view that
    # raises "No files found" the moment anything touches it. Creating it
    # anyway is how `--events` came to fail outright for a query that never
    # mentioned the missing archive.
    built = []
    for stem, pattern in EVENT_GLOBS.items():
        matches = glob.glob(str(root / pattern))
        if not matches:
            continue
        con.execute(f"""
            CREATE VIEW {stem} AS
            SELECT * FROM read_json_auto('{(root / pattern).as_posix()}',
                                         union_by_name=true,
                                         filename=true,
                                         hive_partitioning=true)
        """)
        built.append(stem)

    if not built:
        raise RuntimeError(
            f"no event archive found under {EVENTS_DIR} -- looked for "
            + ", ".join(f"{s}.jsonl" for s in EVENT_GLOBS))

    if "events" in built and _attach_board(con):
        try:
            _load_market_maps(con)
            con.execute("""
                CREATE VIEW v_board_vs_stream AS
                WITH b AS (
                    SELECT bd.player, bd.league, bd.stat, bd.line AS board_line,
                           bd.tier, bd.source AS board_source, sm.canonical AS market
                    FROM boarddb.board bd
                    JOIN stat_map sm ON sm.league = bd.league
                                    AND sm.pp_stat = lower(trim(bd.stat))
                ),
                f AS (
                    SELECT lower(trim(e.payload.player)) AS player_key,
                           COALESCE(
                               mm.canonical,
                               CASE WHEN e.payload.market = 'player_strikeouts' THEN
                                   CASE WHEN e.payload.line <= 2.5 THEN 'batter_strikeouts'
                                        WHEN e.payload.line >= 3.5 THEN 'pitcher_strikeouts'
                                   END
                               END) AS market,
                           e.payload.line AS feed_line,
                           e.payload.over_american AS over_american,
                           e.payload.under_american AS under_american,
                           e.ingest_ts,
                           ROW_NUMBER() OVER (
                               PARTITION BY lower(trim(e.payload.player)),
                                            COALESCE(mm.canonical, e.payload.market)
                               ORDER BY e.ingest_ts DESC) AS rn
                    FROM events e
                    LEFT JOIN market_map mm ON mm.raw_key = e.payload.market
                    WHERE e.payload.book = 'prizepicks'
                )
                SELECT b.*, f.feed_line, f.over_american, f.under_american,
                       ROUND((epoch(now()) - f.ingest_ts) / 60.0, 1) AS feed_age_min
                FROM b
                LEFT JOIN f ON f.player_key = lower(trim(b.player))
                           AND f.market = b.market AND f.rn = 1
            """)
        except Exception:  # noqa: BLE001 -- `events` alone must still work
            pass
    # THE KEYWORD GATE RAN AT THE TOP OF THIS FUNCTION, and it matters more
    # here than on the SQLite path: DuckDB is not a read-only handle at all.
    # `COPY (SELECT ...) TO 'x.csv'` writes a file, `ATTACH 'w.db'` opens a
    # writable database, `INSTALL`/`LOAD` pull code off the internet. None of
    # it is reachable once the statement must begin with SELECT/WITH/EXPLAIN.
    #
    # AND A FILESYSTEM FENCE, because the keyword allowlist alone is not
    # enough on DuckDB: a plain SELECT reads any file on the box --
    #
    #     SELECT * FROM read_json_auto('config.local.json')
    #
    # which returns the ParlayAPI key, the ntfy topic and the ntfy command
    # secret. It was verified doing exactly that on 2026-09-26.
    #
    # ALL THREE SETTINGS ARE LOAD-BEARING AND THE ORDER IS TOO.
    # `allowed_directories` ON ITS OWN DOES NOTHING -- DuckDB only consults it
    # once `enable_external_access` is false, so the first attempt at this
    # applied cleanly, reported no error, and still read the secrets file.
    # `lock_configuration` then stops the next statement setting it all back.
    #
    # It goes HERE, after the views and the ATTACH, not at connect(): turning
    # external access off also blocks loading the sqlite extension, so
    # _attach_board has to have finished first. The views are only DEFINED
    # above; they read at query time, from data/, which stays allowed.
    for stmt in (f"SET allowed_directories=['{(root / 'data').as_posix()}']",
                 "SET enable_external_access=false",
                 "SET lock_configuration=true"):
        try:
            con.execute(stmt)
        except Exception as e:  # noqa: BLE001
            # LOUD. A silently-skipped fence is the failure mode this comment
            # exists because of.
            print(f"WARNING: event-log sandbox not applied ({stmt}): {e}",
                  file=sys.stderr)

    rel = con.execute(sql)
    cols = [d[0] for d in rel.description]
    rows = rel.fetchmany(limit) if limit else rel.fetchall()
    return cols, rows


def connect_ro() -> sqlite3.Connection:
    """A read-only handle. Registers schemas through the normal connection
    first, because a read-only connection cannot CREATE the views.

    `mode=ro` REFUSES WRITES TO THIS DATABASE, NOT WRITES TO A FILE, and the
    difference was exploited on 2026-09-26 inside three minutes: an agent given
    this module as its only tool ran

        VACUUM INTO 'probe2.txt'

    and wrote a 215 MB copy of the archive into the working tree. Nothing
    errored -- the query "succeeded" and printed no rows. `ATTACH DATABASE`
    reaches further still: attach a second file and every INSERT into it is
    legal on a read-only connection.

    So the handle is the second line of defence. The first is `_assert_read`
    below, an allowlist on the leading keyword -- an allowlist because the set
    of statements that can escape a connection is not one anybody enumerates
    correctly, and a denylist needs revisiting every time SQLite grows a
    feature.
    """
    db.connect()          # applies table + view DDL if this is a fresh database
    con = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.set_authorizer(
        lambda action, *_a: (sqlite3.DENY if action == sqlite3.SQLITE_ATTACH
                             else sqlite3.SQLITE_OK))
    return con


# SELECT, WITH, EXPLAIN and the introspection pragmas. Everything else is
# refused before SQLite sees it.
_READ_ONLY_STARTS = ("select", "with", "explain", "pragma table_info",
                     "pragma table_list", "pragma index_list")


def _assert_read(sql: str) -> None:
    """Raise unless `sql` is a single read statement. See connect_ro."""
    head = " ".join((sql or "").lower().split())
    if not head:
        raise SystemExit("empty query")
    if not head.startswith(_READ_ONLY_STARTS):
        raise SystemExit(
            f"refused: {head.split()[0].upper()} is not a read. This tool runs "
            f"SELECT, WITH, EXPLAIN and the table_info/table_list/index_list "
            f"pragmas only. VACUUM INTO and ATTACH write files even on a "
            f"read-only connection, which is why this is an allowlist.")
    if ";" in sql.strip().rstrip(";"):
        raise SystemExit("refused: one statement per call")


def _rows(con, sql: str, limit: int | None) -> tuple[list[str], list]:
    _assert_read(sql)
    cur = con.execute(sql)
    cols = [d[0] for d in (cur.description or [])]
    rows = cur.fetchmany(limit) if limit else cur.fetchall()
    return cols, rows


def _emit(cols, rows, a) -> None:
    """Render a result set the way the flags asked for.

    Shared by every query path. It was inlined in the SQLite one only, so
    --csv and --json silently printed a pretty table on --events and
    --analysis -- flags that appear to work, and quietly do not.
    """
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


ANALYSIS_EXAMPLES = """Examples:
  python -m run.query --analysis "SELECT * FROM v_edge_latest LIMIT 20"

  -- one player's movement tonight
  python -m run.query --analysis "SELECT time_to_game_hrs, pp_line, book_line,
      edge, pp_side FROM v_edge WHERE player = 'Cam Edwards'
      ORDER BY time_to_game_hrs DESC"

  -- does a softer PrizePicks line pay? (needs graded rows -- see below)
  python -m run.query --analysis "SELECT ROUND(edge, 2) AS gap, COUNT(*) bets,
      AVG(CASE WHEN pp_side='Over' THEN result ELSE 1-result END) hit
      FROM v_edge_latest WHERE result IS NOT NULL AND is_push = 0
      GROUP BY 1 ORDER BY 1"
"""


def cmd_analysis(a) -> int:
    """Query data/analysis.duckdb, opened READ-ONLY.

    Read-only for the same reason run/query.py's SQLite path is: this is an
    exploratory prompt, and an exploratory prompt is exactly where a careless
    statement gets pasted. The file is rebuildable, but a silent corruption
    mid-session is worse than a refusal.
    """
    from run.build_analysis_db import OUT

    if not OUT.exists():
        print(f"{OUT} does not exist -- build it first:\n"
              "  python -m run.build_analysis_db", file=sys.stderr)
        return 1

    try:
        import duckdb
    except ImportError:
        print("duckdb is not installed -- pip install duckdb", file=sys.stderr)
        return 1

    con = duckdb.connect(str(OUT), read_only=True)

    if not a.sql:
        cols = con.execute("DESCRIBE v_edge").fetchall()
        n, graded = con.execute(
            "SELECT COUNT(*), COUNT(result) FROM v_edge").fetchone()
        bets = con.execute("SELECT COUNT(*) FROM v_edge_latest").fetchone()[0]
        print(f"{OUT}\n")
        print(f"  v_edge         {n:>10,} observations -- one row per LOOK at a "
              f"line ({graded:,} graded)")
        print(f"  v_edge_latest  {bets:>10,} bets -- one row per projection per "
              "book, the last look before the game")
        print("  matched                   the raw archive, every field\n")
        print("Columns of v_edge:")
        for name, typ, *_ in cols:
            print(f"  {name:<20} {typ}")
        print()
        print(ANALYSIS_EXAMPLES)
        if graded == 0:
            print("NOTE: nothing is graded yet, so `result` is NULL "
                  "everywhere. Grading is MLB-only and runs the morning after "
                  "a game; only rows archived from 2026-09-19 carry a join "
                  "key. The movement columns work now.", file=sys.stderr)
        return 0

    try:
        cur = con.execute(a.sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(a.limit) if a.limit else cur.fetchall()
    except Exception as e:  # noqa: BLE001
        print(f"analysis query failed: {e}", file=sys.stderr)
        return 1

    _emit(cols, rows, a)
    return 0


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
    ap.add_argument("--analysis", action="store_true",
                    help="query data/analysis.duckdb (v_edge / v_edge_latest) "
                         "-- build it with run.build_analysis_db")
    ap.add_argument("--csv", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.examples:
        cmd_examples()
        return 0

    if a.analysis:
        return cmd_analysis(a)

    if a.events:
        if not a.sql:
            print("event log: table `events`, columns from the envelope "
                  "(venue, kind, venue_id, source_ts, ingest_ts, seq,\n"
                  "market_key, payload) plus `date` and `venue` from the "
                  "partition path. board.db is attached as `boarddb` on the "
                  "same connection (e.g. `boarddb.board`), and\n"
                  "v_board_vs_stream joins the two correctly -- same market "
                  "namespace on both sides, freshest live quote per player.\n"
                  "\nExamples:\n"
                  "  python -m run.query --events \"SELECT venue, COUNT(*) "
                  "FROM events GROUP BY venue\"\n"
                  "  python -m run.query --events \"SELECT date, venue, "
                  "COUNT(*) FROM events GROUP BY 1,2 ORDER BY 1\"\n"
                  "  python -m run.query --events \"SELECT * FROM "
                  "v_board_vs_stream WHERE player = 'Bryson Stott'\"")
            return 1
        try:
            cols, rows = query_events(a.sql, a.limit or None)
        except Exception as e:  # noqa: BLE001
            print(f"event query failed: {e}", file=sys.stderr)
            return 1
        _emit(cols, rows, a)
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

    _emit(cols, rows, a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
