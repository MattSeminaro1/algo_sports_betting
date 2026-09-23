"""Welding two ids for one franchise back together -- and refusing to guess.

THE FAILURE THIS REPAIRS. `teams` held 49 rows for MLB's 30 franchises:
`mlb:sf` (created from a board row that carried only "SF") beside
`mlb:san_francisco_giants` (created by the schedule). `games` references only
the schedule's id, and `identity.link_game` matches board rows to games by
team id EQUALITY -- so every row whose team resolved to the abbreviation id
linked to nothing. On 2026-09-13, 560 of 562 MLB board rows resolved both
their team and their opponent and still linked to zero of 17 games.

A merge is destructive and unrepeatable in the wrong direction, so the tests
that matter most are the ones about what it must REFUSE.
"""

import time

import pytest

from run import merge_teams
from shared import db, identity

MLB = "MLB"


def _team(team_id, name=None, abbr=None, name_norm=None):
    db.connect().execute(
        "INSERT INTO teams VALUES(?,?,?,?,?,?)",
        (team_id, MLB, name, abbr, name_norm, time.time()))


def _game(game_id, home, away, when="2026-09-13T23:20:00Z"):
    db.connect().execute(
        "INSERT INTO games VALUES(?,?,?,?,?,?,?)",
        (game_id, MLB, when, home, away, "scheduled", time.time()))


@pytest.fixture
def split_identity():
    """The real shape: schedule teams, plus an abbreviation duplicate."""
    identity.stats()  # force schema registration
    con = db.connect()
    con.execute("DELETE FROM teams")
    con.execute("DELETE FROM games")

    # BOTH sides carry a duplicate, because a game needs both to resolve --
    # that is the real shape, and a fixture with only one would "pass" while
    # the opponent silently failed to resolve for an unrelated reason.
    _team("mlb:san_francisco_giants", "San Francisco Giants",
          None, "san francisco giants")
    _team("mlb:san_diego_padres", "San Diego Padres", None, "san diego padres")
    _team("mlb:sf", "Giants", "sf", "giants")
    _team("mlb:sd", "Padres", "sd", "padres")
    _game("mlb:2026-09-13:san_diego_padres@san_francisco_giants",
          "mlb:san_francisco_giants", "mlb:san_diego_padres")
    con.commit()
    return con


def test_the_duplicate_is_paired_with_the_schedules_team(split_identity):
    merges, skipped = merge_teams.plan(MLB)

    assert sorted((m[0], m[1]) for m in merges) == [
        ("mlb:sd", "mlb:san_diego_padres"),
        ("mlb:sf", "mlb:san_francisco_giants")]
    assert skipped == []


def test_merging_removes_the_duplicate_row(split_identity):
    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    con = db.connect()
    assert con.execute("SELECT COUNT(*) c FROM teams WHERE team_id='mlb:sf'"
                       ).fetchone()["c"] == 0
    assert con.execute(
        "SELECT COUNT(*) c FROM teams WHERE team_id='mlb:san_francisco_giants'"
    ).fetchone()["c"] == 1


# THE POINT OF THE WHOLE EXERCISE. Not that the row is gone -- that the board
# row can now find its game.
def test_a_board_row_links_to_its_game_after_the_merge(split_identity):
    assert identity.find_team(MLB, "SF") == "mlb:sf"
    before = identity.link_game("prizepicks", "SD/SF:1", MLB,
                                "2026-09-13T23:20:00Z", "SF", "SD")
    assert before is None, "the split identity must fail to link, or the test proves nothing"

    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    after = identity.link_game("prizepicks", "SD/SF:2", MLB,
                               "2026-09-13T23:20:00Z", "SF", "SD")
    assert after == "mlb:2026-09-13:san_diego_padres@san_francisco_giants"


# THE MERGE MUST NOT UNDO ITSELF. The schedule supplies full names and no
# abbreviation, so unless the abbreviation moves across, the next "SF" resolves
# to nothing, resolve_team creates `mlb:sf` again, and the split is back within
# one scrape.
def test_the_abbreviation_moves_to_the_surviving_team(split_identity):
    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    assert identity.find_team(MLB, "SF") == "mlb:san_francisco_giants"
    assert identity.find_team(MLB, abbr="SF") == "mlb:san_francisco_giants"


