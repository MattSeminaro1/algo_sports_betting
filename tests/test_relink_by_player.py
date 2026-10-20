"""outcomestore.relink_by_player: a board row on the wrong copy of its game.

Missouri at Ole Miss on 2026-10-17 was two `games` rows sharing no team id
(`tigers@miss`, `missouri_tigers@rebels`), so the box score landed on one and
a board row on the other graded nothing. The player decides it.
"""

from __future__ import annotations

import datetime as dt
import time

from shared import boardstore, db, identity, outcomestore  # noqa: F401 -- registers tables

# Kickoff two hours ago, not a fixed date: _row() prices the line a day before
# NOW, which has to fall before kickoff (graded_legs' lookahead) and inside
# RELINK_LOOKBACK_S. A fixed 2026-10-17 kickoff stopped grading on 10-18.
_K = (dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
      - dt.timedelta(hours=2))
KICK = _K.strftime("%Y-%m-%dT%H:%M:%SZ")
START = _K.astimezone(dt.timezone(dt.timedelta(hours=-4))).isoformat(
    timespec="milliseconds")   # the same instant, as the feed says it


def _game(gid, when=KICK, league="CFB"):
    con = db.connect()
    with db.write_lock:
        con.execute("INSERT INTO games(game_id, league, commence_time, "
                    "ingest_ts) VALUES (?, ?, ?, 1.0)", (gid, league, when))
        con.commit()


def _row(pid="pa:1", game=None, start=START, player="p1", league="CFB"):
    con = db.connect()
    with db.write_lock:
        con.execute(
            "INSERT INTO board(projection_id, player, player_key, league, stat, "
            "stat_key, line, tier, source, updated, player_id, game_id, "
            "start_time) VALUES (?, 'Donovan Olugbode', 'donovan olugbode', ?, "
            "'Receiving Yards', 'receiving yards', 40.5, 'standard', "
            "'parlayapi', ?, ?, ?, ?)",
            (pid, league, time.time() - 86400, player, game, start))
        con.commit()


def _result(gid, player="p1", value=55.0):
    outcomestore.record_many([{"game_id": gid, "player_id": player,
                               "stat_key": "receiving yards",
                               "source": "espn", "value": value}])


def _game_of(pid):
    return db.connect().execute(
        "SELECT game_id FROM board WHERE projection_id=?", (pid,)).fetchone()[0]


def _graded(pid):
    return db.connect().execute(
        "SELECT game_id, value FROM graded_legs WHERE projection_id=?",
        (pid,)).fetchone()


def test_a_row_on_the_other_copy_moves_and_grades():
    _game("cfb:tigers@miss")
    _game("cfb:missouri_tigers@rebels")
    _row(game="cfb:tigers@miss")
    _result("cfb:missouri_tigers@rebels")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") == "cfb:missouri_tigers@rebels"
    assert tuple(_graded("pa:1")) == ("cfb:missouri_tigers@rebels", 55.0)


def test_an_unlinked_row_is_linked_by_its_player():
    _game("cfb:horned_frogs@baylor_bears")
    _row(game=None)
    _result("cfb:horned_frogs@baylor_bears")
    outcomestore.materialize_graded()
    assert _graded("pa:1") is not None


def test_a_row_already_holding_its_result_stays():
    _game("a")
    _game("b")
    _row(game="a")
    _result("a")
    _result("b")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") == "a"


def test_two_candidates_is_not_ours_to_pick():
    _game("a")
    _game("b")
    _row(game=None)
    _result("a")
    _result("b")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") is None


def test_a_game_outside_the_window_is_a_different_game():
    """A doubleheader: same player, a later kickoff."""
    _game("late", when=(_K + dt.timedelta(hours=4)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"))
    _row(game=None)
    _result("late")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") is None


def test_another_league_is_never_a_candidate():
    _game("nfl-g", league="NFL")
    _row(game=None)
    _result("nfl-g")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") is None


def test_a_graded_row_is_never_moved():
    _game("a")
    _game("b")
    _row(game="a")
    _result("a")
    outcomestore.materialize_graded()          # graded against a
    con = db.connect()
    with db.write_lock:
        con.execute("DELETE FROM outcomes WHERE game_id='a'")
        con.commit()
    _result("b")
    outcomestore.materialize_graded()
    assert _game_of("pa:1") == "a"
