"""`line_moves` and `v_edge`: the movement question, answered in SQLite.

THE BUG WORTH GUARDING. SQLite treats NULLs as EQUAL in `PARTITION BY`
(unlike in `=`), so partitioning a window on `projection_id` alone put every
pre-2026-09-19 row -- all of which have a NULL projection_id -- into ONE
partition per book.

Two things broke, both silently and both in the reassuring direction:

  * `held_minutes` used LEAD() across unrelated players, reporting an
    8-hour hold as 0.0 minutes.
  * `v_edge_latest` picked one row per (NULL, book), collapsing 79,718
    states to 2,036 "bets" -- a number that looks plausible and is 14x wrong.

`series_id` (COALESCE to player|market|start_time) is the fix, and it is the
SAME key run/backfill_moves.py deduplicates on, so the writer and the reader
agree on what a series is.
"""

from __future__ import annotations

import pytest

from shared import db, movestore, views  # noqa: F401  (views registers v_edge)


@pytest.fixture
def con():
    c = db.connect()
    yield c
    c.close()


def _move(**kw):
    base = {
        "projection_id": None, "player": "Test Player", "player_id": None,
        "league": "NFL", "sport": "americanfootball_nfl", "stat_key": None,
        "market": "Rush Yards", "board_line": 47.5, "pp_line": 47.5,
        "tier": "standard", "board_source": "scrape", "book": "sleeper",
        "book_line": 47.5, "over_american": -110, "under_american": -110,
        "fair_prob": 0.5, "edge": 0.0, "pp_side": "Over",
        "start_time": "2026-09-19T19:30:00.000-04:00", "secs_to_game": 3600,
        "first_seen": 1_789_000_000.0,
    }
    return {**base, **kw}


def test_the_table_and_views_exist(con):
    names = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE name IN "
        "('line_moves','v_edge','v_edge_latest')")}
    assert names == {"line_moves", "v_edge", "v_edge_latest"}


def test_v_edge_exposes_every_requested_column(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(v_edge)")}
    wanted = {
        "id", "player", "league", "stats", "board_line", "tier",
        "board_source", "market", "book", "book_line", "over_american",
        "under_american", "sport", "time_to_game_hrs", "fair_prob", "edge",
        "pp_line", "result",
    }
    assert wanted <= cols, f"missing: {wanted - cols}"


def test_state_of_ignores_the_countdown():
    """secs_to_game changes on every observation by definition. In the state
    comparison it would make every observation a 'change' and destroy the
    40x compression -- silently, while still looking correct."""
    a = _move(secs_to_game=3600)
    b = _move(secs_to_game=60)

    assert movestore.state_of(a) == movestore.state_of(b)
    assert movestore.state_of(a) != movestore.state_of(_move(pp_line=49.5))


def test_state_of_notices_a_reprice_at_the_same_line():
    """The line can hold while the PRICE moves, and that is a real market
    move -- it is most of what devigging reads."""
    assert movestore.state_of(_move()) != movestore.state_of(
        _move(over_american=-135, under_american=105))


# THE NULL-PARTITION BUG, asserted directly.
def test_rows_without_a_projection_id_are_separate_series(con):
    """Two different players, both with NULL projection_id, same book."""
    con.execute("BEGIN")
    try:
        movestore.record([
            _move(player="Alpha", first_seen=1_000.0),
            _move(player="Alpha", first_seen=1_600.0, pp_line=49.5),
            _move(player="Beta", first_seen=1_100.0),
        ], con)

        rows = dict(con.execute(
            "SELECT player || ':' || pp_line, held_minutes FROM v_edge "
            "WHERE player IN ('Alpha','Beta')").fetchall())

        # Alpha's first state held 10 minutes (1000 -> 1600). Partitioned on
        # projection_id alone, Beta's row at 1100 would land inside Alpha's
        # partition and report 1.7 minutes instead.
        assert rows["Alpha:47.5"] == 10.0
        # Beta has exactly one state, so nothing follows it.
        assert rows["Beta:47.5"] is None
    finally:
        con.execute("ROLLBACK")


def test_v_edge_latest_does_not_collapse_null_id_rows(con):
    """Partitioned on the NULL id, three players became one 'bet'."""
    con.execute("BEGIN")
    try:
        movestore.record([
            _move(player="One"), _move(player="Two"), _move(player="Three"),
        ], con)

        n = con.execute(
            "SELECT COUNT(*) FROM v_edge_latest "
            "WHERE player IN ('One','Two','Three')").fetchone()[0]
        assert n == 3, "distinct players collapsed into one row"
    finally:
        con.execute("ROLLBACK")


def test_a_graded_result_joins_through_projection_id(con):
    """The whole point: movement reaches the outcome by an exact key.

    The graded leg is inserted here rather than borrowed from the database,
    so this exercises the join on every machine instead of skipping wherever
    the test database happens to be empty -- which is everywhere, since
    conftest redirects DB_PATH away from production.
    """
    con.execute("BEGIN")
    try:
        con.execute(
            "INSERT INTO graded_legs(projection_id, game_id, player_id, "
            "stat_key, player, line, tier, value, over_hit, is_push, "
            "board_seen_ts, graded_ts) "
            "VALUES('pid-test-1', 'nfl:2026-09-19:a@b', 'nfl:graded_one', "
            "'rush yards', 'Graded One', 47.5, 'standard', 60.0, 1, 0, "
            "1789000000.0, 1789086400.0)")
        movestore.record([_move(projection_id="pid-test-1",
                                player="Graded One")], con)

        row = con.execute(
            "SELECT result, actual_value, is_push FROM v_edge "
            "WHERE player = 'Graded One'").fetchone()

        assert row["result"] == 1, "the result did not join"
        assert row["actual_value"] == 60.0
        assert row["is_push"] == 0
    finally:
        con.execute("ROLLBACK")


def test_an_ungraded_row_still_carries_its_movement(con):
    """LEFT JOIN, not INNER. Most rows are ungraded (football never grades at
    all), and an INNER join would empty the view every evening."""
    con.execute("BEGIN")
    try:
        movestore.record([_move(projection_id="pid-never-graded",
                                player="Ungraded One")], con)

        row = con.execute(
            "SELECT result, pp_line, book_line FROM v_edge "
            "WHERE player = 'Ungraded One'").fetchone()

        assert row is not None, "an ungraded row vanished from the view"
        assert row["result"] is None, "NULL is the honest answer, not 0"
        assert row["pp_line"] == 47.5
    finally:
        con.execute("ROLLBACK")
