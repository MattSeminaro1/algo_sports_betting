"""Per-league config: Odds API sport key + PrizePicks-stat -> market map.

Only leagues with real sportsbook player-prop coverage earn an entry here;
everything else on the PrizePicks board has no sharp reference and is skipped
by the matcher (no reference = no trustworthy edge).
"""

from __future__ import annotations

from batch_pickem.mlb_markets import PP_STAT_TO_ODDS_MARKET as MLB_MAP

WNBA_MAP: dict[str, str | None] = {
    "points": "player_points",
    "rebounds": "player_rebounds",
    "assists": "player_assists",
    "pts+rebs+asts": "player_points_rebounds_assists",
    "pts+rebs": "player_points_rebounds",
    "pts+asts": "player_points_assists",
    "rebs+asts": "player_rebounds_assists",
    "3-pt made": "player_threes",
    "blocked shots": "player_blocks",
    "steals": "player_steals",
    "turnovers": "player_turnovers",
    "fantasy score": None,
    "free throws made": "player_frees_made",
}

# Soccer (World Cup / any soccer league The Odds API covers).
# "Goals" is deliberately unmapped: books quote anytime-scorer (one-sided),
# which cannot be devigged as an over/under pair.
SOCCER_MAP: dict[str, str | None] = {
    "shots": "player_shots",
    "shots on target": "player_shots_on_target",
    "assists": "player_assists",
    "goals": None,
    "cards": None,
    "tackles": None,
    "fouls": None,
    "fouls drawn": None,
    "offsides": None,
    "passes attempted": None,
    "outfield fantasy score": None,
}

NFL_MAP: dict[str, str | None] = {
    "pass yards": "player_pass_yds",
    "rush yards": "player_rush_yds",
    "receiving yards": "player_reception_yds",
    "receptions": "player_receptions",
    "pass tds": "player_pass_tds",
    "pass attempts": "player_pass_attempts",
    "pass completions": "player_pass_completions",
    "int": "player_pass_interceptions",
    "rush+rec yards": "player_rush_reception_yds",
    "rush attempts": "player_rush_attempts",
    "kicking points": "player_kicking_points",
    "sacks": "player_sacks",
    "rush+rec tds": None,
    "fantasy score": None,
}

NHL_MAP: dict[str, str | None] = {
    "points": "player_points",
    "shots on goal": "player_shots_on_goal",
    "goals": "player_goals",
    "assists": "player_assists",
    "blocked shots": "player_blocked_shots",
    "goalie saves": "player_total_saves",
    "fantasy score": None,
}

# Keys are PrizePicks board league names. Leagues configured here activate
# automatically the moment (a) the board has rows for them and (b) The Odds
# API has upcoming events -- NFL/NBA/NHL sit dormant until their seasons.
LEAGUES: dict[str, dict] = {
    "MLB": {"sport_key": "baseball_mlb", "stat_map": MLB_MAP},
    "WNBA": {"sport_key": "basketball_wnba", "stat_map": WNBA_MAP},
    "WORLD CUP": {"sport_key": "soccer_fifa_world_cup", "stat_map": SOCCER_MAP},
    "NFL": {"sport_key": "americanfootball_nfl", "stat_map": NFL_MAP},
    "NBA": {"sport_key": "basketball_nba", "stat_map": WNBA_MAP},
    "NHL": {"sport_key": "icehockey_nhl", "stat_map": NHL_MAP},
}


def map_stat_for(league: str, pp_stat: str | None) -> str | None:
    cfg = LEAGUES.get(league)
    if not cfg or not pp_stat:
        return None
    return cfg["stat_map"].get(pp_stat.strip().lower())


def markets_for(league: str) -> list[str]:
    cfg = LEAGUES.get(league)
    if not cfg:
        return []
    return sorted({m for m in cfg["stat_map"].values() if m})


# High-coverage subsets to keep Odds API quota predictable.
# MLB includes the run-scoring markets because they carry the strongest
# same-team correlations (Runs x RBIs pooled lift 1.24x).
CHEAP_MARKETS: dict[str, list[str]] = {
    "MLB": ["batter_total_bases", "batter_hits", "pitcher_strikeouts",
            "batter_home_runs", "batter_hits_runs_rbis",
            "batter_runs_scored", "batter_rbis"],
    "WNBA": ["player_points", "player_rebounds", "player_assists",
             "player_threes", "player_points_rebounds_assists",
             "player_points_rebounds", "player_points_assists",
             "player_rebounds_assists"],
    "WORLD CUP": ["player_shots", "player_shots_on_target", "player_assists"],
    "NFL": ["player_pass_yds", "player_rush_yds", "player_reception_yds",
            "player_receptions"],
    "NBA": ["player_points", "player_rebounds", "player_assists",
            "player_threes", "player_points_rebounds_assists"],
    "NHL": ["player_points", "player_shots_on_goal", "player_goals",
            "player_total_saves"],
}
