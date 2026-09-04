"""The board carrying identity ids, and the graded join that needs them.

This is the wire that closes the loop: board lines on one side, observed
outcomes on the other, joined on keys that are exact by construction. The
tests that matter here are the ones about what must NOT happen -- a board row
lost to a resolver fault, an id overwritten by a later scrape that knew less,
and above all a leg graded against an outcome that had already occurred when
the line was read.
"""

import time

import pytest

from shared import boardstore, identity, outcomestore

MLB = "MLB"
FIRST_PITCH = "2026-09-03T23:40:00Z"


def _sync_game(pk="777", when=FIRST_PITCH):
    """What run/sync_games.py does: the schedule creates the game."""
    return identity.resolve_game("mlb_statsapi", pk, MLB, when,
                                 "Chicago Cubs", "Miami Marlins")


def _board_row(**kw):
    row = {"projection_id": "1", "player_display_name": "Michael Busch",
           "player_team": "CHC", "player_team_name": "Cubs", "league": MLB,
           "stat_type": "Hits", "line_score": 1.5, "tier": "standard",
           "status": "pre_game", "start_time": FIRST_PITCH,
           "description": "MIA", "game_id": "pp_game_1"}
    row.update(kw)
    return row


def _opponent_row(**kw):
    """A Marlins row. Present in every fixture because the real board has one:
    `description` gives the opponent only as "MIA", so the abbreviation is
    findable solely because some Marlins player's row carries the pairing."""
    row = _board_row(projection_id="9", player_display_name="Agustin Ramirez",
                     player_team="MIA", player_team_name="Marlins",
                     description="CHC", game_id="pp_game_1")
    row.update(kw)
    return row


def _slate(*extra):
    return [_board_row(), _opponent_row(), *extra]


class TestBoardResolvesIds:
    def test_a_row_gets_both_ids(self):
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        r = boardstore.row_for("Michael Busch", "Hits")
        assert r["player_id"] == "mlb:michael_busch"
        assert r["game_id"] == gid

    def test_the_board_links_to_the_schedules_game(self):
        """Same physical game, reached from two directions."""
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        assert boardstore.row_for("Michael Busch", "Hits")["game_id"] == gid
        assert identity.game_id_for("prizepicks", "pp_game_1") == gid

    def test_team_and_opponent_match_in_either_order(self):
        """The board says who the player plays FOR and AGAINST, never who is
        home -- so the link has to work whichever way the schedule has it."""
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        # The schedule has Cubs home, Marlins away. Both sides' rows must land
        # on the one game.
        assert boardstore.row_for("Michael Busch", "Hits")["game_id"] == gid
        assert boardstore.row_for("Agustin Ramirez", "Hits")["game_id"] == gid

    def test_a_row_stores_even_with_no_game_synced(self):
        """Board scraped before sync_games ran. The line still matters."""
        boardstore.upsert(_slate(), source="scrape")
        r = boardstore.row_for("Michael Busch", "Hits")
        assert r is not None and r["line"] == 1.5
        assert r["game_id"] is None
        assert r["player_id"] == "mlb:michael_busch"

    def test_a_combo_row_resolves_to_no_player(self):
        """"Justin Hagenman + Griffin Jax" is two people, not one."""
        boardstore.upsert([_board_row(
            projection_id="3", player_display_name="A Pitcher + B Pitcher",
            player_combo=True)], source="scrape")
        r = boardstore._connect().execute(
            "SELECT player_id FROM board WHERE projection_id='3'").fetchone()
        assert r["player_id"] is None

    def test_a_resolver_fault_does_not_cost_the_row(self, monkeypatch):
        """Identity is enrichment. Pricing runs on the line, and the link can
        be made on any later scrape."""
        def _boom(*a, **k):
            raise RuntimeError("resolver exploded")

        monkeypatch.setattr(identity, "resolve_player", _boom)
        assert boardstore.upsert(_slate(), source="scrape") == 2
        r = boardstore.row_for("Michael Busch", "Hits")
        assert r is not None and r["player_id"] is None

    def test_a_later_scrape_does_not_erase_an_id(self, monkeypatch):
        """COALESCE, not overwrite. A refresh that knows less than the last one
        must not undo it -- that would un-grade already-linked history."""
        _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        assert boardstore.row_for("Michael Busch", "Hits")["game_id"]

        monkeypatch.setattr(identity, "link_game", lambda *a, **k: None)
        monkeypatch.setattr(identity, "resolve_player", lambda *a, **k: None)
        boardstore.upsert([_board_row(line_score=2.5)], source="live")

        r = boardstore.row_for("Michael Busch", "Hits")
        assert r["line"] == 2.5, "the update itself must still apply"
        assert r["player_id"] == "mlb:michael_busch"
        assert r["game_id"] is not None

    def test_it_is_idempotent(self):
        _sync_game()
        for _ in range(4):
            boardstore.upsert(_slate(), source="scrape")
        assert identity.stats()["players"] == 2
        assert identity.stats()["games"] == 1
        assert identity.stats()["teams"] == 2


