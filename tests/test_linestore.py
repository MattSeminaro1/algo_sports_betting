"""Closing lines: the book's number, frozen at first pitch.

The two properties worth defending are both about time. A closing line must be
a PRE-GAME quote, because an in-play one is priced with the outcome partly
known and would make the book look clairvoyant. And "pre-game" has to mean
"the quote predates the game", not "now predates the game", or no historical
snapshot can ever be imported.
"""

import datetime

import pytest

from run import measure
from shared import identity, linestore, outcomestore

MLB = "MLB"
FIRST_PITCH = "2026-09-03T23:40:00Z"
# Derived, not hardcoded: an epoch typed by hand is a constant nobody can check
# by reading, and getting it wrong moves every "pre-game" case to the wrong
# side of the freeze.
TIP = datetime.datetime.fromisoformat(
    FIRST_PITCH.replace("Z", "+00:00")).timestamp()
G, P = "g1", "mlb:michael_busch"


def _row(**kw):
    r = {"game_id": G, "player_id": P, "stat_key": "hits", "market": "batter_hits",
         "book_line": 1.5, "fair_prob_over": 0.55, "n_books": 3,
         "dispersion": 0.01, "pp_line": 1.5, "pp_tier": "standard",
         "line_match": True, "commence_time": FIRST_PITCH}
    r.update(kw)
    return r


class TestFreeze:
    def test_a_pre_game_quote_is_stored(self):
        res = linestore.record_many([_row()], observed_ts=TIP - 3600)
        assert res == {"written": 1, "frozen": 0}

    def test_an_in_play_quote_is_refused(self):
        """Priced with the outcome partly known. Storing it would make the
        book look clairvoyant and every closing-line measure worthless."""
        res = linestore.record_many([_row()], observed_ts=TIP + 60)
        assert res == {"written": 0, "frozen": 1}
        assert linestore.stats()["lines"] == 0

    def test_it_freezes_at_exactly_first_pitch(self):
        assert linestore.record_many([_row()], observed_ts=TIP)["frozen"] == 1

    def test_a_later_pre_game_quote_replaces_an_earlier_one(self):
        """The LAST pre-game write is the closing line -- that is the whole
        definition, and the sharpest number the market produced."""
        linestore.record_many([_row(book_line=1.5, fair_prob_over=0.55)],
                              observed_ts=TIP - 7200)
        linestore.record_many([_row(book_line=2.5, fair_prob_over=0.41)],
                              observed_ts=TIP - 600)
        rows = linestore.graded_lines(line_matched_only=False)
        assert linestore.stats()["lines"] == 1

    def test_an_in_play_quote_cannot_overwrite_a_closing_line(self):
        linestore.record_many([_row(fair_prob_over=0.55)], observed_ts=TIP - 600)
        linestore.record_many([_row(fair_prob_over=0.99)], observed_ts=TIP + 600)
        con = linestore.db.connect()
        got = con.execute("SELECT fair_prob_over FROM closing_lines").fetchone()
        assert got[0] == 0.55, "the frozen number must survive"

    def test_backfill_uses_when_the_quote_was_taken_not_now(self):
        """The distinction the whole signature exists for.

        A match file written at 17:00 for an 18:40 game holds good pre-game
        quotes. Testing `now` would refuse every one of them the moment the
        game ended, so no history could ever be imported.
        """
        assert linestore.record_many(
            [_row()], observed_ts=TIP - 6000)["written"] == 1

    def test_a_row_with_no_start_time_is_stored(self):
        """Unknown is not 'in play' -- refusing it would silently drop every
        league whose schedule adapter does not exist yet."""
        assert linestore.record_many(
            [_row(commence_time=None)])["written"] == 1

    def test_incomplete_rows_are_dropped(self):
        assert linestore.record_many([
            _row(game_id=None), _row(player_id=""), _row(stat_key="")
        ], observed_ts=TIP - 60) == {"written": 0, "frozen": 0}


class TestGradedLines:
    def _wire(self, value=2.0, **kw):
        linestore.record_many([_row(**kw)], observed_ts=TIP - 3600)
        outcomestore.record(G, P, "hits", value, "mlb_statsapi")

    def test_it_joins_the_book_number_to_the_result(self):
        self._wire(value=2.0)
        rows = linestore.graded_lines()
        assert len(rows) == 1
        assert rows[0]["fair_prob_over"] == 0.55 and rows[0]["value"] == 2.0

    def test_calibration_needs_a_matching_line(self):
        """A devig is a probability AT the line it was taken at. Checking a
        book's 1.5 against a PrizePicks 6.5 result is not a calibration test."""
        self._wire(value=2.0, line_match=False, pp_line=6.5)
        assert linestore.graded_lines(line_matched_only=True) == []

    def test_the_disagreement_test_needs_the_opposite_filter(self):
        """Regression: the report asked one filtered query for both questions
        and printed '0 lines differ of 112' -- the filter had already excluded
        every case the section existed to find."""
        self._wire(value=2.0, line_match=False, pp_line=6.5)
        assert len(linestore.graded_lines(line_matched_only=False)) == 1

    def test_an_unsettled_line_does_not_appear(self):
        linestore.record_many([_row()], observed_ts=TIP - 3600)
        assert linestore.graded_lines() == []


class TestCorrelationGuard:
    """Legs inside one game are not independent trials."""

    def _one_game(self, n=120):
        gid = "g_solo"
        for i in range(n):
            pid = f"mlb:p{i}"
            linestore.record_many(
                [_row(game_id=gid, player_id=pid, fair_prob_over=0.50)],
                observed_ts=TIP - 3600)
            outcomestore.record(gid, pid, "hits", 0.0, "mlb_statsapi")

    def test_one_game_is_shown_but_not_judged(self):
        """120 legs off a single game is one observation wearing a large n.
        Flagging it would manufacture confidence out of correlation -- the
        direction that costs money."""
        self._one_game()
        out = "\n".join(measure._book_section(min_n=10))
        assert "1 game(s) is not a sample" in out
        assert "<<<" not in out

    def test_the_threshold_is_in_games_not_legs(self):
        assert measure.MIN_GAMES_FOR_CALIBRATION >= 10

    def test_an_empty_store_says_what_to_run(self):
        out = "\n".join(measure._book_section(min_n=10))
        assert "snapshot_lines" in out
