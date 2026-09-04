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
#
# EXTENDED 2026-09-04 with four stats the board has started posting since, and
# with the one new trap in the packet. Taking the trap first, because it is the
# reason the fantasy-score rejection needs a second sentence:
#
#   baseball_mlb now lists `player_points`, label "Fantasy Points", and it is
#   CANONICAL -- player_points survives normalize_market untouched, because it
#   is basketball's points key. So unlike every other rejection in this block,
#   "hitter fantasy score" -> player_points would clear the namespace test in
#   tests/test_league_coverage.py AND mean roughly the right event, which the
#   NFL player_points trap ("Total Points Range", a banded game total) does not.
#   It is still wrong, on the book rather than the event: the sole quoting book
#   is `underdog`, a DFS pick'em app and a direct PrizePicks competitor. It is
#   outside CONSENSUS_BOOKS, so _usable() drops it as circular for the same
#   reason sleeper is dropped -- pricing a pick'em product off a pick'em product
#   measures nothing. 371 snapshots from one non-book is not a reference, and
#   the original objection stands underneath it anyway: each DFS site scores
#   fantasy differently, so underdog's points are not PrizePicks' points even
#   when both are called fantasy score.
#
# The four newly-posted stats:
#   * 1st Inning Runs Allowed (25 rows) / 1st Inning Walks Allowed (47) --
#     inning props. Books quote the full game, so this is the period-prop guard
#     in league form: a different event, exactly like MLBLIVE and CS2 MAPS 1-2.
#     The near misses are sleeper's player_first_inning_runs (one book, does not
#     normalise) and novig's exchange_first_inning_total, which is a TEAM total
#     rather than a pitcher's, so it would not join to a player row either.
#   * Pitches Thrown 95+ MPH (47 rows) -- a pitch-velocity prop. No book in the
#     packet quotes velocity in any form; there is no near miss to record.
#   * Pitcher Strikeouts (Combo) (45 rows) -- two starters added together.
#     draftkings does quote player_combined_pitcher_strikeouts_thrown (293
#     snapshots), and it fails twice over: it does not normalise, and it is a
#     multi-player composite, while match_board() joins one board row to one
#     player. Not the same event as any single pitcher's strikeout total.
# "Pitches Thrown" is on the same list and is absent here on purpose -- it is
# already None in MLB_MAP, and duplicating it would only add a second place to
# keep in step.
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
    # --- added 2026-09-04, reasons in the block above ---
    "1st inning runs allowed": None,
    "1st inning walks allowed": None,
    "pitches thrown 95+ mph": None,
    "pitcher strikeouts (combo)": None,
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
    # by betr only (96 snapshots on 2026-09-04). betr is not in DAILY_BOOKS, so
    # this prices nothing today -- it is here because it is the honest key for
    # the stat, and it starts working the day betr joins the book list.
    #
    # 2026-09-04: the SAME stat is also quoted as `player_passing_tds` (label
    # "11 Passing Tds", 247 snapshots) by bet365, caesars, hardrock and parx --
    # four consensus books, three of which the daily run already pays for. That
    # is the single most valuable blocked mapping in today's packet and it
    # cannot be made from this file: `player_passing_tds` has no entry in
    # PARLAY_TO_ODDS_MARKET, so index_props() drops those rows. Writing
    # "pass tds": "player_passing_tds" here would be the feed-key bug in rule 3
    # and would ALSO unmap the betr line that does work. One alias in
    # shared/feeds/parlayapi.py -- player_passing_tds -> player_pass_tds, beside
    # the player_passing_touchdowns entry already there -- turns 4 consensus
    # books on for CFB pass TDs. Flagged for the operator, out of scope here.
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

