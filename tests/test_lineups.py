"""Open-lineup leg status, and resolving legs out of a JSON:API entry."""

import pytest

from shared.accountstore import (_index_included, leg_status, record_entries,
                                 resolve_legs)


def leg(**kw):
    base = {"result": None, "score": None, "line": None, "side": None,
            "is_final": False}
    base.update(kw)
    return base


class TestLegStatusAsymmetry:
    """An OVER and an UNDER are not decided at the same moment, and treating
    them alike is what would make an under look safe with innings left."""

    def test_an_over_is_HIT_the_moment_it_clears(self):
        # 2 hits on a 1.5 line cannot be taken back.
        assert leg_status(leg(score=2, line=1.5, side="over")) == "hit"

    def test_an_under_below_the_line_is_still_LIVE(self):
        """The asymmetry. The stat can still climb, so a comfortable under is
        not a won leg until the game ends."""
        assert leg_status(leg(score=0, line=1.5, side="under")) == "live"

    def test_an_under_is_MISSED_once_the_line_is_passed(self):
        assert leg_status(leg(score=2, line=1.5, side="under")) == "missed"

    def test_an_over_short_of_the_line_is_still_LIVE(self):
        assert leg_status(leg(score=1, line=1.5, side="over")) == "live"


class TestFinalScores:
    def test_a_final_under_below_the_line_has_hit(self):
        assert leg_status(
            leg(score=0, line=1.5, side="under", is_final=True)) == "hit"

    def test_a_final_over_short_of_the_line_has_missed(self):
        assert leg_status(
            leg(score=1, line=1.5, side="over", is_final=True)) == "missed"

    def test_landing_exactly_on_a_whole_line_is_a_push(self):
        assert leg_status(
            leg(score=4, line=4.0, side="over", is_final=True)) == "push"
        assert leg_status(
            leg(score=4, line=4.0, side="under", is_final=True)) == "push"


class TestReportedResultWins:
    """PrizePicks' own verdict beats our arithmetic once it has one."""

    @pytest.mark.parametrize("reported,expected", [
        ("won", "hit"), ("win", "hit"), ("lost", "missed"), ("loss", "missed"),
    ])
    def test_a_settled_result_is_trusted(self, reported, expected):
        # Deliberately contradictory score: the report still wins.
        assert leg_status(leg(result=reported, score=0, line=99,
                              side="over")) == expected

    def test_pending_falls_through_to_the_score(self):
        assert leg_status(
            leg(result="pending", score=2, line=1.5, side="over")) == "hit"


class TestUnknowable:
    @pytest.mark.parametrize("bad", [
        leg(side="over", line=1.5),                 # no score yet
        leg(score=1, side="over"),                  # no line
        leg(score=1, line=1.5),                     # no side
    ])
    def test_missing_pieces_report_unknown_not_a_guess(self, bad):
        assert leg_status(bad) == "unknown"


ENTRY = {
    "type": "new_wager", "id": "e1",
    "attributes": {"uuid": "E1", "result": "pending", "amount_bet_cents": 2000,
                   "parlay_count": 2,
                   "created_at": "2026-09-01T13:15:46.958-04:00"},
    "relationships": {"predictions": {"data": [
        {"type": "prediction", "id": "p1"},
        {"type": "prediction", "id": "p2"}]}},
}

