"""The outcomes table and the MLB settlement adapter.

Two ideas are load-bearing here and both have tests that would fail loudly if
someone "simplified" them:

  * a row stores the VALUE, not a verdict, so any line grades retroactively;
  * an outcome is the most contaminating column in the database, so the join
    to the board must exclude board rows priced after first pitch.
"""

import pytest

from batch_pickem.pushes import outcome as grade_value
from run import settle_outcomes
from shared import identity, outcomestore
from shared.outcomestore import (disagreements, grade, record, record_many,
                                 stats, value_for)

MLB = "MLB"
G = "mlb:2026-09-03:marlins@cubs"
P = "mlb:michael_busch"


class TestValuesNotVerdicts:
    def test_one_value_grades_every_line(self):
        """The whole reason the column is a number.

        Two hits settles the 0.5, 1.5 and 2.5 rungs at once -- and would have
        settled a rung nobody offered today but might tomorrow.
        """
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert grade(G, P, "hits", 0.5, "over") == "win"
        assert grade(G, P, "hits", 1.5, "over") == "win"
        assert grade(G, P, "hits", 2.5, "over") == "loss"

    def test_it_grades_both_sides(self):
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert grade(G, P, "hits", 1.5, "over") == "win"
        assert grade(G, P, "hits", 1.5, "under") == "loss"

    def test_a_whole_number_line_can_push(self):
        """Values keep push semantics available; a verdict would not."""
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert grade(G, P, "hits", 2.0, "over") == grade_value(2.0, 2.0, "over")

    def test_an_unsettled_leg_grades_to_nothing(self):
        assert grade(G, P, "hits", 1.5, "over") is None
        assert value_for(G, P, "hits") is None

    def test_a_zero_is_a_value_not_a_missing_row(self):
        """0 total bases is an outcome. Falsy-checking it loses real data."""
        record(G, P, "total bases", 0.0, "mlb_statsapi")
        assert value_for(G, P, "total bases") == 0.0
        assert grade(G, P, "total bases", 0.5, "under") == "win"


class TestRecording:
    def test_it_is_idempotent(self):
        for _ in range(4):
            record(G, P, "hits", 2.0, "mlb_statsapi")
        assert stats()["outcomes"] == 1

    def test_a_correction_overwrites_the_same_source(self):
        record(G, P, "hits", 1.0, "mlb_statsapi")
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert value_for(G, P, "hits") == 2.0
        assert stats()["outcomes"] == 1

    def test_stat_keys_are_normalised(self):
        record(G, P, "  Total Bases  ", 3.0, "mlb_statsapi")
        assert value_for(G, P, "total bases") == 3.0

    def test_incomplete_rows_are_dropped_not_guessed(self):
        assert record_many([
            {"game_id": "", "player_id": P, "stat_key": "hits",
             "value": 1, "source": "x"},
            {"game_id": G, "player_id": P, "stat_key": "hits",
             "value": None, "source": "x"},
            {"game_id": G, "player_id": P, "stat_key": "",
             "value": 1, "source": "x"},
        ]) == 0
        assert stats()["outcomes"] == 0

    def test_batch_writes_return_a_count(self):
        n = record_many([
            {"game_id": G, "player_id": P, "stat_key": "hits", "value": 2,
             "source": "mlb_statsapi"},
            {"game_id": G, "player_id": P, "stat_key": "runs", "value": 1,
             "source": "mlb_statsapi"},
        ])
        assert n == 2 and stats()["outcomes"] == 2


class TestTwoSources:
    def test_both_are_kept(self):
        """One source must not silently overwrite the other."""
        record(G, P, "hits", 2.0, "mlb_statsapi")
        record(G, P, "hits", 2.0, "kalshi")
        assert stats()["outcomes"] == 2
        assert stats()["by_source"] == {"mlb_statsapi": 1, "kalshi": 1}

    def test_the_official_feed_wins_a_tie(self):
        record(G, P, "hits", 2.0, "mlb_statsapi")
        record(G, P, "hits", 9.0, "kalshi")
        assert value_for(G, P, "hits") == 2.0

    def test_a_specific_source_can_be_asked_for(self):
        record(G, P, "hits", 2.0, "mlb_statsapi")
        record(G, P, "hits", 9.0, "kalshi")
        assert value_for(G, P, "hits", source="kalshi") == 9.0

    def test_disagreement_is_surfaced(self):
        """Two independent observers of one number is the cheapest parser
        test there is: a mismatch means one of them is broken."""
        record(G, P, "hits", 2.0, "mlb_statsapi")
        record(G, P, "hits", 3.0, "kalshi")
        d = disagreements()
        assert len(d) == 1
        assert d[0]["values"] == {"mlb_statsapi": 2.0, "kalshi": 3.0}
        assert d[0]["spread"] == 1.0

    def test_agreement_is_not_reported(self):
        record(G, P, "hits", 2.0, "mlb_statsapi")
        record(G, P, "hits", 2.0, "kalshi")
        assert disagreements() == []

    def test_a_single_source_is_not_a_disagreement(self):
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert disagreements() == []


