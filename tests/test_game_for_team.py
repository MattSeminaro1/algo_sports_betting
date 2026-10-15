"""identity.game_for_team when one kickoff has two games rows.

On 2026-10-15, 1,801 of 9,293 CFB poller rows were unlinked (so ungradeable)
because the odds feed's "Wisconsin" and the schedule's "Wisconsin Badgers"
were two team ids, so the Bruins "played" two games on 10-17.
"""

from __future__ import annotations

import time

from shared import db, identity


def _team(tid, espn=True):
    con = db.connect()
    con.execute("INSERT OR IGNORE INTO teams VALUES(?,?,?,?,?,?)",
                (tid, "CFB", tid, None, tid.split(":")[1], time.time()))
    if espn:
        con.execute("INSERT OR IGNORE INTO team_alias VALUES('espn','CFB',?,?,?)",
                    (tid.split(":")[1], tid, time.time()))
    con.commit()


def _game(gid, home, away, when="2026-10-17T23:30:00Z"):
    con = db.connect()
    con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                (gid, "CFB", when, home, away, "scheduled", time.time()))
    con.commit()


def _setup():
    identity.resolve_team("espn", "CFB", "Bruins")  # creates the tables
    for t in ("cfb:bruins", "cfb:badgers"):
        _team(t)
    _team("cfb:wisconsin", espn=False)


def test_one_game_links():
    _setup()
    _game("g1", "cfb:bruins", "cfb:badgers")
    assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") == "g1"


def test_a_duplicate_defers_to_the_espn_identified_row():
    _setup()
    _game("canon", "cfb:bruins", "cfb:badgers")
    _game("dupe", "cfb:bruins", "cfb:wisconsin")
    assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") == "canon"


def test_two_canonical_rows_stay_unlinked():
    """A doubleheader, or two kickoff times for one matchup: not ours to pick."""
    _setup()
    _game("early", "cfb:bruins", "cfb:badgers", "2026-10-17T16:00:00Z")
    _game("late", "cfb:bruins", "cfb:badgers", "2026-10-17T23:30:00Z")
    assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") is None


def test_no_espn_identity_anywhere_stays_unlinked():
    _setup()
    _team("cfb:oregon", espn=False)
    _game("a", "cfb:bruins", "cfb:wisconsin")
    _game("b", "cfb:bruins", "cfb:oregon", "2026-10-17T20:00:00Z")
    assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") is None
