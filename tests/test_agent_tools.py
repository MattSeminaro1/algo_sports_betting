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
    from crewai.tools.base_tool import BaseTool

    exported = {n for n, v in vars(tools).items()
                if isinstance(v, BaseTool)}

    assert exported == {"run_sql", "list_schema", "job_health"}, \
        f"the agent's tool surface changed: {exported}"
