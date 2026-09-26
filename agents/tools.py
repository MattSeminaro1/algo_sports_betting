"""What an agent is allowed to look at. Reading only, always.

THE FENCE IS HERE, NOT IN A PROMPT. An agent cannot be trusted not to write
because it was asked nicely; it is trusted because the only database handle it
is given was opened `mode=ro` and SQLite will refuse the write itself. Same
reasoning as run/query.py, which has held that line since before any of this:

    "The archive is the one asset here money cannot recreate, and an
     exploratory session is exactly where a careless statement gets pasted."

WHY VIEWS AND NOT TABLES. `v_graded_legs` already excludes board rows priced
after first pitch. Joining `board` to `outcomes` by hand silently includes
lines read DURING the game, which inflates every hit rate and looks completely
normal. An agent asked to find an edge will find that one first if it is
allowed to, so the tool description says so and the view is the default.

WHAT IS DELIBERATELY ABSENT: config.local.json, the filesystem, the shell, and
any write path. The analyst's job is to say what it found, not to act on it --
and this repo's own measurements are the reason. `max_by(line_edge)` maximised
a metric by selecting the worst data; the payout table read 6.0x while the app
quoted 5.5x. A metric here can be moved without moving reality, so an agent
that can only report is an agent that cannot do that damage.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from crewai.tools import tool

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "board.db"

# A runaway `SELECT *` on line_moves would put 128k rows into the context and
# cost more than the question was worth. Truncated with a visible notice --
# silently returning the first N would let the agent reason about a fraction of
# the data while believing it had all of it.
MAX_ROWS = 200
MAX_CHARS = 20_000


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _render(rows: list[sqlite3.Row], truncated: bool) -> str:
    if not rows:
        return "(no rows)"
    cols = rows[0].keys()
    out = [" | ".join(cols), "-" * 60]
    for r in rows:
        out.append(" | ".join("" if r[c] is None else str(r[c]) for c in cols))
    # THE WARNING MATTERS MORE THAN THE CUT. Either limit can fire, and an
    # agent that sees a clean-looking table with no notice will reason about a
    # fraction of the data believing it has all of it -- which is how a rate
    # computed on 200 of 128,000 rows gets reported as the rate.
    note = ("... TRUNCATED -- do not reason as if this were the whole result. "
            "Aggregate in SQL (COUNT, AVG, GROUP BY) instead of reading rows.")
    if truncated:
        out.append(f"{note} Row limit {MAX_ROWS} reached.")
    text = "\n".join(out)
    if len(text) > MAX_CHARS:
        text = f"{text[:MAX_CHARS]}\n{note} Output too wide; select fewer columns."
    return text


@tool("run_sql")
def run_sql(query: str) -> str:
    """Run one read-only SQL query against the betting archive and return rows.

    PREFER THE VIEWS over the raw tables -- they carry joins that are easy to
    get wrong:
      v_graded_legs   board lines joined to results, LOOKAHEAD-SAFE. Start here.
      v_edge          every price state for a prop, with the outcome
      v_tier_sides    hit rate by tier AND takeable side
      v_stat_edge     is any stat not a coin flip? n counts GAMES, not legs
      v_calibration   book probability vs what happened
      v_job_health    per job over 14d: runs, failures, orphans
      v_coverage_by_date, v_stream_health, v_runs, v_players, v_games

    Joining `board` to `outcomes` by hand skips the lookahead guard and will
    include lines read after first pitch, inflating every rate you compute.

    Legs inside one game are NOT independent -- 500 legs from 3 games is a
    sample of 3, so count DISTINCT game_id, not rows, when judging whether a
    difference is real.

    Read-only: the connection refuses writes.
    """
    q = (query or "").strip().rstrip(";")
    if not q:
        return "empty query"
    try:
        with _connect() as con:
            cur = con.execute(q)
            rows = cur.fetchmany(MAX_ROWS + 1)
    except sqlite3.Error as e:
        # The error is the useful answer -- an agent that sees "no such column"
        # can fix its query; one that sees "failed" cannot.
        return f"SQL error: {e}"
    truncated = len(rows) > MAX_ROWS
    return _render(rows[:MAX_ROWS], truncated)


@tool("list_schema")
def list_schema(name: str = "") -> str:
    """List the archive's tables and views, or describe one by name."""
    with _connect() as con:
        if name:
            cols = con.execute(f'PRAGMA table_info("{name}")').fetchall()
            if not cols:
                return f"no table or view called {name!r}"
            return "\n".join(f"{c['name']:22} {c['type']}" for c in cols)
        rows = con.execute(
            "SELECT type, name FROM sqlite_master "
            "WHERE type IN ('table','view') ORDER BY type, name").fetchall()
    return "\n".join(f"{r['type']:6} {r['name']}" for r in rows)


@tool("job_health")
def job_health(_: str = "") -> str:
    """Every scheduled job over the last 14 days: runs, failures, timing.

    Use this to answer "is anything broken". A job that is MISSING from this
    list entirely is as interesting as one that is failing -- it means nothing
    has run it, which is how the graded archive silently starved for days.
    """
    with _connect() as con:
        rows = con.execute("SELECT * FROM v_job_health").fetchall()
    return _render(rows, False)
