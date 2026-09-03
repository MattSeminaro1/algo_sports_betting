"""Per-league config: Odds API sport key + PrizePicks-stat -> market map.

Only leagues with real sportsbook player-prop coverage earn an entry here;
everything else on the PrizePicks board has no sharp reference and is skipped
by the matcher (no reference = no trustworthy edge).

THE ONE RULE FOR EVERY VALUE IN THESE MAPS: it must be a CANONICAL market key,
meaning one that normalize_market() emits. The feed speaks a different
namespace -- it sends player_hits and player_receiving_yards, and
PARLAY_TO_ODDS_MARKET turns those into batter_hits and player_reception_yds
before index_props() builds the index that match_board() searches. A map
written in the feed namespace looks configured and matches nothing, silently.
There is no error and no warning; the league simply reports zero.

Two ways to get it wrong, both seen in this file:
  * a feed alias of a real market (player_receiving_yards) -- the rows are
    indexed, but under the canonical name, so the lookup misses;
  * a key normalize_market() does not know at all (player_longest_reception) --
    index_props() drops those rows outright, so no key can reach them from
    here. Those need an alias in shared/feeds/parlayapi.py first.

tests/test_league_coverage.py enforces this against normalize_market itself.
"""

from __future__ import annotations

from batch_pickem.mlb_markets import PP_STAT_TO_ODDS_MARKET as MLB_MAP

# MLB board stats with no key in MLB_MAP, checked against the 2026-09-03 packet
# and rejected here rather than left absent. `.get()` returns None either way,
# so this changes no behaviour -- it changes the record, which is the point: the
# audit was re-probing these every morning and finding the same nothing.
#
# 1,929 board rows sit behind these nine stats, ~13% of the MLB board, and
# baseball_mlb carries no market for any of them. The near misses, so the next
# reader does not have to look them up again:
#   * fantasy score -- the only fantasy-points markets in the whole packet are
#     sleeper's (EPL goalie_fantasy_points); sleeper is DFS flat payout and
#     _usable() drops it as circular. Nothing else quotes a composite, and each
#     DFS site scores it differently anyway, so a book line would not be the
#     same event even if one existed.
#   * pitch counts (thrown/seen, balls, strikes) -- the closest thing in
#     baseball_mlb is bovada's player_squares_game_(starting_pitcher_strikes),
#     a grid game rather than an over/under on a player total, and it does not
#     normalise. player_strikeouts_thrown_milestones is one-sided.
#   * plate appearances / batters faced -- no market at any of the 14 books.
# Written here and not in mlb_markets.py because this job may only edit this
# file; merged below so map_stat_for() sees one map.
MLB_UNPRICEABLE: dict[str, None] = {
    "hitter fantasy score": None,
    "pitcher fantasy score": None,
    "strikes counted": None,
    "balls counted": None,
    "balls thrown": None,
    "strikes thrown": None,
    "pitches seen": None,
    "plate appearances": None,
    "batters faced": None,
}

# MLB_MAP stays the source of truth for what MLB *can* price; this only adds
# explicit rejections on top. A key must never appear in both with different
# values, which the tests pin.
MLB_STAT_MAP: dict[str, str | None] = {**MLB_MAP, **MLB_UNPRICEABLE}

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
    # --- the rest of the NFL board, checked 2026-09-02 and rejected ---
    # Only anytime / first / last / "2+ TDs" markets exist. All one-sided.
    "player touchdowns": None,
    "rec tds": None,
    "rush tds": None,
    # Two-sided on bet365 and FanDuel, but player_longest_reception has no
    # entry in PARLAY_TO_ODDS_MARKET, so index_props() drops the rows before
    # the map is read. Same for longest rush. Needs a parlayapi.py alias, not
    # a map entry -- see the CFB note above.
    "longest reception": None,
    "longest rush": None,
    # Sleeper is the only book quoting these, and Sleeper is a DFS flat-payout
    # app that _usable() excludes as circular (it is a PrizePicks competitor,
    # not a reference). Zero usable rows behind all three.
    "longest completion": None,
    "pass+rush yds": None,
    "fg made": None,
    # player_rushing_receiving_yards is carried by 7 books, but it does not
    # normalise either, and the canonical player_rush_reception_yds is never
    # emitted for the NFL. "rush+rec yards" is the older board spelling; the
    # board says "Rush+Rec Yds" today, so both are listed.
    "rush+rec yards": None,
    "rush+rec yds": None,
    # No targets market at any book in the packet.
    "rec targets": None,
    # --- 2026-09-03 re-probe: one new trap, no new mappings ---
    # americanfootball_nfl now lists `player_points`, and it DOES normalise
    # (player_points is canonical for basketball), carried by betmgm, bovada,
    # draftkings and fanduel -- four consensus books, which is exactly the
    # profile rule 5 says to prefer. It is still wrong for every stat here: its
    # label is "Total Points Range", a banded team/game total, not a player
    # over/under. Mapping "player touchdowns" to it would score a clean name
    # match on `player_` and price a receiver against a game total. Nothing in
    # NFL_MAP may point at player_points; the tests pin that.
    #
    # Everything else on the NFL board was re-checked and the reasons above
    # still hold: interceptions (5 books) and rushing/passing attempts (5-6
    # books) are genuine two-sided markets that normalise to nothing, and
    # extra_point_made / field_goal_made are sleeper-only.
}

