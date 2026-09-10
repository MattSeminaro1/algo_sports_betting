"""The blank name that deleted a sixth of the board.

PrizePicks sends `display_name` and `name` on every new_player and does not
always fill the first. A player whose display_name is "" parses with no name,
and since every consumer keys on `player_display_name` the row cannot be
matched, played or printed -- it vanishes without an error.

Measured on the 2026-09-09 board: 3,696 of 23,329 rows, 2,618 of them NFL,
including every quarterback prop in the SEA/NE game. All 3,696 had a usable
`name`.
"""

from batch_pickem.parse import normalize_page


def page(player_attrs, projection_attrs=None):
    """One projection pointing at one included player."""
    return {
        "data": [{
            "id": "p1",
            "attributes": {"stat_type": "Rush Yards", "line_score": 0.5,
                           "odds_type": "goblin",
                           "allowed_wager_types": "under_or_over",
                           **(projection_attrs or {})},
            "relationships": {
                "new_player": {"data": {"type": "new_player", "id": "n1"}}},
        }],
        "included": [{"type": "new_player", "id": "n1",
                      "attributes": player_attrs}],
    }


def one(payload, league="NFL"):
    rows = normalize_page(payload, league)
    assert len(rows) == 1
    return rows[0]


def test_display_name_is_still_preferred_when_present():
    """The fallback must not take over rows that were already fine."""
    row = one(page({"display_name": "Puka Nacua", "name": "Puka N",
                    "team": "LAR"}))
    assert row["player_display_name"] == "Puka Nacua"


def test_an_empty_display_name_falls_back_to_name():
    """The Darnold case, exactly as PrizePicks sent it."""
    row = one(page({"display_name": "", "name": "Sam Darnold", "team": "SEA",
                    "position": "QB"}))
    assert row["player_display_name"] == "Sam Darnold"


def test_a_missing_display_name_falls_back_too():
    """Absent and empty are the same failure downstream."""
    row = one(page({"name": "Drake Maye", "team": "NE"}))
    assert row["player_display_name"] == "Drake Maye"


def test_whitespace_is_not_a_name():
    """`.strip()`, because " " is blank to a human and truthy to Python."""
    row = one(page({"display_name": "   ", "name": "Sam Darnold"}))
    assert row["player_display_name"] == "Sam Darnold"


def test_neither_field_stays_none_rather_than_inventing_a_label():
    """A row with no name anywhere must not become "" or "Unknown".

    Downstream drops nameless rows on purpose -- daily.py refuses to print a
    flash it cannot tell you to search for in the app. A placeholder would
    defeat that guard instead of satisfying it.
    """
    row = one(page({"display_name": "", "team": "SEA"}))
    assert row["player_display_name"] is None


def test_the_other_player_fields_are_untouched_by_the_fallback():
    row = one(page({"display_name": "", "name": "Sam Darnold", "team": "SEA",
                    "team_name": "Seahawks", "position": "QB",
                    "combo": False}))
    assert row["player_team"] == "SEA"
    assert row["player_team_name"] == "Seahawks"
    assert row["player_position"] == "QB"
    assert row["player_combo"] is False


def test_a_projection_with_no_player_relationship_survives():
    """Team-entity rows exist; they must parse, not raise."""
    payload = page({"display_name": "", "name": "x"})
    payload["data"][0]["relationships"] = {}
    row = one(payload)
    assert row["player_display_name"] is None
    assert row["stat_type"] == "Rush Yards"