def test_an_existing_abbreviation_is_never_overwritten(split_identity):
    db.connect().execute(
        "UPDATE teams SET abbr_key='sfg' WHERE team_id='mlb:san_francisco_giants'")

    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    row = db.connect().execute(
        "SELECT abbr_key FROM teams WHERE team_id='mlb:san_francisco_giants'"
    ).fetchone()
    assert row["abbr_key"] == "sfg"


def test_aliases_and_players_are_repointed(split_identity):
    con = db.connect()
    con.execute("INSERT INTO team_alias VALUES(?,?,?,?,?)",
                ("prizepicks", MLB, "SF", "mlb:sf", time.time()))
    con.execute("INSERT INTO players VALUES(?,?,?,?,?,?)",
                ("mlb:a_player", "A Player", "a player", MLB, "mlb:sf",
                 time.time()))
    con.commit()

    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    assert con.execute(
        "SELECT team_id FROM team_alias WHERE source_key='SF'"
    ).fetchone()["team_id"] == "mlb:san_francisco_giants"
    assert con.execute(
        "SELECT team_id FROM players WHERE player_id='mlb:a_player'"
    ).fetchone()["team_id"] == "mlb:san_francisco_giants"


# A source that learned BOTH ids already has an alias row on the canonical
# team. A plain UPDATE collides with team_alias's primary key and aborts the
# entire merge -- which is why apply_merges uses UPDATE OR REPLACE.
def test_an_alias_collision_does_not_abort_the_merge(split_identity):
    con = db.connect()
    for tid in ("mlb:sf", "mlb:san_francisco_giants"):
        con.execute("INSERT INTO team_alias VALUES(?,?,?,?,?)",
                    ("prizepicks", MLB, f"key-{tid}", tid, time.time()))
    con.execute("INSERT OR REPLACE INTO team_alias VALUES(?,?,?,?,?)",
                ("prizepicks", MLB, "shared", "mlb:sf", time.time()))
    con.execute("INSERT OR REPLACE INTO team_alias VALUES(?,?,?,?,?)",
                ("other", MLB, "shared", "mlb:san_francisco_giants",
                 time.time()))
    con.commit()

    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    assert con.execute("SELECT COUNT(*) c FROM teams WHERE team_id='mlb:sf'"
                       ).fetchone()["c"] == 0
    assert con.execute(
        "SELECT COUNT(*) c FROM team_alias WHERE team_id='mlb:sf'"
    ).fetchone()["c"] == 0


# ---------------------------------------------------------------------------
# WHAT IT MUST REFUSE. A wrong merge welds two franchises into one and no
# later pass can separate them again.
# ---------------------------------------------------------------------------

def test_a_nameless_junk_row_is_left_alone(split_identity):
    """`mlb:sdsf` really existed -- the board once carried "SD/SF"."""
    _team("mlb:sdsf", None, "sdsf", None)
    db.connect().commit()

    merges, skipped = merge_teams.plan(MLB)

    assert "mlb:sdsf" not in [m[0] for m in merges]
    assert ("mlb:sdsf", None, []) in skipped


def test_an_ambiguous_name_is_left_alone(split_identity):
    """A bare "Sox" against two Sox teams -- the same rule identity.py uses."""
    con = db.connect()
    _team("mlb:boston_red_sox", "Boston Red Sox", None, "boston red sox")
    _team("mlb:chicago_white_sox", "Chicago White Sox", None,
          "chicago white sox")
    _game("mlb:2026-09-13:boston_red_sox@chicago_white_sox",
          "mlb:chicago_white_sox", "mlb:boston_red_sox")
    _team("mlb:sox", "Sox", "sox", "sox")
    con.commit()

    merges, skipped = merge_teams.plan(MLB)

    assert "mlb:sox" not in [m[0] for m in merges]
    ambiguous = [s for s in skipped if s[0] == "mlb:sox"]
    assert len(ambiguous) == 1 and len(ambiguous[0][2]) == 2


# CANONICAL MEANS "THE SCHEDULE USES IT". With no games there is nothing to
# merge INTO, and picking the nicer-looking id would be a guess.
def test_a_league_with_no_schedule_is_skipped(split_identity):
    db.connect().execute("DELETE FROM games")
    db.connect().commit()

    merges, skipped = merge_teams.plan(MLB)

    assert merges == []
    assert skipped == []


def test_running_twice_changes_nothing_the_second_time(split_identity):
    merge_teams.apply_merges(merge_teams.plan(MLB)[0])

    merges, _skipped = merge_teams.plan(MLB)

    assert merges == []