# College football.
#
# CORRECTED 2026-09-02. This map used to hold player_receiving_yards /
# player_rushing_yards / player_passing_yards on the belief that NCAAF names
# the same stat differently from the NFL. It does not. Those are FEED keys:
# PARLAY_TO_ODDS_MARKET translates player_receiving_yards -> player_reception_yds
# for every sport, so the index that match_board() searches is keyed by the NFL
# spelling in both leagues. The map asked for a key the index never contains.
#
# It failed exactly the way the old comment warned about, one namespace over.
# Proof from data/matched_latest.jsonl (2026-09-02, 4,330 CFB board rows):
#
#     CFB  player_receptions        104   <- canonical key, matched
#     CFB  player_pass_completions   14   <- canonical key, matched
#     CFB  player_kicking_points     13   <- canonical key, matched
#     (no rows at all for receiving/rushing/passing yards)
#
# 131 matched rows out of 4,330, while bet365 carried 1,196 receiving-yards
# snapshots that day. The three canonical entries priced; every feed-key entry
# priced nothing. Rewritten below in the canonical namespace, which is what
# normalize_market() emits and therefore what this file must speak.
#
# Books: receiving/rushing/passing yards are carried by bet365, betr, caesars,
# hardrock and parx. bet365 is DAILY_BOOKS[0], so these land on the daily run.
#
# This also corrects docs/live_ui.md, which said CFB had no book coverage at
# all. It had none through the OLD pipeline; the ParlayAPI feed carries it.
CFB_MAP: dict[str, str | None] = {
    "receiving yards": "player_reception_yds",
    "rush yards": "player_rush_yds",
    "pass yards": "player_pass_yds",
    "receptions": "player_receptions",
    "pass completions": "player_pass_completions",
    "kicking points": "player_kicking_points",
    # Thin but real and correctly named: an over/under passing-TD line, carried
    # by betr only (83 snapshots). betr is not in DAILY_BOOKS, so this prices
    # nothing today -- it is here because it is the honest key for the stat, and
    # it starts working the day betr joins the book list.
    "pass tds": "player_pass_tds",
    # Reachable market, unreachable key. The feed quotes these two-sided on
    # bet365, but normalize_market() has no entry for player_longest_reception /
    # player_longest_rush / player_longest_completion / player_rushing_attempts
    # / player_passing_attempts, so index_props() DROPS those rows before the
    # map is ever consulted. Naming them here would look configured and price
    # nothing, which is the bug above. Priceable only after an alias is added to
    # PARLAY_TO_ODDS_MARKET in shared/feeds/parlayapi.py -- out of scope here.
    "longest reception": None,
    "longest rush": None,
    "longest completion": None,
    "rush attempts": None,
    "pass attempts": None,
    # On the board, with no two-sided market behind them. Listed explicitly so
    # a future reader sees they were considered and rejected, not overlooked:
    # touchdown and FG props are quoted as anytime/milestone markets only.
    "player touchdowns": None,
    # Refined 2026-09-03. "anytime/milestone only" was true of Player
    # Touchdowns (anytime/first/last/2+/3+ across 5-6 books) but not quite of
    # these two: betr does quote a straight "Receiving TD" / "Rushing TD" /
    # "Rush+Rec TD" line. They stay None for the OTHER reason in this file --
    # player_receiving_touchdowns / player_rushing_touchdowns /
    # player_rushing_receiving_touchdowns normalise to nothing, so index_props()
    # drops them -- and betr is one book, below the bar in any case.
    "rec tds": None,
    "rush tds": None,
    "int": None,
    "fg made": None,
    "pat made": None,
    "pass+rush yds": None,
    "rush+rec yds": None,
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
    "MLB": {"sport_key": "baseball_mlb", "stat_map": MLB_STAT_MAP},
    "WNBA": {"sport_key": "basketball_wnba", "stat_map": WNBA_MAP},
    "WORLD CUP": {"sport_key": "soccer_fifa_world_cup", "stat_map": SOCCER_MAP},
    "NFL": {"sport_key": "americanfootball_nfl", "stat_map": NFL_MAP},
    "NBA": {"sport_key": "basketball_nba", "stat_map": WNBA_MAP},
    "NHL": {"sport_key": "icehockey_nhl", "stat_map": NHL_MAP},
    "CFB": {"sport_key": "americanfootball_ncaaf", "stat_map": CFB_MAP},
}

