"""The analysis file must survive being opened by something that did not build it.

TWO BUGS THIS GUARDS, both found by actually opening the file rather than by
trusting the build to have succeeded.

1. A VIEW over an ATTACHed database resolves at build time and then fails for
   the next process to open the file -- which is DBeaver, the entire reason
   the file exists. `boarddb` does not survive `con.close()`, so a view
   referencing `boarddb.graded_legs` raises "schema boarddb does not exist"
   for the user while the build that created it reported success.
   Materializing to a TABLE bakes the join in.

2. The archive's shape grows over time: `projection_id` from 2026-09-19, the
   American prices and `board_source` from the deploy after it. A SELECT
   naming a column no partition carries yet does not yield NULLs -- it fails
   to bind, and the whole build dies. A build that only runs once every
   column exists everywhere is a build that never runs.
"""

from __future__ import annotations

from run.build_analysis_db import EDGE_COLUMNS, V_EDGE_LATEST, _edge_sql

# Every column asked for, by the name it is asked for by.
REQUESTED = {
    "id", "player", "league", "stats", "board_line", "tier", "board_source",
    "market", "book", "book_line", "over_american", "under_american", "sport",
    "time_to_game_hrs", "fair_prob", "edge", "pp_line", "result",
}

ALL_PRESENT = {expr[2:].strip('"') for _n, expr in EDGE_COLUMNS
               if expr.startswith("m.")}


def test_every_requested_column_is_produced():
    produced = {name for name, _ in EDGE_COLUMNS}
    assert REQUESTED <= produced, f"missing: {REQUESTED - produced}"


def test_materialized_as_tables_not_views():
    """See bug 1 in the module docstring."""
    sql, _ = _edge_sql(ALL_PRESENT)

    assert "CREATE OR REPLACE TABLE v_edge" in sql
    assert "VIEW v_edge" not in sql
    assert "CREATE OR REPLACE TABLE v_edge_latest" in V_EDGE_LATEST


def test_a_column_the_archive_lacks_becomes_null_not_a_build_failure():
    """See bug 2. These three were absent for the whole archive until the
    deploy that added them, and will be absent again the next time a field
    is introduced."""
    without = ALL_PRESENT - {"board_source", "over_american", "under_american"}
    sql, missing = _edge_sql(without)

    assert set(missing) == {"board_source", "over_american", "under_american"}
    assert "m.board_source" not in sql

    # CAST, not a bare NULL. A bare NULL infers as INTEGER, so board_source
    # would come back VARCHAR once the archive carries it -- the column type
    # changing under a saved DBeaver query between two rebuilds.
    assert "NULL::VARCHAR AS board_source" in sql
    assert "NULL::INTEGER AS over_american" in sql
    assert "NULL::INTEGER AS under_american" in sql


def test_present_columns_are_still_selected_normally():
    sql, missing = _edge_sql(ALL_PRESENT)

    assert missing == []
    assert "m.projection_id AS id" in sql
    assert "NULL::" not in sql


def test_the_result_join_is_left_not_inner():
    """An ungraded row still carries the movement, which is most of the value
    and all of today's. An INNER join empties the table every evening and
    refills it the next morning, which reads as data loss."""
    sql, _ = _edge_sql(ALL_PRESENT)

    assert "LEFT JOIN boarddb.graded_legs" in sql
    assert "INNER JOIN" not in sql


def test_latest_picks_the_last_look_before_the_game():
    """Ordering by observed_at would pick an IN-GAME quote, which prices a
    different thing than the bet that was available pre-game."""
    assert "PARTITION BY id, book" in V_EDGE_LATEST
    assert "time_to_game_hrs >= 0" in V_EDGE_LATEST


# --days LIMITS WHAT IS MATERIALIZED, IT DOES NOT NARROW THE LIVE VIEW.
#
# `matched` is the one live object in the file: a view over a glob, re-read
# on every query. Building it from a fixed list of today's partition paths
# instead would freeze it to today's dates -- and it would keep LOOKING
# current, because the files it does name are still being appended to. The
# newest partition would simply be missing, silently, from tomorrow on.
def test_days_filters_the_table_not_the_glob():
    sql, _ = _edge_sql(ALL_PRESENT, "  AND m.date IN ('2026-09-18', '2026-09-19')\n")

    assert "AND m.date IN ('2026-09-18', '2026-09-19')" in sql
    assert sql.rstrip().endswith("')"), "the filter must land inside v_edge's WHERE"


def test_no_days_means_no_filter_at_all():
    sql, _ = _edge_sql(ALL_PRESENT)

    assert "m.date IN" not in sql
