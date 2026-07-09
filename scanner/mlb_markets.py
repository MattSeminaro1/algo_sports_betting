"""Mapping from PrizePicks MLB stat names to The Odds API market keys.

PrizePicks and The Odds API name the same stat differently, and some
PrizePicks stats (e.g. "Pitches Thrown") have no sharp sportsbook market at
all -- those map to None and get skipped (no reference = no edge we can trust).

The Odds API MLB player-prop market keys are documented at:
https://the-odds-api.com/sports-odds-data/betting-markets.html
"""

from __future__ import annotations

# PrizePicks stat_type (as it appears in the board) -> Odds API market key.
# Keys are lowercased for lookup. None means "no sharp equivalent -> skip".
PP_STAT_TO_ODDS_MARKET: dict[str, str | None] = {
    # Batter
    "hits": "batter_hits",
    "total bases": "batter_total_bases",
    "home runs": "batter_home_runs",
    "rbis": "batter_rbis",
    "runs": "batter_runs_scored",
    "runs scored": "batter_runs_scored",
    "hitter strikeouts": "batter_strikeouts",
    "walks": "batter_walks",
    "singles": "batter_singles",
    "doubles": "batter_doubles",
    "triples": "batter_triples",
    "stolen bases": "batter_stolen_bases",
    "hits+runs+rbis": "batter_hits_runs_rbis",
    "hits+runs+rbi": "batter_hits_runs_rbis",
    # Pitcher
    "pitcher strikeouts": "pitcher_strikeouts",
    "strikeouts": "pitcher_strikeouts",  # PP uses bare "Strikeouts" for pitchers
    "hits allowed": "pitcher_hits_allowed",
    "walks allowed": "pitcher_walks",
    "earned runs allowed": "pitcher_earned_runs",
    "pitching outs": "pitcher_outs",
    "outs recorded": "pitcher_outs",
    # PrizePicks-specific, no sharp market:
    "pitches thrown": None,
    "fantasy score": None,
}

# All markets we ever request from the Odds API, deduped (drops Nones).
ALL_MLB_MARKETS: list[str] = sorted(
    {m for m in PP_STAT_TO_ODDS_MARKET.values() if m}
)

# A cheap, high-overlap subset for a first plumbing test (keeps quota tiny).
# These four cover the bulk of the PrizePicks MLB board (Total Bases, Hits,
# Pitcher Ks, Home Runs are the highest-volume stat types).
CHEAP_MLB_MARKETS: list[str] = [
    "batter_total_bases",
    "batter_hits",
    "pitcher_strikeouts",
    "batter_home_runs",
]


def map_stat(pp_stat_type: str | None) -> str | None:
    """PrizePicks stat name -> Odds API market key, or None if unmapped/skip."""
    if not pp_stat_type:
        return None
    return PP_STAT_TO_ODDS_MARKET.get(pp_stat_type.strip().lower())