# ---------------------------------------------------------------------------
# 2026-09-04 coverage audit: ZERO new mappings, and that is the finding.
#
# The sweep was exhaustive rather than a spot check. For every market in every
# candidate sport key of data/coverage_evidence.json, use_this_key was run
# through the live normalize_market() to decide whether index_props() can even
# hold it, and the bookmaker list was intersected with CONSENSUS_BOOKS to decide
# whether it is a reference. That leaves 45 reachable canonical (league, key)
# pairs across the eight leagues in the packet, and the result is short:
#
#   * in the CONFIGURED leagues -- MLB 17, NFL 9, CFB 7 -- every one is already
#     mapped except the two player_points traps below: 16 of 17, 8 of 9, 7 of 7.
#     There is no unmapped stat in MLB, NFL or CFB with a two-sided
#     consensus-book market behind it. The board's remaining gap in those three
#     is not a mapping backlog.
#   * the rest sit in unconfigured leagues (SOCCER, EPL, TENNIS, CS2) and are
#     quoted by 0 of the 11 CONSENSUS_BOOKS -- novig, sleeper, underdog and
#     prizepicks only. Each is rejected in NO_BOOK_REFERENCE below with today's
#     numbers.
#   * three canonical keys are outright traps, all of them the same shape: a
#     name the index accepts attached to an event it does not describe. NFL
#     player_points is "Total Points Range", a banded game total, on four
#     consensus books; MLB player_points is genuinely "Fantasy Points" but only
#     from underdog; CS2/esports player_shots_on_goal is the NHL key carrying
#     "Headshots on Maps 1+2". The namespace test cannot catch any of them,
#     which is why all three are pinned by name in the tests instead.
#
# What would actually move coverage is not in this file. The largest blocked
# market in the packet is NCAAF `player_passing_tds` -- a straight two-sided
# passing-TD line on bet365, caesars, hardrock and parx -- which index_props()
# drops for want of one alias in shared/feeds/parlayapi.py. See CFB_MAP.
# ---------------------------------------------------------------------------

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
#
# Every reason below was re-derived from the 2026-09-04 packet rather than
# carried forward. The standard applied to each is the same three questions, in
# order: does the market survive normalize_market (or index_props never holds
# it), is it a two-sided over/under (or there is nothing to devig), and does any
# of the 11 CONSENSUS_BOOKS quote it (novig is an exchange and sleeper,
# underdog and prizepicks are pick'em products, so none of the four is a
# reference). A league needs all three to leave this dict.
NO_BOOK_REFERENCE: dict[str, str] = {
    # Re-probed 2026-09-04 across all six tennis keys; verdict unchanged and
    # the evidence is now sharper on two points the old reason glossed.
    #
    # First, the player menu on tennis/tennis_other is wider than "games won and
    # break points": player_games_won (4,775), player_games_played (2,133),
    # player_aces (1,470), player_double_faults, player_total_games,
    # player_total_games_won, player_fantasy_points. Not one of the seven
    # normalises, so index_props() drops every one of them before any map is
    # read -- and the books quoting them are sleeper, novig and PRIZEPICKS
    # itself, which is the purest circularity available: pricing the board
    # against the board.
    #
    # Second, the one canonical key is worse than "a different sport". It is
    # table_tennis player_points, bovada, and its label is "Odd/Even Total
    # Points" -- a parity market, so it is not an over/under at all and has no
    # pair to devig even setting the sport aside.
    #
    # Worth recording because it looks like the exception: tennis_atp/wta/
    # us_open DO carry a two-sided `totals` labelled "Total Games" on 6-7
    # consensus books, and the board has 603 Total Games rows. It is a MATCH
    # total with no player attached, while match_board() joins (player, market),
    # so there is nothing to join it to -- and `totals` is not canonical either.
    "TENNIS": "re-probed 2026-09-04: tennis/tennis_other carry seven player "
              "markets (games_won, games_played, aces, double_faults, "
              "total_games, total_games_won, fantasy_points) and none of them "
              "normalises, so index_props drops them all; 0 of 11 consensus "
              "books quote any of them -- only sleeper, novig and prizepicks "
              "itself, all excluded; tennis_atp/tennis_wta/tennis_atp_us_open "
              "list 5 game-level markets each and no player prop; the one "
              "canonical key under any tennis key is table_tennis "
              "player_points, which is both a different sport and an Odd/Even "
              "parity market rather than an over/under; and much of the board "
              "is set-level (1st Set Total Games), a period prop either way",
    # Re-probed 2026-09-02: the old reason ("soccer_epl returns nothing") is out
    # of date -- soccer_epl now lists 256 markets including two-sided goals,
    # assists and shots on target. It is still unusable, for a different reason:
    # those three come only from novig (a no-vig exchange, deliberately outside
    # CONSENSUS_BOOKS) and sleeper (DFS flat payout, excluded by _usable as
    # circular). No consensus book quotes an EPL player prop, so configuring it
    # would spend 9 credits a day to match zero rows.
    #
    # Held again 2026-09-04. soccer_epl's four normalising markets
    # (player_shots_on_target 2,540; player_shots 1,547; player_goals 823;
    # player_assists 787) are STILL carried by exactly novig and sleeper and by
    # no one else -- eleven consensus books and not one quotes an EPL player
    # prop. This is now the third consecutive day at zero, so the finding is
    # stable rather than a slate artifact.
    #
    # One new trap in the EPL candidate list, recorded because it is the kind
    # that passes every mechanical filter: the `esports` key carries
    # `player_shots_on_goal`, which is canonical (it is the NHL key), and the
    # board's Shots stat would name-match it. Its label is "Headshots on Maps
    # 1+2" -- Counter-Strike, reached from here only because a fixture list
    # collided. See the CS2 entry, which rejects the same row.
    # cricket_ipl / baseball_cpbl / esports_lol contribute nothing, and
    # esports_dota_2_epl_masters is a name collision on "EPL", not football.
    "EPL": "soccer_epl lists props, but only from novig (exchange, not in "
           "CONSENSUS_BOOKS) and sleeper (DFS flat payout, excluded); no "
           "consensus book quotes one -- re-confirmed 2026-09-04, still 0 of "
           "11 consensus books on all four normalising markets",
    # Re-probed 2026-09-04 across all six candidate keys. soccer_other is the
    # closest this league has ever come: five normalising markets, and
    # player_goals alone has 7,987 snapshots against 958 board rows. It fails on
    # the books, all three of them -- novig (exchange, outside CONSENSUS_BOOKS),
    # underdog and prizepicks (both DFS pick'em, both circular). Zero of the
    # eleven consensus books, same as EPL. soccer_epl matches that exactly;
    # soccer_usa_mls, soccer_ligue_1, soccer_ligue_2 and the NWSL key have no
    # normalising player market at all.
    #
    # Two extra traps here worth naming. soccer_other's player_shots_on_goal is
    # labelled "Shots Attempted" (underdog) -- canonical NHL key, soccer event,
    # and it would look like a clean match for the board's 1,453 Shots rows.
    # And 601 of the unmapped rows are Goal + Assist, a two-stat composite no
    # book quotes as one market; summing separate goals and assists lines is a
    # different event, not the same one priced twice.
    "SOCCER": "board league is a catch-all across competitions, so it maps to "
              "no single sport key; would need per-game league resolution. The "
              "sport keys add nothing anyway -- soccer_other/soccer_epl are "
              "novig, sleeper, underdog and prizepicks only (0 of 11 consensus "
              "books, re-confirmed 2026-09-04), and mls/ligue_1/ligue_2/nwsl "
              "carry no normalising player market at all",
    # Re-confirmed 2026-09-04 and the shape has not moved: baseball_kbo's five
    # markets are spreads / totals / moneyline / alternate_spreads /
    # alternate_totals from betmgm and pinnacle. All five are game-level, so
    # there is no player prop to reject on quality -- there is no player prop.
    # This is the cleanest illustration of rule 4 on the board: the 71
    # Hits+Runs+RBIs rows have a 6-consensus-book counterpart under
    # baseball_mlb, and borrowing batter_hits_runs_rbis for KBO would price
    # Korean hitters against nothing at all, because the key is only meaningful
    # inside the sport key that emits it.
    "KBO": "no player props from any book (0 rows); baseball_kbo lists 5 "
           "markets (spreads/totals/moneyline and their alternates, betmgm and "
           "pinnacle) and every one is game-level, so none normalises to a "
           "canonical player key. Re-confirmed 2026-09-04: the board's 71 "
           "Hits+Runs+RBIs rows have a perfect MLB counterpart "
           "(batter_hits_runs_rbis, 6 consensus books) and no KBO one -- a "
           "market key is not transferable across sport keys",
    "NPB": "no player props from any book (0 rows)",
    # Re-probed 2026-09-04 across all six CS2 keys. The tournament-specific keys
    # still carry 0-3 markets each and no player prop.
    #
    # CORRECTION to the old reason, which is now wrong on one clause and it is
    # the clause that mattered. It said the headshots market "does not
    # normalise". Since 2026-09-03 underdog has been emitting the same prop
    # under the key `player_shots_on_goal` -- label "Headshots on Maps 1+2", 56
    # snapshots -- and player_shots_on_goal IS canonical, because it is the NHL
    # key. So "maps 1-2 headshots" -> player_shots_on_goal would sail through
    # the namespace test in tests/test_league_coverage.py, which is the only
    # mechanical guard this file has. It is a key collision, not a match: the
    # canonical name reaching the index says nothing about the market behind it.
    #
    # It stays rejected on the two reasons that survive. The book is underdog, a
    # DFS pick'em competitor outside CONSENSUS_BOOKS and circular for the same
    # reason sleeper is; and one book at 56 snapshots is nothing to devig
    # against in any case. sleeper's larger player_kills_on_maps_1_2 (13,460)
    # and player_headshots_on_maps_1_2 (11,591) are unchanged: sleeper-only and
    # still non-normalising.
    #
    # The map-range objection is dropped rather than kept, because it was not
    # sound: the BOARD stat is also MAPS 1-2, so the two describe the same slice
    # of the match. The 1H/1Q guard is about a book quoting the full game
    # against a partial board line, which is not what happens here.
    "CS2": "re-probed 2026-09-04: the board's only CS2 stats are MAPS 1-2 "
           "Kills/Headshots; sleeper's player_kills_on_maps_1_2 and "
           "player_headshots_on_maps_1_2 do not normalise, and the one "
           "canonical market (underdog's player_shots_on_goal, which is the "
           "NHL key reused for Headshots on Maps 1+2) comes from a single DFS "
           "pick'em app that _usable excludes as circular, at 56 snapshots -- "
           "0 of 11 consensus books quote a CS2 player prop",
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
