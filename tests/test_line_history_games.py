"""A player's line series must never pool two games.

THE BUG THIS GUARDS. `history()` filters the archive by player name and stat
string, which is correct -- but a player plays again tomorrow, and the same
name and stat come back attached to a completely different bet. Pooled and
sorted by countdown (which is how the chart is ordered), tomorrow's
20-hours-out observation sorts AHEAD of tonight's 2-hours-out one, and the
tool reports a line "moving" from 5.5 to 7.5 between two games where neither
line moved at all.

That is a fabricated finding in the one tool whose entire job is detecting
movement, and it is not rare: 30 of 1,356 player/stat pairs in the archive
spanned two game dates when this was written.

WHY pp_start_time IS THE KEY. It is on 100% of archived rows, where
projection_id only began on 2026-09-19. The FULL timestamp rather than its
date, because an MLB doubleheader puts two real games on one date -- a
date-only key would merge those back together, reintroducing the same bug in
the rarer form that takes longest to notice.
"""

from __future__ import annotations

from run.line_history import by_game

GAME_1 = "2026-09-18T22:15:00.000-04:00"
GAME_2 = "2026-09-19T21:10:00.000-04:00"


def _obs(start: str, secs: int, pp: float) -> dict:
    return {"player": "Shay Whitcomb", "market": "Total Bases",
            "pp_start_time": start, "secs_to_game": secs, "pp_line": pp}


def test_two_games_for_one_player_stay_separate():
    rows = [_obs(GAME_1, 7_200, 0.5), _obs(GAME_2, 72_000, 1.5)]
    games = by_game(rows)

    assert len(games) == 2, "two games collapsed into one series"
    assert {r["pp_line"] for r in games[GAME_1]} == {0.5}
    assert {r["pp_line"] for r in games[GAME_2]} == {1.5}


def test_the_pooled_sort_would_have_told_a_false_story():
    """The specific failure, asserted directly rather than described."""
    rows = [_obs(GAME_1, 7_200, 0.5), _obs(GAME_2, 72_000, 1.5)]

    # What the tool used to do: one list, sorted by countdown.
    pooled = sorted(rows, key=lambda d: -d["secs_to_game"])
    assert pooled[0]["pp_line"] == 1.5 and pooled[-1]["pp_line"] == 0.5, (
        "the pooled series reads as 1.5 -> 0.5, a 1-point 'move' between two "
        "games in which nothing moved")

    # What it does now: neither series moves, which is the truth.
    for series in by_game(rows).values():
        lines = [r["pp_line"] for r in series]
        assert len(set(lines)) == 1


def test_a_doubleheader_is_two_games_not_one():
    """Same date, two start times. A date-only key would merge them."""
    early = "2026-09-20T13:05:00.000-04:00"
    late = "2026-09-20T19:40:00.000-04:00"
    games = by_game([_obs(early, 3_600, 0.5), _obs(late, 3_600, 2.5)])

    assert len(games) == 2, "a doubleheader was merged into a single series"


def test_each_series_is_ordered_furthest_from_the_game_first():
    rows = [_obs(GAME_1, 1_800, 0.5), _obs(GAME_1, 36_000, 0.5),
            _obs(GAME_1, 7_200, 0.5)]
    secs = [r["secs_to_game"] for r in by_game(rows)[GAME_1]]

    assert secs == [36_000, 7_200, 1_800], "chronological order lost"


def test_a_row_without_a_start_time_is_kept_not_dropped():
    """Bucketed under 'unknown' -- visible and separate, rather than silently
    vanishing from a series or contaminating a real game's."""
    games = by_game([_obs(GAME_1, 3_600, 0.5), {**_obs(GAME_1, 3_600, 9.5),
                                                "pp_start_time": None}])

    assert set(games) == {GAME_1, "unknown"}
    assert [r["pp_line"] for r in games["unknown"]] == [9.5]