# ---------- the MLB adapter ----------

def _box(players):
    """A box score shaped like statsapi's, with the players given."""
    return {"teams": {
        "home": {"players": {f"ID{i}": p for i, p in enumerate(players)}},
        "away": {"players": {}}}}


def _player(name, mlb_id, batting=None, pitching=None):
    stats = {}
    if batting is not None:
        stats["batting"] = batting
    if pitching is not None:
        stats["pitching"] = pitching
    return {"person": {"fullName": name, "id": mlb_id}, "stats": stats}


class TestRowsForGame:
    TEAMS = {"home": "Chicago Cubs", "away": "Miami Marlins"}

    def test_it_extracts_hitting_values(self):
        box = _box([_player("Michael Busch", 683737, batting={
            "hits": 2, "runs": 1, "rbi": 3, "totalBases": 5,
            "doubles": 0, "triples": 0, "homeRuns": 1, "baseOnBalls": 1})])
        rows, unresolved = settle_outcomes.rows_for_game(box, G, self.TEAMS)
        got = {r["stat_key"]: r["value"] for r in rows}
        assert unresolved == 0
        assert got["hits"] == 2 and got["total bases"] == 5
        assert got["rbis"] == 3 and got["walks"] == 1

    def test_it_computes_derived_stats(self):
        """hits+runs+rbis and singles are PrizePicks stats no feed reports."""
        box = _box([_player("Michael Busch", 683737, batting={
            "hits": 3, "runs": 1, "rbi": 2, "doubles": 1, "triples": 0,
            "homeRuns": 1})])
        got = {r["stat_key"]: r["value"]
               for r in settle_outcomes.rows_for_game(box, G, self.TEAMS)[0]}
        assert got["hits+runs+rbis"] == 6.0     # 3 + 1 + 2
        assert got["singles"] == 1.0            # 3 - 1 double - 1 HR

    def test_it_extracts_pitching_values(self):
        box = _box([_player("Justin Steele", 657006, pitching={
            "strikeOuts": 8, "hits": 4, "baseOnBalls": 2, "earnedRuns": 1,
            "outs": 18, "numberOfPitches": 95})])
        got = {r["stat_key"]: r["value"]
               for r in settle_outcomes.rows_for_game(box, G, self.TEAMS)[0]}
        assert got["pitcher strikeouts"] == 8
        assert got["pitching outs"] == 18 and got["pitches thrown"] == 95

    def test_a_missing_stat_is_omitted_not_zeroed(self):
        """Absent is not zero. A pitcher with no recorded pitch count must not
        be stored as having thrown none."""
        box = _box([_player("Michael Busch", 683737, batting={"hits": 1})])
        got = {r["stat_key"] for r in
               settle_outcomes.rows_for_game(box, G, self.TEAMS)[0]}
        assert "hits" in got
        assert "total bases" not in got and "pitches thrown" not in got

    def test_a_player_who_did_not_appear_yields_nothing(self):
        box = _box([_player("Bench Guy", 1, batting={})])
        rows, _ = settle_outcomes.rows_for_game(box, G, self.TEAMS)
        assert rows == []

    def test_an_unresolvable_player_is_counted_not_guessed(self):
        box = _box([_player("Ambiguous Person", 42, batting={"hits": 1})])
        rows, unresolved = settle_outcomes.rows_for_game(
            box, G, self.TEAMS, resolver=lambda *a, **k: None)
        assert rows == [] and unresolved == 1

    def test_both_dugouts_are_read(self):
        box = {"teams": {
            "home": {"players": {"ID1": _player("Home Bat", 1,
                                                batting={"hits": 1})}},
            "away": {"players": {"ID2": _player("Away Bat", 2,
                                               batting={"hits": 2})}}}}
        rows, _ = settle_outcomes.rows_for_game(box, G, self.TEAMS)
        assert sorted(r["value"] for r in rows) == [1.0, 2.0]

    def test_the_player_carries_the_team_that_disambiguates_him(self):
        seen = {}

        def _spy(source, name, league, source_id=None, team=None, **k):
            seen[name] = team
            return "pid"

        box = {"teams": {
            "home": {"players": {"ID1": _player("H", 1, batting={"hits": 1})}},
            "away": {"players": {"ID2": _player("A", 2, batting={"hits": 1})}}}}
        settle_outcomes.rows_for_game(box, G, self.TEAMS, resolver=_spy)
        assert seen == {"H": "Chicago Cubs", "A": "Miami Marlins"}


