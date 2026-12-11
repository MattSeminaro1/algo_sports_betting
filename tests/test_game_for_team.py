"""identity.game_for_team when one kickoff has two games rows.

On 2026-10-15, 1,801 of 9,293 CFB poller rows were unlinked (so ungradeable)
because the odds feed's "Wisconsin" and the schedule's "Wisconsin Badgers"
were two team ids, so the Bruins "played" two games on 10-17.
"""

from __future__ import annotations

import os
import time

import pytest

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


class TestMovedKickoff:
    """Oregon-Nebraska moved from 16:00Z to 03:00Z on 2026-10-12; ParlayAPI
    issued a new event id, so the old games row stayed beside the new one and
    374 poller rows sat unlinked. The row's own start time picks."""

    @pytest.fixture(autouse=True)
    def _central_time(self):
        """game_for_team names a slate by the HOST's local date, and 03:00Z on
        10-18 is still 10-17 only west of UTC. These passed on the
        America/Chicago dev box and failed on CI, whose runners are UTC, where
        the moved row lands on 10-18 and 'stale' is the only hit. Same fix as
        test_month_filter._tz. time.tzset() is POSIX-only, so on Windows this
        changes nothing and the host zone applies."""
        if not hasattr(time, "tzset"):
            yield
            return
        prev = os.environ.get("TZ")
        os.environ["TZ"] = "America/Chicago"
        time.tzset()
        try:
            yield
        finally:
            if prev is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = prev
            time.tzset()

    def _two(self):
        _setup()
        _game("stale", "cfb:bruins", "cfb:badgers", "2026-10-17T16:00:00Z")
        _game("moved", "cfb:bruins", "cfb:badgers", "2026-10-18T03:00:00Z")

    def test_the_start_time_picks_the_moved_row(self):
        self._two()
        assert identity.game_for_team(
            "CFB", "cfb:bruins", "2026-10-17",
            start="2026-10-17T23:00:00.000-04:00") == "moved"

    def test_without_a_start_time_it_still_refuses(self):
        self._two()
        assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") is None

    def test_a_start_near_neither_row_refuses(self):
        self._two()
        assert identity.game_for_team(
            "CFB", "cfb:bruins", "2026-10-17",
            start="2026-10-17T20:00:00Z") is None

    def test_same_kickoff_duplicates_still_defer_to_espn(self):
        """Both rows at the start time: the time cannot choose, ESPN can."""
        _setup()
        _game("canon", "cfb:bruins", "cfb:badgers")
        _game("dupe", "cfb:bruins", "cfb:wisconsin")
        assert identity.game_for_team(
            "CFB", "cfb:bruins", "2026-10-17",
            start="2026-10-17T23:30:00Z") == "canon"


class TestCollegeWelds:
    """45 CFB ids held several schools on 2026-10-15 (cfb:tigers was Auburn,
    Clemson, LSU, Memphis and Missouri): a mascot-only name suffix-matched
    whichever Tigers school came first. College matching refuses two cases."""

    def test_a_conflicting_abbreviation_is_a_different_school(self):
        clem = identity.resolve_team("prizepicks", "CFB", "Clemson Tigers", "CLEM")
        mizz = identity.resolve_team("prizepicks", "CFB", "Tigers", "MIZZ")
        assert mizz and mizz != clem

    def test_a_leading_directional_is_a_different_school(self):
        uk = identity.resolve_team("espn", "CFB", "Kentucky")
        eku = identity.resolve_team("espn", "CFB", "Eastern Kentucky")
        assert eku and eku != uk

    def test_split_leagues_follow_the_college_rule(self):
        a = identity.resolve_team("prizepicks", "CFB1H", "Clemson Tigers", "CLEM")
        b = identity.resolve_team("prizepicks", "CFB1H", "Tigers", "MIZZ")
        assert a != b

    def test_a_ranked_name_still_matches(self):
        ore = identity.resolve_team("espn", "CFB", "Oregon Ducks", "ORE")
        assert identity.resolve_team("parlayapi", "CFB", "(20) Oregon Ducks") == ore

    def test_the_pros_keep_the_city_drop(self):
        cubs = identity.resolve_team("odds", "MLB", "Chicago Cubs")
        assert identity.resolve_team("prizepicks", "MLB", "Cubs", "CHC") == cubs


class TestUncorroboratedFixtures:
    """ParlayAPI's basketball_nba /events lists events that are not games
    (2026-10-15: a four-minute grid of start times that slides between calls,
    never a box score or a prop). With five beside the real Raptors game, "the
    Knicks today" returned None and the night's closing lines went unrecorded.
    Times sit hours apart, so neither the start nor the ESPN rule separates
    them; only the real game is named by another source or linked by a board
    row."""

    def _alias(self, gid, source):
        con = db.connect()
        con.execute("INSERT INTO game_alias VALUES(?,?,?,?)",
                    (source, gid + ":" + source, gid, time.time()))
        con.commit()

    def _rows(self):
        _setup()
        _game("phantom1", "cfb:bruins", "cfb:badgers", "2026-10-17T14:39:00Z")
        _game("phantom2", "cfb:badgers", "cfb:bruins", "2026-10-17T15:15:00Z")
        _game("real", "cfb:bruins", "cfb:badgers", "2026-10-17T23:30:00Z")
        for g in ("phantom1", "phantom2", "real"):
            self._alias(g, "parlayapi")

    def test_another_source_naming_it_wins(self):
        self._rows()
        self._alias("real", "prizepicks")
        assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") == "real"

    def test_a_board_row_linking_it_wins(self):
        from shared import boardstore  # noqa: F401 -- registers board
        self._rows()
        con = db.connect()
        con.execute("INSERT INTO board(projection_id, source, league, player, "
                    "stat, line, game_id, updated) VALUES('pa:1', 'parlayapi', "
                    "'CFB', 'x', 'Pass Yards', 200.5, 'real', 1.0)")
        con.commit()
        assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") == "real"

    def test_nothing_corroborated_still_refuses(self):
        self._rows()
        assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") is None

    def test_two_corroborated_rows_still_refuse(self):
        """A real doubleheader: both games are named by the schedule."""
        self._rows()
        self._alias("real", "espn")
        self._alias("phantom1", "espn")
        assert identity.game_for_team("CFB", "cfb:bruins", "2026-10-17") is None
