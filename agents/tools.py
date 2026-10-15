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

import functools
import sqlite3
from pathlib import Path

from shared import db as _db


# THE DECORATOR IS LOCAL NOW, and it replaced a 12 MB dependency with fifteen
# lines. This was `from crewai.tools import tool`, which existed solely so
# CrewAI could introspect these three functions -- and the CrewAI backend was
# retired on 2026-10-11 (see agents/analyst.py). Nothing else in the repo used
# crewai, `litellm` was not even installed, and `agent_api_key` was unset, so
# the import was carrying a dead framework for its decorator alone.
#
# The surface kept is exactly the surface used: `.name` and `.description` for
# agents/mcp_server.py's _DOCS, and `.run()` for the MCP handlers and the
# twelve call sites in tests/test_agent_tools.py. Keeping those three names is
# what made this a dependency deletion rather than a refactor of the one module
# whose read-only guarantees the sealed analyst rests on.
#
# The plain function stays callable and reachable as `.func`, so a future caller
# that wants no wrapper at all is not forced through `.run`.
class _Tool:
    def __init__(self, name: str, fn):
        self.name = name
        self.func = fn
        self.description = (fn.__doc__ or "").strip()
        functools.update_wrapper(self, fn)

    def __call__(self, *a, **kw):
        return self.func(*a, **kw)

    def run(self, *a, **kw):
        return self.func(*a, **kw)


def tool(name: str):
    return lambda fn: _Tool(name, fn)

ROOT = Path(__file__).resolve().parent.parent


def _db_path() -> Path:
    """Resolved per call, from shared.db, NOT captured at import.

    A module-level `DB = ROOT / "data" / "board.db"` is what this was, and it
    quietly opted the agent tools out of the suite's `isolated_db` fixture --
    which exists because a test fixture once wrote credit=41.5 into the real
    balance series. So the agent tests were reading the production archive on
    the dev box, and failing in CI with "unable to open database file" because
    there is no archive there. Both symptoms, one cause.
    """
    return Path(_db.DB_PATH)

# A runaway `SELECT *` on line_moves would put 128k rows into the context and
# cost more than the question was worth. Truncated with a visible notice --
# silently returning the first N would let the agent reason about a fraction of
# the data while believing it had all of it.
MAX_ROWS = 200
MAX_CHARS = 20_000


# `mode=ro` IS NOT ENOUGH ON ITS OWN, which took a live agent about three
# minutes to demonstrate.
#
# It refuses writes to THIS database. It does not refuse writes to a different
# one, and SQL has several statements that create a file rather than modify the
# open handle:
#
#     VACUUM INTO 'anywhere.db'     -- wrote a 215 MB copy of the archive into
#                                      the working tree, and run_sql cheerfully
#                                      reported "(no rows)"
#     ATTACH DATABASE 'x.db' AS w   -- then INSERT into w.*, all "read-only"
#
# So the handle is only the second line. The first is that the statement has to
# be a read in the first place. Anything whose leading keyword is not one of
# these is refused before SQLite sees it -- an allowlist, because the set of
# statements that can reach outside the connection is not one anybody can
# enumerate confidently, and a denylist would need updating every time SQLite
# grows a feature.
_READ_ONLY_STARTS = ("select", "with", "explain", "pragma table_info",
                     "pragma table_list", "pragma index_list")


def _is_read_only(q: str) -> tuple[bool, str]:
    head = " ".join(q.lower().split())
    if not head:
        return False, "empty query"
    if not head.startswith(_READ_ONLY_STARTS):
        first = head.split()[0].upper()
        return False, (
            f"refused: {first} is not a read. This tool runs SELECT, WITH, "
            f"EXPLAIN and the table_info/table_list/index_list pragmas only. "
            f"(VACUUM INTO and ATTACH write files even on a read-only "
            f"connection, which is why the rule is an allowlist.)")
    # One statement per call. `SELECT 1; DROP TABLE x` would otherwise pass the
    # leading-keyword check -- sqlite3's execute refuses multiple statements,
    # but saying so here is clearer than a driver error.
    if ";" in q.strip().rstrip(";"):
        return False, "refused: one statement per call"
    return True, ""


def _deny_attach(action, *_args):
    """Authorizer: block ATTACH outright, allow everything else through.

    Belt to the allowlist's braces. If a future edit loosens the keyword check,
    the one statement that turns a read-only connection into a writable one
    still cannot run.
    """
    return sqlite3.DENY if action == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{_db_path().as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.set_authorizer(_deny_attach)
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
      v_pp_line_moves PrizePicks line moves; flip=1 = half of an A->B->A
                      pair (702 of the first 1,483). Analyse flip = 0.
      v_coverage_by_date, v_stream_health, v_runs, v_players, v_games

    NEW SINCE 2026-10-14, and the open questions are here:
      pp_line_history  every PrizePicks line opened / moved / pulled / returned, every
                       10 min (run.poll_board). One projection_id = one
                       standard line's whole life. The feed rotates 15-25% of
                       lines a minute, and half of all moves flip straight
                       back (read v_pp_line_moves, flip = 0); pull/open rows before
                       pplinestore.RELIABLE_FROM_TS are mostly fake. Even
                       after it, most pulls are the feed: event 'return' is a
                       pulled line seen again -- drop pulled+return pairs at
                       the same line before counting pulls. book_line /
                       book_p_over (from 2026-10-15 06:00) are where the books
                       stood at that poll: P(over) at the PP line. Use them,
                       not line_moves, to ask whether PrizePicks follows books.
      closing_lines.shift_prob_over / shift_guard  P(over) AT the PrizePicks
                       line when the books quoted another one -- graded by
                       `python -m batch_pickem.line_shift --calibration`.
      board.source = 'parlayapi'  the board's main source now ('pa:' ids,
                       wager_sides always NULL).
      football stacks  `python -m shared.correlations --football`: QB x own
                       receiver lifts ~1.15 (replicates), QB x own RB ~0.93.
                       Measured on graded_legs, not priced yet. Add --forward
                       for the out-of-sample record (games after 2026-10-13).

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
    ok, why = _is_read_only(q)
    if not ok:
        return why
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