INCLUDED = [
    {"type": "prediction", "id": "p1",
     "attributes": {"line_score": 1.5, "wager_type": "over",
                    "result": "pending", "effective_result": "pending",
                    "odds_type": "standard"},
     "relationships": {"new_player": {"data": {"type": "new_player", "id": "n1"}},
                       "projection": {"data": {"type": "projection", "id": "j1"}},
                       "score": {"data": {"type": "score", "id": "s1"}}}},
    {"type": "prediction", "id": "p2",
     "attributes": {"line_score": 4.5, "wager_type": "under",
                    "result": "pending", "effective_result": "pending",
                    "odds_type": "demon"},
     "relationships": {"new_player": {"data": {"type": "new_player", "id": "n2"}},
                       "projection": {"data": {"type": "projection", "id": "j2"}},
                       "score": {"data": {"type": "score", "id": "s2"}}}},
    {"type": "new_player", "id": "n1",
     "attributes": {"display_name": "Jesús Luzardo", "team": "PHI",
                    "league": "MLB"}},
    {"type": "new_player", "id": "n2",
     "attributes": {"display_name": "Coco Gauff", "team": "USA",
                    "league": "TENNIS"}},
    {"type": "projection", "id": "j1",
     "attributes": {"start_time": "2026-09-01T19:05:00-04:00"},
     "relationships": {"stat_type": {"data": {"type": "stat_type", "id": "t1"}}}},
    {"type": "projection", "id": "j2",
     "attributes": {"start_time": "2026-09-01T20:00:00-04:00"},
     "relationships": {"stat_type": {"data": {"type": "stat_type", "id": "t2"}}}},
    {"type": "stat_type", "id": "t1", "attributes": {"name": "Pitcher Strikeouts"}},
    {"type": "stat_type", "id": "t2", "attributes": {"name": "Total Games"}},
    {"type": "score", "id": "s1", "attributes": {"score": 3, "is_final": False}},
    {"type": "score", "id": "s2", "attributes": {"score": 0, "is_final": False}},
]


class TestResolveLegs:
    def test_it_walks_the_graph_to_a_flat_leg(self):
        legs = resolve_legs(ENTRY, _index_included(INCLUDED))
        assert len(legs) == 2
        a, b = legs
        assert a["player"] == "Jesús Luzardo"
        assert a["stat"] == "Pitcher Strikeouts"
        assert a["line"] == 1.5 and a["side"] == "over" and a["score"] == 3
        assert b["player"] == "Coco Gauff"
        assert b["odds_type"] == "demon"

    def test_the_resolved_legs_grade_correctly(self):
        legs = resolve_legs(ENTRY, _index_included(INCLUDED))
        # 3 strikeouts on over 1.5 -- already clear.
        assert leg_status(legs[0]) == "hit"
        # 0 games on under 4.5 -- comfortable, but not over yet.
        assert leg_status(legs[1]) == "live"

    def test_a_missing_included_block_yields_no_legs_rather_than_raising(self):
        assert resolve_legs(ENTRY, {}) == []

    def test_an_entry_with_no_predictions_yields_nothing(self):
        assert resolve_legs({"attributes": {}}, _index_included(INCLUDED)) == []


class TestRecordEntriesStoresLegs:
    def test_legs_are_written_when_included_is_passed(self):
        import shared.db as db
        assert record_entries([ENTRY], included=INCLUDED) == 1
        rows = db.connect().execute(
            "SELECT * FROM entry_legs WHERE entry_id='E1' ORDER BY rowid").fetchall()
        assert [r["player"] for r in rows] == ["Jesús Luzardo", "Coco Gauff"]

    def test_without_included_the_entry_still_stores_but_has_no_legs(self):
        import shared.db as db
        assert record_entries([ENTRY]) == 1
        n = db.connect().execute(
            "SELECT COUNT(*) FROM entry_legs WHERE entry_id='E1'").fetchone()[0]
        assert n == 0

    def test_a_later_capture_updates_the_live_score(self):
        import shared.db as db
        record_entries([ENTRY], included=INCLUDED)
        moved = [dict(x) for x in INCLUDED]
        for x in moved:
            if x["id"] == "s2":
                x["attributes"] = {"score": 6, "is_final": True}
        record_entries([ENTRY], included=moved)
        row = db.connect().execute(
            "SELECT score, is_final FROM entry_legs WHERE leg_id='p2'").fetchone()
        assert row["score"] == 6 and row["is_final"] == 1
