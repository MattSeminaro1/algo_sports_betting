"""Normalize PrizePicks JSON:API responses into flat rows.

One row per projection: player (or combo/team entity), stat, line, tier
(standard/demon/goblin), and promo/discount flags. Parsing is defensive --
attributes PrizePicks drops or renames simply come through as None.
"""

from __future__ import annotations

from typing import Any

# Projection attributes worth keeping, in output order.
PROJECTION_FIELDS = [
    "stat_type",
    "stat_display_name",
    "line_score",
    "flash_sale_line_score",
    "odds_type",
    # WHICH SIDES THE BOARD LETS YOU TAKE. Discarded until 2026-09-05, and its
    # absence made the demon tier uninterpretable: `over_hit` is the rate at
    # which the OVER landed, which is only the rate at which YOUR BET landed if
    # the over was the side you were allowed to take.
    #
    # Split by this field across 31,307 graded legs, "demon hits 19.4%" turns
    # out to be an average of two populations that behave nothing alike:
    #
    #   demon, over only        10,961 legs   over hit  9.1%
    #   demon, under_or_over    13,653 legs   over hit 27.7%
    #   goblin (either)          5,298 legs   over hit ~66%
    #   standard (either)        1,395 legs   over hit ~50%
    #
    # Two thirds of the archive is demons, so this one missing string was
    # blending the largest tier on the board into a number that described
    # neither half of it.
    "allowed_wager_types",
    "is_promo",
    "description",
    "start_time",
    "board_time",
    "status",
    "projection_type",
    "updated_at",
    "rank",
    # PrizePicks' OWN game identifier, present on every projection and
    # discarded here until 2026-09-03. Without it a board row can only be tied
    # to the game it belongs to by matching team names and start times across
    # sources -- guesswork that shared/identity.py exists to avoid. With it,
    # linking a board row to a ParlayAPI event and an MLB box score is an
    # indexed lookup. `description` ("TB/NYM") is the matchup, kept as the
    # human-readable fallback for the leagues that omit game_id.
    "game_id",
]

PLAYER_FIELDS = [
    "display_name",
    "team",
    "team_name",
    "position",
    "combo",
]

# PrizePicks sends TWO name fields on a new_player and does not always fill the
# one this parser was built on. `display_name` comes through as "" for a large
# minority of players while `name` still carries "Sam Darnold" -- the same
# record, one field populated and one blank.
#
# Nothing downstream survives that. Every consumer keys on
# `player_display_name` (match.py, price_tiers.py, research/correlation.py,
# settle_board.py, daily.py), so a blank name is a row that cannot be matched
# to a book, cannot enter a play, and cannot be printed. It does not error --
# it silently disappears, which is why it went unnoticed.
#
# Found 2026-09-09 from "why did Sam Darnold over 0.5 rush yards not show up":
# it was scraped (goblin, under_or_over) and blanked here. That day 3,696 of
# 23,329 rows were affected -- 15.8% of the board, 2,618 of them NFL, and
# EVERY quarterback prop in the SEA/NE game. NFL is one of three leagues that
# cost credits to price, so this was deleting a chunk of the best-covered
# league from every report.
#
# All 3,696 had a usable `name`. Prefer display_name, fall back to name; a row
# with neither keeps its None rather than inventing a label.
NAME_FALLBACK_FIELD = "name"


def _index_included(payload: dict[str, Any]) -> dict[tuple[str, str], dict]:
    return {
        (item["type"], item["id"]): item for item in payload.get("included", [])
    }


def _related_id(projection: dict, rel_name: str) -> tuple[str, str] | None:
    rel = projection.get("relationships", {}).get(rel_name, {}).get("data")
    if isinstance(rel, dict) and "id" in rel and "type" in rel:
        return (rel["type"], rel["id"])
    return None


def normalize_page(payload: dict[str, Any], league_name: str) -> list[dict[str, Any]]:
    included = _index_included(payload)
    rows = []
    for proj in payload.get("data", []):
        attrs = proj.get("attributes", {})
        row: dict[str, Any] = {
            "projection_id": proj.get("id"),
            "league": league_name,
        }
        for f in PROJECTION_FIELDS:
            row[f] = attrs.get(f)

        player_key = _related_id(proj, "new_player")
        player_attrs = included.get(player_key, {}).get("attributes", {}) if player_key else {}
        for f in PLAYER_FIELDS:
            row[f"player_{f}"] = player_attrs.get(f)
        if not str(row.get("player_display_name") or "").strip():
            row["player_display_name"] = (
                player_attrs.get(NAME_FALLBACK_FIELD) or None)

        # Convenience flags for downstream EV logic
        row["tier"] = attrs.get("odds_type") or "standard"
        row["is_discounted"] = attrs.get("flash_sale_line_score") is not None or bool(
            attrs.get("is_promo")
        )
        rows.append(row)
    return rows


def normalize_snapshot(snapshot) -> list[dict[str, Any]]:
    league_names = {
        lg["id"]: lg.get("attributes", {}).get("name", lg["id"])
        for lg in snapshot.leagues
    }
    rows = []
    for league_id, pages in snapshot.responses.items():
        name = league_names.get(league_id, league_id)
        for payload in pages:
            rows.extend(normalize_page(payload, name))
    return rows