# Leagues on the PrizePicks board with NO usable book reference, and why.
# Kept as a record so the same probe is not run twice: each was checked across
# all three DAILY_BOOKS on 2026-09-01 and returned zero two-sided rows, which
# is what a devig needs. A league here is scraped and stored, just never
# priced -- absence of a reference, not absence of interest.
NO_BOOK_REFERENCE: dict[str, str] = {
    # Reason rewritten 2026-09-03: the old one ("0 rows") was out of date and
    # would have sent the next reader looking for rows that are now there. The
    # tennis sport keys DO carry player markets today -- player_games_won
    # (8,483 snapshots) and player_breakpts_won (1,120), which name Total Games
    # Won and Break Points Won on the board almost exactly. Both are sleeper's,
    # and both normalise to nothing, so they are two independent blockers deep.
    # tennis_atp / tennis_wta / tennis_atp_us_open list 5 markets each and not
    # one is a player prop. Verdict unchanged, evidence replaced.
    "TENNIS": "tennis/tennis_other list player_games_won and "
              "player_breakpts_won, but only from sleeper (DFS flat payout, "
              "excluded by _usable as circular) and neither normalises, so "
              "index_props drops them; tennis_atp/tennis_wta carry no player "
              "prop at all; the only canonical market under any tennis key is "
              "table_tennis player_points, a different sport, and much of the "
              "board is set-level (1st Set Total Games), a period prop either "
              "way",
    # Re-probed 2026-09-02: the old reason ("soccer_epl returns nothing") is out
    # of date -- soccer_epl now lists 256 markets including two-sided goals,
    # assists and shots on target. It is still unusable, for a different reason:
    # those three come only from novig (a no-vig exchange, deliberately outside
    # CONSENSUS_BOOKS) and sleeper (DFS flat payout, excluded by _usable as
    # circular). No consensus book quotes an EPL player prop, so configuring it
    # would spend 9 credits a day to match zero rows.
    #
    # Held on re-probe 2026-09-03, now with the other five candidate keys
    # checked too: soccer_epl's four normalising markets are still novig and
    # sleeper only, its tenbet entries are to-score legs (one-sided), and
    # cricket_ipl / esports_lol / soccer_uae_pro_league contribute nothing. The
    # esports_dota_2_epl_masters key is a name collision on "EPL", not a
    # football league.
    "EPL": "soccer_epl lists props, but only from novig (exchange, not in "
           "CONSENSUS_BOOKS) and sleeper (DFS flat payout, excluded); no "
           "consensus book quotes one",
    # Re-probed 2026-09-03 across all six candidate sport keys, which is more
    # than the two the old reason names. soccer_usa_mls and soccer_ligue_1 turn
    # out to have a deep player-prop menu -- and every single entry is a
    # to-score / hat-trick / score-and-win parlay leg from tenbet, one-sided by
    # construction. soccer_ligue_2 and the NWSL key have no player market at
    # all. So both halves of the reason still hold.
    "SOCCER": "board league is a catch-all across competitions, so it maps to "
              "no single sport key; would need per-game league resolution. The "
              "sport keys add nothing anyway -- soccer_other/soccer_epl are "
              "novig and sleeper only (same as EPL), and mls/ligue_1 carry "
              "tenbet to-score/hat-trick legs, which are one-sided",
    "KBO": "no player props from any book (0 rows); baseball_kbo lists 5 "
           "markets and not one of them normalises to a canonical key. "
           "Re-confirmed 2026-09-03: the board's 71 Hits+Runs+RBIs rows have a "
           "perfect MLB counterpart (batter_hits_runs_rbis, 9 books) and no KBO "
           "one -- a market key is not transferable across sport keys",
    "NPB": "no player props from any book (0 rows)",
    # Re-probed 2026-09-03 across all six CS2 keys. The tournament-specific
    # keys carry 0-3 markets each and no player prop. esports_cs2 has the two
    # the board wants, and they fail three separate ways at once.
    "CS2": "the board's only CS2 stats are MAPS 1-2 Kills/Headshots, and the "
           "only markets for them (player_kills_on_maps_1_2, "
           "player_headshots_on_maps_1_2) are sleeper-only, do not normalise, "
           "and are map-range props rather than the full match -- a different "
           "event, like the 1H/1Q guard",
    "LoL": "esports props are not carried two-sided",
    "VAL": "esports props are not carried two-sided",
    "UFC": "fight props are one-sided (method/round markets)",
    "MLBLIVE": "in-play inning props; books quote the full game, a different "
               "event -- see the period-prop guard",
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
    # The four with the most two-sided rows on bet365, which is the only book
    # quoting NCAAF two-sided at all. Canonical keys, corrected 2026-09-02
    # alongside CFB_MAP -- this list is passed to the Odds API as a `markets=`
    # filter, and the feed spellings are not Odds API keys either.
    "CFB": ["player_reception_yds", "player_rush_yds",
            "player_receptions", "player_pass_yds"],
}
