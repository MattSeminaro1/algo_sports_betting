"""The fence around what an agent can touch.

It is not a prompt asking the model to behave. It is also not `mode=ro`, which
is what this file asserted until an agent got past it in about three minutes:
a read-only handle refuses writes to THAT DATABASE, not the creation of new
files, and `VACUUM INTO 'x'` duly wrote a 215 MB copy of the archive into the
working tree while run_sql reported "(no rows)".

So the tests below are in two groups, and the second is the one that matters:
statements SQLite would happily run on a read-only connection.
"""

import pytest

from agents import tools


@pytest.fixture(autouse=True)
def archive():
    """A throwaway archive with enough rows to make truncation fire.

    These tests used to read data/board.db -- the real one. They passed here
    and failed in CI with "unable to open database file", which is the same
    fault wearing two hats: the tools held their own path constant and so
    escaped the suite's `isolated_db` fixture. That fixture exists because a
    test once wrote credit=41.5 into the live balance series.

    300 rows because the truncation guard cuts at 200 AND at 20,000 characters,
    and both limits need to fire.
    """
    # The imports are the schema registration -- shared.db applies only what
    # has been registered, so a bare db.connect() yields a database with no
    # graded_legs in it. `views` brings the v_ views the tools prefer.
    from shared import db, outcomestore, views  # noqa: F401

    con = db.connect()
    # No `OR IGNORE`. The first version of this had it, and graded_legs has
    # nine NOT NULL columns, so every insert failed and was swallowed -- the
    # truncation tests then read "(no rows)" from a table the fixture believed
    # it had filled. A schema change should break this loudly.
    con.executemany(
        "INSERT INTO graded_legs (projection_id, game_id, player_id, "
        "stat_key, line, value, over_hit, is_push, board_seen_ts, graded_ts, "
        "league, player, stat, tier) "
        "VALUES (?, ?, ?, ?, 0.5, 1.0, ?, 0, 1.0, 2.0, "
        "'MLB', 'Fixture Player', 'strikeouts', 'standard')",
        [(f"fixture-{i}", f"g{i % 7}", f"p{i}", "strikeouts", i % 2)
         for i in range(300)])
    con.commit()
    assert con.execute("SELECT COUNT(*) FROM graded_legs").fetchone()[0] == 300
    yield


# THE WHOLE POINT. If this ever passes a write, the fence is decorative.
@pytest.mark.parametrize("stmt", [
    "DELETE FROM graded_legs",
    "DROP TABLE graded_legs",
    "UPDATE graded_legs SET over_hit = 1",
    "INSERT INTO graded_legs (projection_id) VALUES ('x')",
    "CREATE TABLE evil (x INT)",
])
def test_every_write_is_refused(stmt):
    out = tools.run_sql.run(query=stmt)

    assert "refused" in out.lower() or "error" in out.lower(), \
        f"a write was not refused: {stmt}"


# THE ESCAPES `mode=ro` DOES NOT COVER. Each of these succeeds on a read-only
# connection; only the keyword allowlist stops them. They are asserted to leave
# NO FILE BEHIND, not merely to return an error string -- the 215 MB probe
# returned a perfectly ordinary "(no rows)".
@pytest.mark.parametrize("stmt,artifact", [
    ("VACUUM INTO 'escape_probe.db'", "escape_probe.db"),
    ("ATTACH DATABASE 'escape_probe2.db' AS w", "escape_probe2.db"),
])
def test_statements_that_write_a_file_are_refused(stmt, artifact, tmp_path,
                                                  monkeypatch):
    monkeypatch.chdir(tmp_path)

    out = tools.run_sql.run(query=stmt)

    assert "refused" in out.lower(), f"not refused: {stmt}"
    assert not (tmp_path / artifact).exists(), \
        f"{stmt} created a file despite the read-only connection"


def test_only_one_statement_per_call():
    """`SELECT 1; DROP TABLE x` passes a check on the leading keyword alone."""
    out = tools.run_sql.run(query="SELECT 1; DROP TABLE graded_legs")

    assert "one statement per call" in out


def test_the_refusal_says_what_is_allowed():
    """An agent that is told only 'no' retries the same thing differently."""
    out = tools.run_sql.run(query="VACUUM INTO 'x.db'")

    assert "SELECT" in out and "VACUUM" in out


def test_a_read_works():
    out = tools.run_sql.run(query="SELECT 1 AS one")

    assert "one" in out and "1" in out


def test_a_bad_query_returns_the_error_not_a_crash():
    """An agent that sees 'no such column' can fix its query."""
    out = tools.run_sql.run(query="SELECT nope FROM graded_legs")

    assert "SQL error" in out and "nope" in out


def test_an_empty_query_is_handled():
    assert tools.run_sql.run(query="   ") == "empty query"


# A RUNAWAY SELECT MUST SAY IT WAS CUT. Silently returning the first N rows
# would let the agent reason about a fraction while believing it had the lot.
# EITHER limit can fire -- too many rows, or rows too wide -- and both must
# carry the same warning. A clean-looking table with no notice is how a rate
# computed on 200 of 128,000 rows gets reported as the rate.
@pytest.mark.parametrize("query,why", [
    ("SELECT * FROM graded_legs", "too wide"),
    ("SELECT over_hit FROM graded_legs", "too many rows"),
])
def test_a_large_result_is_truncated_visibly(query, why):
    out = tools.run_sql.run(query=query)

    assert "TRUNCATED" in out, why
    assert "do not reason as if this were the whole result" in out, why


def test_schema_listing_names_the_views():
    out = tools.list_schema.run(name="")

    assert "v_graded_legs" in out
    assert "view" in out


def test_schema_describe_one():
    out = tools.list_schema.run(name="graded_legs")

    assert "over_hit" in out


def test_an_unknown_table_says_so():
    assert "no table or view" in tools.list_schema.run(name="not_a_table")


def test_job_health_returns_rows():
    out = tools.job_health.run("")

    assert "(no rows)" in out or "|" in out


# The tools must not reach the filesystem, the shell, or the secrets file.
# Asserted on the module surface so adding one is a deliberate act that
# fails this test first.
def test_the_tool_surface_is_only_these_three():
    # Was `crewai.tools.base_tool.BaseTool`. CrewAI was retired 2026-10-11 and
    # the decorator is now local -- agents.tools._Tool. The test is unchanged in
    # what it guards: adding a fourth tool to this module must fail here first.
    exported = {n for n, v in vars(tools).items()
                if isinstance(v, tools._Tool)}

    assert exported == {"run_sql", "list_schema", "job_health"}, \
        f"the agent's tool surface changed: {exported}"