class TestGradedLegs:
    def _wire(self, board_updated=None, value=2.0):
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", value, "mlb_statsapi")
        if board_updated is not None:
            con = boardstore._connect()
            with boardstore._write_lock:
                con.execute("UPDATE board SET updated=? WHERE projection_id='1'",
                            (board_updated,))
                con.commit()
        # graded_legs reads a materialised archive rather than joining the
        # live board, because the board is pruned every scrape. Capture is the
        # step that applies the lookahead guard.
        outcomestore.materialize_graded()
        return gid, pid

    def test_the_loop_closes(self):
        """A board line and what actually happened, in one row."""
        self._wire(board_updated=1.0)     # scraped long before first pitch
        legs = outcomestore.graded_legs()
        assert len(legs) == 1
        assert legs[0]["player"] == "Michael Busch"
        assert legs[0]["line"] == 1.5 and legs[0]["value"] == 2.0

    def test_a_row_priced_after_first_pitch_is_excluded(self):
        """The clause every backtest forgets.

        A line refreshed DURING the game is priced against an outcome that has
        already happened. Include it and the model looks brilliant in testing
        and loses money live, with the arithmetic correct the whole way.
        """
        self._wire(board_updated=time.time())   # "now", long after 2026-09-03
        assert outcomestore.graded_legs() == []

    def test_a_row_priced_a_minute_before_is_kept(self):
        """The bound is first pitch, not some cautious margin -- a line read
        at 7:39 for a 7:40 start is legitimately pre-game."""
        import datetime
        tip = datetime.datetime.fromisoformat(
            FIRST_PITCH.replace("Z", "+00:00")).timestamp()
        self._wire(board_updated=tip - 60)
        assert len(outcomestore.graded_legs()) == 1

    def test_an_unlinked_row_is_excluded_rather_than_mismatched(self):
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        con = boardstore._connect()
        with boardstore._write_lock:
            con.execute("UPDATE board SET game_id=NULL, updated=1.0")
            con.commit()
        pid = "mlb:michael_busch"
        outcomestore.record(gid, pid, "hits", 2.0, "mlb_statsapi")
        assert outcomestore.graded_legs() == []

    def test_an_ungraded_line_simply_does_not_appear(self):
        _sync_game()
        boardstore.upsert(_slate(), source="scrape")
        assert outcomestore.graded_legs() == []

    def test_the_value_grades_the_line_it_is_joined_to(self):
        from batch_pickem.pushes import outcome

        self._wire(board_updated=1.0, value=2.0)
        leg = outcomestore.graded_legs()[0]
        assert outcome(leg["value"], leg["line"], "over") == "win"
        assert outcome(leg["value"], leg["line"], "under") == "loss"


def _teach_abbrs():
    """What a board upsert does in pass 1: pair each abbreviation with a name.

    Without this an opponent abbreviation is unfindable, which is exactly why
    boardstore resolves every player before it links any game.
    """
    identity.resolve_team("prizepicks", MLB, name="Cubs", abbr="CHC")
    identity.resolve_team("prizepicks", MLB, name="Marlins", abbr="MIA")


