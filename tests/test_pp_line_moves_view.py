"""v_pp_line_moves: an A -> B -> A pair is not two moves.

2026-10-15: 450 of 646 consecutive move pairs on one projection went straight
back to the line before (Jayden Daniels' pass completions, 19.5 / 19.0, thirteen
times in six hours), each with a fresh feed `last_update`.
"""

from __future__ import annotations

from shared import db, views  # noqa: F401 -- registers the view

START = "2026-10-19T20:15:00.000-04:00"


def _move(pid, prev, line, ts):
    con = db.connect()
    with db.write_lock:
        con.execute(
            "INSERT INTO pp_line_history(projection_id, source, league, player, "
            "stat_key, tier, event, line, prev_line, start_time, observed_ts) "
            "VALUES (?, 'parlayapi', 'NFL', 'Jayden Daniels', "
            "'pass completions', 'standard', 'move', ?, ?, ?, ?)",
            (pid, line, prev, START, ts))
        con.commit()


def _flips(pid):
    return [r[0] for r in db.connect().execute(
        "SELECT flip FROM v_pp_line_moves WHERE projection_id=? "
        "ORDER BY observed_ts", (pid,))]


def test_an_alternation_is_all_flips():
    for i, (a, b) in enumerate([(19.5, 19.0), (19.0, 19.5), (19.5, 19.0)]):
        _move("pa:x", a, b, 1000.0 + 1200 * i)
    assert _flips("pa:x") == [1, 1, 1]


def test_a_one_way_walk_is_not():
    for i, (a, b) in enumerate([(24.5, 25.5), (25.5, 26.5)]):
        _move("pa:y", a, b, 1000.0 + 1200 * i)
    assert _flips("pa:y") == [0, 0]


def test_a_lone_move_is_not():
    _move("pa:z", 0.5, 1.5, 1000.0)
    assert _flips("pa:z") == [0]


def test_only_the_undone_pair_is_flagged():
    """24.5 -> 25.5 -> 24.5 -> 23.5: the last move is real."""
    for i, (a, b) in enumerate([(24.5, 25.5), (25.5, 24.5), (24.5, 23.5)]):
        _move("pa:w", a, b, 1000.0 + 1200 * i)
    assert _flips("pa:w") == [1, 1, 0]


def test_projections_do_not_leak_into_each_other():
    _move("pa:a", 10.5, 11.5, 1000.0)
    _move("pa:b", 11.5, 10.5, 1100.0)
    assert _flips("pa:a") == [0] and _flips("pa:b") == [0]


def test_step_and_hours_to_start():
    import datetime as dt
    kick = dt.datetime.fromisoformat(START).timestamp()
    _move("pa:s", 24.5, 26.5, kick - 7200)           # two hours before START
    r = db.connect().execute(
        "SELECT step, hours_to_start FROM v_pp_line_moves "
        "WHERE projection_id='pa:s'").fetchone()
    assert r[0] == 2.0 and abs(r[1] - 2.0) < 1e-6
