"""Box scores for the leagues MLB's own API does not cover.

`outcomes` had one source and `games` one league, so `result` could only ever
be populated for MLB -- every NFL, WNBA, NBA, NHL and CFB prop in the archive
was ungradeable BY CONSTRUCTION. ESPN is the feed shared/outcomestore.py's
SOURCE_RANK has reserved a slot for since before this module existed.

THE FAILURE THIS FILE IS MOSTLY GUARDING AGAINST is a silent one: a box score
arrives as parallel `labels` and `stats` arrays, and reading by INDEX is
correct until ESPN inserts a column, at which point every stat shifts by one
and grades confidently wrong numbers forever. Everything here reads by LABEL.
"""

import pytest

from shared.feeds import espn


def _cat(name, labels, athletes):
    return {"name": name, "labels": labels,
            "athletes": [{"athlete": {"displayName": n, "id": i},
                          "stats": s}
                         for i, (n, s) in enumerate(athletes, 1)]}


def _summary(*cats, team="Green Bay Packers", abbr="GB"):
    return {"boxscore": {"players": [
        {"team": {"displayName": team, "abbreviation": abbr},
         "statistics": list(cats)}]}}


# ---------------------------------------------------------------------------
# READING CELLS
# ---------------------------------------------------------------------------

def test_absent_is_not_zero():
    """'--' means the stat was not recorded. Zero is a claim about the game."""
    for blank in ("--", "-", "", "N/A", None):
        assert espn._num(blank) is None
    assert espn._num("0") == 0.0
    assert espn._num("+10") == 10.0
    assert espn._num("-2") == -2.0


def test_made_attempted_cells_split_both_ways():
    assert espn._pair("3-6", 0) == 3.0      # basketball 'FG'
    assert espn._pair("3-6", 1) == 6.0
    assert espn._pair("11/27", 0) == 11.0   # football 'C/ATT'
    assert espn._pair("11/27", 1) == 27.0
    assert espn._pair("7", 0) is None       # not a pair at all


# THE COLUMN-SHIFT GUARD. A new label anywhere must cost nothing.
def test_stats_are_read_by_label_not_position():
    shifted = _cat("rushing", ["NEW", "CAR", "YDS", "AVG", "TD", "LONG"],
                   [("Josh Jacobs", ["99", "12", "36", "3.0", "1", "8"])])

    rows = espn.player_stats(_summary(shifted), "NFL")

    assert rows[0]["stats"]["rush yards"] == 36.0
    assert rows[0]["stats"]["rush attempts"] == 12.0
    assert rows[0]["stats"]["rush tds"] == 1.0


def test_a_vanished_label_loses_one_stat_not_all_of_them():
    without_long = _cat("rushing", ["CAR", "YDS", "AVG", "TD"],
                        [("Josh Jacobs", ["12", "36", "3.0", "1"])])

    stats = espn.player_stats(_summary(without_long), "NFL")[0]["stats"]

    assert "longest rush" not in stats
    assert stats["rush yards"] == 36.0


# ---------------------------------------------------------------------------
# THE BOARD'S OWN VOCABULARY
# ---------------------------------------------------------------------------

def test_football_maps_to_board_stat_keys():
    rows = espn.player_stats(_summary(
        _cat("passing", ["C/ATT", "YDS", "AVG", "TD", "INT"],
             [("Jordan Love", ["11/27", "111", "4.1", "2", "1"])]),
        _cat("rushing", ["CAR", "YDS", "AVG", "TD", "LONG"],
             [("Jordan Love", ["3", "20", "6.6", "0", "9"])]),
    ), "NFL")

    s = rows[0]["stats"]
    assert s["pass yards"] == 111.0
    assert s["pass completions"] == 11.0
    assert s["pass attempts"] == 27.0
    assert s["pass tds"] == 2.0
    assert s["int"] == 1.0
    assert s["rush yards"] == 20.0


def test_basketball_maps_to_board_stat_keys():
    rows = espn.player_stats(_summary(
        _cat(None, ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "BLK"],
             [("Angel Reese", ["30", "18", "7-12", "1-3", "3-4", "10", "2",
                               "1"])]),
        team="Atlanta Dream", abbr="ATL"), "WNBA")

    s = rows[0]["stats"]
    assert s["points"] == 18.0
    assert s["rebounds"] == 10.0
    assert s["assists"] == 2.0
    assert s["3-pt made"] == 1.0
    assert s["3-pt attempted"] == 3.0
    assert s["fg made"] == 7.0
    assert s["free throws made"] == 3.0