class _FakeAPI:
    def __init__(self, games, boxes):
        self._games, self._boxes = games, boxes
        self.boxes_fetched = []

    def schedule(self, date):
        return self._games

    def boxscore(self, pk):
        self.boxes_fetched.append(pk)
        return self._boxes[pk]


def _game(pk, state, home="Chicago Cubs", away="Miami Marlins"):
    return {"gamePk": pk, "status": {"abstractGameState": state},
            "gameDate": "2026-09-03T23:40:00Z",
            "teams": {"home": {"team": {"name": home}},
                      "away": {"team": {"name": away}}}}


class TestSettleDateOnlyTakesFinals:
    def test_a_live_game_is_skipped(self):
        """The most dangerous case in the module.

        A live box score has the SAME SHAPE as a final one -- 1-for-2 in the
        third is indistinguishable from 1-for-2 at the end -- so recording it
        stores a partial line as settled and nothing downstream can tell.
        """
        api = _FakeAPI([_game(1, "Live")], {})
        r = settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        assert r["games"] == 0 and r["skipped"] == 1
        assert api.boxes_fetched == [], "must not even fetch a live box score"
        assert stats()["outcomes"] == 0

    def test_a_scheduled_game_is_skipped(self):
        api = _FakeAPI([_game(1, "Preview")], {})
        r = settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        assert r["games"] == 0 and r["skipped"] == 1

    def test_a_final_game_is_recorded(self):
        box = _box([_player("Michael Busch", 683737,
                            batting={"hits": 2, "runs": 1, "rbi": 1})])
        api = _FakeAPI([_game(7, "Final")], {7: box})
        r = settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        assert r["games"] == 1 and r["rows"] > 0
        gid = identity.game_id_for("mlb_statsapi", "7")
        pid = identity.player_id_for("mlb_statsapi", "683737", MLB)
        assert value_for(gid, pid, "hits") == 2.0

    def test_a_mixed_slate_takes_only_the_finals(self):
        box = _box([_player("A", 1, batting={"hits": 1})])
        api = _FakeAPI([_game(1, "Final"), _game(2, "Live"),
                        _game(3, "Preview")], {1: box})
        r = settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        assert r["games"] == 1 and r["skipped"] == 2
        assert api.boxes_fetched == [1]

    def test_it_is_safe_to_re_run(self):
        box = _box([_player("Michael Busch", 683737, batting={"hits": 2})])
        api = _FakeAPI([_game(7, "Final")], {7: box})
        for _ in range(3):
            settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        assert stats()["outcomes"] == 1

    def test_dry_run_writes_nothing(self):
        box = _box([_player("Michael Busch", 683737, batting={"hits": 2})])
        api = _FakeAPI([_game(7, "Final")], {7: box})
        r = settle_outcomes.settle_date("2026-09-03", api=api, dry_run=True,
                                        verbose=False)
        assert r["rows"] > 0
        assert stats()["outcomes"] == 0

    def test_the_game_resolves_to_a_stable_id(self):
        box = _box([_player("A", 1, batting={"hits": 1})])
        api = _FakeAPI([_game(7, "Final")], {7: box})
        settle_outcomes.settle_date("2026-09-03", api=api, verbose=False)
        # The same physical game seen by the board must land on one id.
        from_board = identity.resolve_game(
            "prizepicks", "14402972", MLB, "2026-09-03T23:40:00Z",
            "Cubs", "Marlins", home_abbr="CHC", away_abbr="MIA")
        assert from_board == identity.game_id_for("mlb_statsapi", "7")


class TestLookaheadDiscipline:
    def test_the_graded_join_excludes_rows_priced_after_first_pitch(self):
        """The clause every backtest forgets.

        A board row refreshed DURING a game is priced against an outcome that
        has already happened. The model then looks brilliant in testing and
        loses money live, and the arithmetic is correct the whole way.
        """
        assert "b.updated < strftime" in outcomestore.GRADED_LEGS_SQL
        assert "commence_time" in outcomestore.GRADED_LEGS_SQL

    def test_it_returns_nothing_before_the_board_carries_ids(self):
        """Correct answer rather than a wrong one, until boardstore is wired."""
        record(G, P, "hits", 2.0, "mlb_statsapi")
        assert outcomestore.graded_legs() == []