class TestArchiveSurvivesPruning:
    """The bug that silently destroyed two days of grading.

    `graded_legs` was a VIEW joining `board` to `outcomes`. But `board` is a
    current-state cache, and batch_pickem/scrape.py calls boardstore.prune()
    on every run -- DELETE FROM board WHERE updated < 36h ago. So each 17:00
    scrape deleted the rows the view stood on, and a query that returned
    31,521 legs one day returned 0 the next.

    Nothing reported an error. `outcomes` kept growing the whole time, which
    made the health page look fine.
    """

    def _graded(self):
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape", observed_ts=1.0)
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", 2.0, "mlb_statsapi")
        return outcomestore.materialize_graded()

    def test_capture_records_the_leg(self):
        assert self._graded() == 1
        assert len(outcomestore.graded_legs()) == 1

    def test_the_archive_survives_a_board_prune(self):
        """The regression. Pruning the live board must not erase history."""
        self._graded()
        before = len(outcomestore.graded_legs())
        boardstore.prune(max_age_s=0)          # delete every board row
        assert boardstore._connect().execute(
            "SELECT COUNT(*) FROM board").fetchone()[0] == 0
        assert len(outcomestore.graded_legs()) == before

    def test_capture_is_idempotent(self):
        """Runs after every settlement, so re-capturing must cost nothing and
        must not be able to alter what is already recorded."""
        self._graded()
        assert outcomestore.materialize_graded() == 0
        assert len(outcomestore.graded_legs()) == 1

    def test_a_line_priced_after_first_pitch_is_never_captured(self):
        """The lookahead guard moved from the view into the capture, so it has
        to still be enforced -- once, at the moment of recording."""
        gid = _sync_game()
        boardstore.upsert(_slate(), source="scrape", observed_ts=time.time())
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", 2.0, "mlb_statsapi")
        assert outcomestore.materialize_graded() == 0

    def test_it_records_the_observation_time_not_now(self):
        """board_seen_ts is when the line was seen. Recording `now` would make
        every captured leg look like it was priced after the game."""
        self._graded()
        assert outcomestore.graded_legs()[0]["updated"] == 1.0

    def test_the_grade_is_computed_at_capture(self):
        self._graded()
        leg = outcomestore.graded_legs()[0]
        assert leg["over_hit"] == 1      # 2 hits over a 1.5 line
        assert leg["is_push"] == 0


class TestLinkGame:
    def test_it_never_creates_a_game(self):
        """A source with no venue information must not mint a game -- the
        orientation would be a coin flip, and the wrong half become duplicates
        when the schedule arrives."""
        _teach_abbrs()
        before = identity.stats()["games"]
        got = identity.link_game("prizepicks", "x", MLB, FIRST_PITCH,
                                 "CHC", "MIA")
        assert got is None
        assert identity.stats()["games"] == before

    def test_it_never_creates_a_team(self):
        """`mlb:chc` sitting beside `mlb:chicago_cubs` is one franchise with
        two ids, and every join silently splitting between them."""
        _sync_game()
        before = identity.stats()["teams"]
        identity.link_game("prizepicks", "x", MLB, FIRST_PITCH, "CHC", "MIA")
        assert identity.stats()["teams"] == before

    def test_an_unknown_abbreviation_does_not_link(self):
        """Nothing has taught it "CHC" yet, so it must decline."""
        _sync_game()
        assert identity.link_game("prizepicks", "x", MLB, FIRST_PITCH,
                                  "CHC", "MIA") is None

    def test_it_matches_regardless_of_order(self):
        _teach_abbrs()
        gid = _sync_game()
        a = identity.link_game("prizepicks", "a", MLB, FIRST_PITCH,
                               "CHC", "MIA")
        b = identity.link_game("prizepicks", "b", MLB, FIRST_PITCH,
                               "MIA", "CHC")
        assert a == b == gid

    def test_a_different_day_does_not_match(self):
        _teach_abbrs()
        _sync_game()
        assert identity.link_game("prizepicks", "x", MLB,
                                  "2026-09-10T23:40:00Z", "CHC", "MIA") is None

    def test_a_doubleheader_links_to_the_nearer_game(self):
        _teach_abbrs()
        g1 = _sync_game("1", "2026-09-03T17:10:00Z")
        g2 = _sync_game("2", FIRST_PITCH)
        assert identity.link_game("prizepicks", "a", MLB,
                                  "2026-09-03T17:12:00Z", "CHC", "MIA") == g1
        assert identity.link_game("prizepicks", "b", MLB,
                                  "2026-09-03T23:42:00Z", "CHC", "MIA") == g2