# ---------------------------------------------------------------------------
# DERIVED TOTALS
# ---------------------------------------------------------------------------

def test_the_board_combos_are_summed():
    s = espn.combine({"points": 18.0, "rebounds": 10.0, "assists": 2.0})

    assert s["pts+rebs+asts"] == 30.0
    assert s["pts+rebs"] == 28.0
    assert s["pts+asts"] == 20.0
    assert s["rebs+asts"] == 12.0


# A MISSING PART MEANS THE TOTAL IS UNKNOWN, NOT SMALLER. Treating an absent
# rebound count as zero would grade "pts+rebs" against the points alone.
def test_a_combo_needs_every_part():
    s = espn.combine({"points": 18.0})

    assert "pts+rebs" not in s
    assert "pts+rebs+asts" not in s


def test_nhl_points_are_goals_plus_assists():
    s = espn.combine({"goals": 1.0, "assists": 2.0})

    assert s["points"] == 3.0


# Basketball's PTS is a real column and must not be overwritten by the
# hockey rule that builds `points` from goals and assists.
def test_a_real_points_column_wins_over_the_derived_one():
    s = espn.combine({"points": 18.0, "goals": 1.0, "assists": 2.0})

    assert s["points"] == 18.0


# A TOUCHDOWN IS SCORED, NOT THROWN. Including passing tds would credit a
# quarterback with an anytime TD for every throw.
def test_anytime_tds_excludes_passing():
    s = espn.combine({"rush tds": 1.0, "rec tds": 0.0, "pass tds": 3.0})

    assert s["anytime tds"] == 1.0


# ---------------------------------------------------------------------------
# REFUSALS
# ---------------------------------------------------------------------------

def test_mlb_is_not_served_from_here():
    """It has a better source, and two writers of one row disagree."""
    assert "MLB" not in espn.SPORT_PATHS
    assert espn.player_stats(_summary(), "MLB") == []


def test_an_unknown_league_yields_nothing_rather_than_guessing():
    assert espn.player_stats(_summary(), "QUIDDITCH") == []


def test_a_game_with_no_box_score_is_empty_not_an_error():
    assert espn.player_stats({}, "NFL") == []
    assert espn.player_stats({"boxscore": {}}, "NFL") == []


def test_an_unnamed_athlete_is_skipped():
    cat = {"name": "rushing", "labels": ["CAR", "YDS"],
           "athletes": [{"athlete": {}, "stats": ["12", "36"]}]}

    assert espn.player_stats(_summary(cat), "NFL") == []


# Only finished games: a box score read mid-game is a partial total, and
# `outcomes` has no way to record "so far".
def test_final_games_skips_anything_still_being_played():
    class FakeEspn(espn.Espn):
        def scoreboard(self, league, date):
            def ev(eid, state):
                return {"id": eid, "date": "2026-09-21T17:00Z",
                        "status": {"type": {"state": state}},
                        "competitions": [{"competitors": [
                            {"homeAway": "home",
                             "team": {"displayName": "A", "abbreviation": "A"}},
                            {"homeAway": "away",
                             "team": {"displayName": "B", "abbreviation": "B"}},
                        ]}]}
            return {"events": [ev("1", "post"), ev("2", "in"),
                               ev("3", "pre")]}

    got = FakeEspn().final_games("NFL", "2026-09-21")

    assert [g["event_id"] for g in got] == ["1"]


def test_espn_ranks_below_a_leagues_own_api():
    """Where both have an opinion, the league's own feed is the record."""
    from shared.outcomestore import SOURCE_RANK

    assert SOURCE_RANK["espn"] > SOURCE_RANK["mlb_statsapi"]


def test_nhl_shots_on_goal_reads_s_not_the_empty_sog_column():
    """ESPN's NHL box has S and SOG side by side, and SOG is 0 for every
    skater. Reading it stored 5,544 zero outcomes (2026-09-19 -> 10-13) and
    turned every NHL shots-on-goal leg into an under. Labels copied from a
    real 2026-10-13 summary."""
    labels = ["BS", "HT", "TK", "+/-", "TOI", "G", "A", "S", "SM", "SOG"]
    rows = espn.player_stats(_summary(
        _cat("forwards", labels,
             [("Jesper Boqvist", ["1", "1", "0", "-1", "10:36", "0", "0",
                                  "2", "0", "0"])]),
        team="New Jersey Devils", abbr="NJ"), "NHL")
    assert rows[0]["stats"]["shots on goal"] == 2.0
