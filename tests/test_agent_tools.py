"""The fence around what an agent can touch.

It is not a prompt asking the model to behave. The only database handle the
tools hold was opened `mode=ro`, so SQLite refuses a write regardless of what
the agent decides to try -- the same rule run/query.py has enforced since
before any of this existed.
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

    assert "error" in out.lower(), f"a write was not refused: {stmt}"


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
