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
#
# RE-PROBED 2026-09-06. Every one of the eleven MLB stats the packet lists as
# unmapped is already an explicit None here or in MLB_MAP; no MLB stat needed
# adding, and no MLB stat became priceable. Two near misses are new enough to
# be worth the ink, both of the same shape -- a market whose NAME is the board
# stat and whose EVENT is not:
#   * plate appearances (232 rows) -- betmgm now quotes
#     `player_1st_plate_appearance`, label "1st plate appearance", 237
#     snapshots. It is the closest string match anything has ever offered this
#     stat, and it is a market on the OUTCOME of one plate appearance, not a
#     count of how many a hitter gets. It does not normalise either, so
#     index_props drops it, but the event objection is the one that would still
#     stand if an alias existed. Rule 1 in one row.
#   * hitter fantasy score (1,542 rows, the largest unmapped stat on the MLB
#     board) -- `player_hitter_fantasy_score` is quoted at 810 snapshots by
#     PRIZEPICKS AND NOBODY ELSE. Pricing the board against the board measures
#     exactly nothing; _usable() drops it as a DFS flat payout. The underdog
#     `player_points` trap described above is unchanged at 346 snapshots, still
#     underdog-only.
# Also re-checked and unchanged: `player_bat_walks` (24,740 snapshots) and
# `player_strike_outs` (2,958) normalise to batter_walks / pitcher_strikeouts
# but are sleeper-only, so the consensus behind those two keys comes entirely
# from `player_walks` (4 consensus books) and the line-split `player_strikeouts`
# (10 consensus books). Both stats already map; nothing to change.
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

# Serves both WNBA and NBA. Nothing changed here on 2026-09-08, but one thing
# was SEEN here and is worth the ink, because it arrived from an odd direction:
# the FIBA league's candidate list includes basketball_nba and basketball_wnba,
# so today's packet carries a market listing for both leagues even though
# neither had a board row to audit.
#
# In that listing, the canonical `player_points` key for BOTH basketball sports
# is labelled as a game market:
#     basketball_nba   player_points  "Both Teams to Score 109+ Points and
#                                      Winner"   7,476 snaps  bovada, fanduel
#     basketball_wnba  player_points  "Both Teams to Score 68+ Points and
#                                      Winner"     918 snaps  bovada, fanduel
# bovada and fanduel are both CONSENSUS_BOOKS, and "points" above maps straight
# at that key -- the same shape as the NFL "1Q Pass TDs" hazard recorded in
# NFL_MAP, a canonical key collecting an event that is not a player over/under.
#
# NOT ACTED ON, and the evidence is why. The packet gives ONE label per market
# key, sampled, not a per-row audit; the same listing labels player_rebounds "23
# Rebounds" and player_threes "21 3Fgm", which are ordinary player lines, so the
# key is plainly carrying real player props too and the sample landed on a
# parlay. Unmapping "points" on that would delete the single largest mapping in
# basketball to be rid of a market that may well be a minority of its rows.
# Neither league had board rows today, so there was nothing to measure it
# against either. FLAGGED FOR THE OPERATOR: the check is a per-row look at what
# player_points actually holds for basketball_wnba once the board posts WNBA
# rows again, and the fix, if it is one, is a split in parlayapi.py rather than
# anything writable here.
#
# CHECKED 2026-09-19, AND THE HYPOTHESIS ABOVE WAS RIGHT: the sample landed on
# a parlay. The board posted 512 bettable WNBA rows, so props_multi was run
# per-row against live basketball_wnba, and player_points holds ordinary
# two-sided player lines:
#
#     player "Alyssa Thomas"  market "Points"  period FULL
#     line 14.5  over_price -116  under_price -115
#
# 80 of 80 fetched rows passed _usable and index_props built 62 matchable
# (player, market) pairs. Angel Reese, Kamilla Cardoso and Rhyne Howard are
# among the players; none of it is a game market. NO SPLIT NEEDED, and nothing
# here should be unmapped.
#
# Two things worth knowing for the next look. The feed returns the ALT and
# MILESTONE variants far more often than the canonical keys
# (player_points_alt 261 rows against player_points 65, plus a full ladder of
# player_threes_made_milestones_N_or_more) -- the milestones are one-sided,
# rule 2, and must stay unmapped. And basketball_wnba answered HTTP 503
# "props_temporarily_busy" for every book on one of three consecutive
# attempts; a single empty fetch is not evidence the market is gone.
#
# Two neighbouring traps in the same listing, recorded so they are not mistaken
# for coverage later: fanduel's player_rebounds "To Record 6+ Rebounds" and
# player_assists "To Record 6+ Assists" under basketball_nba are MILESTONE
# markets -- one-sided, nothing to devig, rule 2 -- and they wear canonical keys.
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
    # --- added 2026-09-18: two stats new to the WNBA board, both rejected ---
    # Points (Combo) (36 rows) -- two players' points added together, the same
    # shape as MLB's "Pitcher Strikeouts (Combo)" and LOL's "MAPS 1-3 Kills
    # (Combo)", and rejected the same way. match_board() joins one board row to
    # ONE player, so a multi-player composite has nothing to join to before the
    # market question is even asked; and no book quotes one anyway. "Combo"
    # appears nowhere in basketball_wnba's listing, and that listing reaches
    # down to 8-snapshot markets, so it is effectively complete rather than
    # truncated by volume -- absent here means absent, not unlisted.
    # FG Attempted (33 rows) -- `player_fg_attempted`, 36 snapshots,
    # PRIZEPICKS AND NOBODY ELSE, which is the board priced against the board;
    # it does not normalise either, so index_props drops it before any map is
    # read. Its three neighbours are the same in both respects
    # (player_3_pt_attempted 26 snapshots, player_free_throws_attempted 11,
    # player_two_pointers_attempted 9, all prizepicks). The only attempt-shaped
    # market on real books is `player_first_fg_scorer` (betrivers and parx, 120
    # snapshots), and a FIRST-scorer market is one-sided under rule 2 and a
    # different event besides -- who shoots first, not how many a player takes.
    "points (combo)": None,
    "fg attempted": None,
    # --- added 2026-09-22: the two stats this map had no entry for at all ---
    # WNBA is back in the packet for the first time since 2026-09-19, at 3,722
    # board rows and 87.0% mapped -- the second best-covered league on the
    # board. Its whole remaining gap is 354 rows across five stats, and three
    # of those five were already explicit Nones above. These are the other two,
    # and BOTH are the same error the 2026-09-18 note was written to forestall:
    # a board stat whose canonical near-neighbour is already mapped to a
    # DIFFERENT stat, so mapping it would not merely be wrong, it would point
    # two board stats at one market and price them identically.
    #
    # 3-PT Attempted (38 rows) -- `player_3_pt_attempted`, 25 snapshots,
    # PRIZEPICKS AND NOBODY ELSE, and it does not normalise, so index_props
    # drops it before any map is read. The trap is `player_threes`: canonical,
    # 867 snapshots, 6 consensus books (bet365, caesars, draftkings, fanduel,
    # fliff, parx), and its labels are "3-PT Made" and "3-Pointers Made". It is
    # ATTEMPTS against MAKES -- rule 1, and "3-pt made" already points at it,
    # so the collision is visible two lines up in this same dict.
    # Offensive Rebounds (32 rows) -- `player_offensive_rebounds`, 19
    # snapshots, prizepicks alone, non-normalising, with
    # `player_defensive_rebounds` (10 snapshots, prizepicks) beside it in the
    # same shape. The trap here is `player_rebounds`: canonical, 7 consensus
    # books, the single largest WNBA mapping. Offensive rebounds are a SUBSET
    # of total rebounds, not a synonym for them, so pricing an offensive-board
    # line off a total-board line prices the wrong quantity -- and "rebounds"
    # already points at that key, the same double-mapping as above.
    #
    # Both are recorded rather than left absent because `.get()` returns None
    # either way; this changes the record, not the behaviour. The 2026-09-18
    # note above listed player_3_pt_attempted at 26 snapshots as a NEIGHBOUR of
    # FG Attempted, before the board posted a single 3-PT Attempted row; it now
    # posts 38, so the stat earns its own entry rather than living inside
    # another stat's parenthesis.
    "3-pt attempted": None,
    "offensive rebounds": None,
    # --- added 2026-09-23: the NBA's only unmapped stat, and the reason this
    # map was reopened at all. NBA is BELOW the packet's cut -- gather() sorts
    # by unmapped rows and stops at eight leagues, and the NBA board has four
    # unmapped rows -- so nothing about it could appear in today's evidence.
    # It was found by running board_gaps() directly, past the cap, the same
    # way LA LIGA was rescued on 2026-09-19.
    #
    # Double-Double (4 rows) -- rule 2, and absent besides. A double-double is
    # a YES/NO on one player reaching double figures in two categories; there
    # is no over/under and so no second side to devig, which is the same
    # objection that rejects anytime-scorer in both football leagues. The
    # question does not reach the books, but for the record it would fail
    # there too: "double" appears nowhere in basketball_nba's 418-market
    # listing, and that listing runs down to 24-snapshot markets, so this is
    # absence rather than a volume cut. (Superseded 2026-10-23: the listing
    # now has `player_double_double`, a yes/no market -- see Triple-Double.)
    #
    # Below MIN_ROWS=25 and recorded anyway, because 4 rows is the whole of
    # the NBA's gap: the league is 192 rows at 97.9% mapped, and leaving its
    # one hole silently absent would make the best-covered league on the board
    # the only one with an unexplained stat.
    "double-double": None,
    # --- 2026-09-28: NINE stats absent from this map, and one fact about
    # basketball_wnba that has to be read before any of them.
    #
    # THE LISTING SHRANK AND THIS MAP WAS NOT TOUCHED. basketball_wnba lists
    # 157 markets today and exactly SIX of them normalise: player_points
    # (5,739 snapshots, 7 consensus books), player_rebounds (6,737, 7),
    # player_assists (765, 7), player_threes (462, 5), player_pts_rebs ->
    # player_points_rebounds (684, 5), player_pts_asts ->
    # player_points_assists (586, 5), plus player_pts_rebs_asts /
    # player_pra -> player_points_rebounds_assists (415, 6). THREE MAPPED KEYS
    # ARE ABSENT FROM ALL 157: player_blocks, player_steals and
    # player_frees_made, and player_rebs_asts is present. Not one of the three
    # is unmapped on that basis -- this is the empty-NCAAF-slate rule applied
    # to a league whose season is ending rather than starting, and the cost is
    # the same asymmetry: unmapping three working keys on one day's listing
    # would cost every row they price to save nothing. Recorded because it is
    # also the reason the nine rejections below cannot lean on book counts --
    # there are no books behind these markets to count, because the markets
    # are not there at all.
    #
    # ALL NINE WERE INVISIBLE TO THE PACKET, and for two different reasons
    # worth separating. Three of them clear the audit's MIN_ROWS=25 bar and
    # DID appear in today's packet as unmapped stats -- they were simply
    # absent from this dict, which `.get()` makes indistinguishable from
    # rejected. The other six sit under the 25-row floor gather() applies
    # before a league is assembled, so no packet could ever have shown them;
    # board_gaps() was run directly to find them, the stat-level version of
    # going past the 8-league cap.
    #
    #   * Blks+Stls (26 rows) -- a two-stat composite of ONE player, so unlike
    #     "points (combo)" it is not the multi-player objection. It fails on
    #     the market instead: there is NO blocks-plus-steals market anywhere in
    #     the 157, no canonical key for one in PARLAY_TO_ODDS_MARKET, and the
    #     two components are themselves absent today. Summing a blocks line and
    #     a steals line prices them as independent, which is SOCCER_MAP's
    #     "goal + assist" objection in basketball; a composite needs its own
    #     market.
    #   * FG Made (26) -- no field-goals-made market of any spelling in the
    #     157. The only FG-shaped entry is betrivers' player_first_fg_scorer
    #     (30 snapshots), who scores FIRST rather than how many a player makes:
    #     one-sided under rule 2 and a different event under rule 1. It is also
    #     blocked deeper than the alias backlog, exactly like NFL's "fg made" --
    #     there is no field-goal key anywhere in _CANONICAL_MARKETS, so this
    #     would need a NEW CANONICAL KEY as well as an alias before any value
    #     written here could reach the index.
    #   * Free Throws Attempted (26) -- no free-throw market of any kind in the
    #     157 today. The trap is `player_frees_made`, canonical and ALREADY
    #     MAPPED to "free throws made" four lines above: attempts are not
    #     makes (rule 1), and pointing a second board stat at it would price
    #     two different quantities off one line, the same double-mapping the
    #     2026-09-22 note rejected for 3-PT Attempted and Offensive Rebounds.
    #   * Two Pointers Attempted (15) and Two Pointers Made (15) -- absent from
    #     the 157 in both directions. The 2026-09-18 note recorded
    #     player_two_pointers_attempted at 9 snapshots from prizepicks; it is
    #     gone today, so these are absence on top of circularity. The trap for
    #     "made" is player_points, which counts POINTS rather than shots and is
    #     already mapped to "points".
    #   * Defensive Rebounds (11) -- absent today; the 2026-09-22 note had it
    #     at 10 snapshots from prizepicks. Same shape as Offensive Rebounds
    #     rejected that day: a SUBSET of player_rebounds, which is already
    #     mapped to "rebounds" on 7 consensus books, so taking it would price
    #     the wrong quantity AND double-map the largest WNBA mapping.
    #   * Assists (Combo) (14), Rebounds (Combo) (13), 3-PT Made (Combo) (9) --
    #     two players added together, nothing for match_board() to join to,
    #     the rejection "points (combo)" carries since 2026-09-18. The only one
    #     that exists at all is prizepicks' player_3_pt_made_combo at FIVE
    #     snapshots, 0 of 11 consensus and non-normalising; the other two are
    #     absent from the 157 entirely.
    "blks+stls": None,
    "fg made": None,
    "free throws attempted": None,
    "two pointers attempted": None,
    "two pointers made": None,
    "defensive rebounds": None,
    "assists (combo)": None,
    "rebounds (combo)": None,
    "3-pt made (combo)": None,
    # --- added 2026-09-30: four stats with NO ENTRY IN THIS MAP AT ALL,
    # found the way the 2026-09-28 nine were -- board_gaps() run past
    # gather()'s 8-league cap and past its MIN_ROWS=25 floor. All four are
    # under the floor, so no packet could have shown them at any cap. Read
    # against the FULL 155-market basketball_wnba listing, not the packet's
    # 80-market cut. ---
    #
    #   * Quarters with 3+ Points (16 rows), Quarters with 4+ Points (11),
    #     Quarters with 5+ Points (8) -- RULE 7, and it settles all three
    #     before the books are reached. The board line is a count of QUARTERS
    #     clearing a per-quarter threshold; a book quotes the full game, so
    #     even a perfect full-game points market is a different event, the
    #     same objection that rejects NFL's "Quarters with 10+ Rush Yards"
    #     family. The trap is `player_points`, canonical, 8 consensus books,
    #     already mapped to "points" -- pointing a quarter-count stat at a
    #     full-game total would price four thresholds off one line AND
    #     double-map the largest WNBA mapping. For the record the market side
    #     is empty too: no quarters-with market of any spelling in the 155,
    #     and prizepicks' `player_points_1st_quarter` (19 snapshots) beside
    #     it is a single quarter's points, which is rule 7 from the other
    #     direction rather than a count.
    #   * Minutes Played (4 rows) -- absent, and the absence is stated with
    #     the listing it was read from because "no market exists" is the
    #     wording this file keeps having to correct. No minutes, time-played
    #     or usage market of any spelling appears in the 155; the nearest
    #     things matching /minute|time/ are bovada's game-level
    #     `half_time_/_full_time` (10 snapshots) and
    #     `will_the_game_go_to_overtime?` (3), neither of which has a player
    #     to join to. There is no minutes-played key among the 47 in
    #     _CANONICAL_MARKETS either, so this is the two-change shape: a new
    #     canonical key AND an alias, both in parlayapi.py, before any value
    #     written here could reach the index.
    "quarters with 3+ points": None,
    "quarters with 4+ points": None,
    "quarters with 5+ points": None,
    "minutes played": None,
    # --- added 2026-10-21: the NBA's only unmapped stat in today's packet ---
    # Personal Fouls (185 rows) -- `player_personal_fouls`, 1,173 snapshots,
    # PRIZEPICKS AND NOBODY ELSE, which is the board priced against the board
    # (rule 5: prizepicks never counts toward a consensus). Read from the FULL
    # basketball_nba listing (272 markets, re-fetched via sport_markets(), not
    # the packet's cut), and "foul" matches no other market in it. It does not
    # normalise either, and there is no fouls key in _CANONICAL_MARKETS, so
    # index_props would drop it before any map is read -- the two-change
    # shape (new canonical key AND alias in parlayapi.py) even if a real book
    # arrived. Soccer's "fouls" above is a different sport's stat, rejected on
    # its own evidence, and none of its keys carry across (rule 4).
    "personal fouls": None,
    # --- added 2026-10-22: the NBA's only unmapped stat in today's packet ---
    # Dunks (156 rows) -- `player_dunks`, 260 snapshots, PRIZEPICKS ALONE,
    # the same shape as Personal Fouls above: the board priced against the
    # board, 0 of 11 consensus books. Read from the FULL basketball_nba
    # listing (197 markets, re-fetched via sport_markets()), and "dunk" and
    # "slam" match no other market in it, so this is absence, not a volume
    # cut. It does not normalise and there is no dunks key in
    # _CANONICAL_MARKETS. The tempting neighbour is player_points, which
    # counts points from every kind of basket -- a dunk count is a subset of
    # made field goals, not a points line (rule 1).
    "dunks": None,
    # --- added 2026-10-23: the NBA's only unmapped stat in today's packet ---
    # Triple-Double (33 rows) -- rule 2, the same objection as Double-Double
    # above. basketball_nba now DOES list it: `player_triple_double` ("To
    # Record a Triple Double", 477 snapshots; draftkings and fliff are the
    # consensus books, plus novig/prizepicks/underdog) and prophetx's
    # `prophetx_player_to_record_a_triple_double` (2,987, prophetx alone).
    # Both are YES/NO on one event with no line to sit over or under, and
    # neither normalises, so index_props drops them before any map is read.
    # The same listing now carries `player_double_double` too (7,187
    # snapshots, draftkings + fliff), which makes the 2026-09-23 note's
    # "double appears nowhere" out of date -- the verdict there is unchanged,
    # for the same yes/no reason, but it now rests on rule 2 alone.
    "triple-double": None,
}

# HAZARD ON THIS MAP, CONFIRMED LIVE 2026-09-23 AND NOT ACTED ON.
#
# The 2026-09-19 note above closes by recording two traps "in the same
# listing ... under basketball_nba": fanduel's player_rebounds "To Record 6+
# Rebounds" and player_assists "To Record 6+ Assists", milestone markets
# wearing canonical keys. That note was written on a day NBA HAD NO BOARD
# ROWS, so it was a hazard nobody could act on or measure.
#
# The NBA board posted rows today -- 192 of them -- so the hazard now has
# something behind it. basketball_nba's full listing (418 markets, pulled
# directly rather than from the packet) reaches exactly three canonical keys
# on a consensus book, and ALL THREE are traps today:
#     player_points    13,644 snaps  bovada, fanduel   label "Total Points"
#     player_rebounds   1,344 snaps  fanduel   "To Record 6+ Rebounds"
#     player_assists      987 snaps  fanduel   "To Record 6+ Assists"
# The rebounds and assists labels are the 2026-09-19 milestones, unchanged and
# one-sided. The points label is the third thing: basketball_nba also lists a
# separate `player_total_points` ("Total Points", bovada) and a
# `player_spread`, `player_moneyline` and `player_total` besides, so the
# player_ prefix is plainly not a promise about the event in this sport key,
# and 13,644 snapshots is a great deal of volume for a league whose season has
# not started.
#
# STILL NOT ACTED ON, and the 2026-09-19 note is exactly why: the last time
# this map was read off a sampled label, the hypothesis was that the sample
# had landed on a parlay, and the per-row check on 2026-09-19 proved that
# right -- basketball_wnba's player_points held ordinary two-sided player
# lines and NO SPLIT WAS NEEDED. One label per key is not a per-row audit.
#
# What is new and makes this safe to leave for now: every one of the NBA's 192
# board rows is dated 2026-10-20, opening night, a month out. Nothing prices
# off these keys today whatever they hold, so there is no live mispricing to
# stop -- there is a check that must happen before 2026-10-20. FLAGGED FOR THE
# OPERATOR: run props_multi per-row against live basketball_nba once the NBA
# posts a same-day slate, exactly as was done for basketball_wnba, and if the
# milestone rows really are what player_rebounds and player_assists hold, the
# fix is a split in parlayapi.py rather than anything writable here.
#
# WNBA is unaffected and was re-checked today: basketball_wnba's 100-market
# listing still has player_points "Points", player_rebounds "Rebounds" and
# player_assists "Assists" on 7 consensus books each, ordinary player lines.
# The two sports share this dict and do not share this problem.

# Soccer (World Cup / any soccer league The Odds API covers).
#
# "Goals" is deliberately unmapped, and the REASON WAS REWRITTEN 2026-09-06
# because the old one had gone stale in a way worth flagging. It said books
# quote anytime-scorer only, which cannot be devigged as a pair. That is no
# longer true of the soccer keys in the packet: soccer_other carries a genuine
# two-sided `player_goals` at 11,309 snapshots and soccer_epl another 123, and
# both normalise. What kills it now is the book list, not the market shape --
# novig (exchange), prizepicks and underdog (both pick'em, both circular), so
# 0 of the 11 CONSENSUS_BOOKS. Same class of error as the CS2 "does not
# normalise" clause corrected on 2026-09-04: a reason that has stopped being
# true still reads as checked.
#
# Scope note, so nobody over-reads the evidence behind this map. SOCCER_MAP
# serves the WORLD CUP league, and soccer_fifa_world_cup was NOT in the
# 2026-09-06 packet -- no fixtures, so it contributed no markets to probe.
# Everything below is derived from soccer_other / soccer_epl, the two soccer
# keys that DID return player markets, on the assumption that the board spells
# a soccer stat the same way whichever competition it came from. The three
# mapped keys at the top are untouched for that same reason: no World Cup
# evidence today is no basis for unmapping a market that has priced before.
#
# ADDED 2026-09-06: seven stats the soccer boards post that this map had no key
# for at all. `.get()` already returned None for each, so this changes no
# behaviour -- it changes the record, which is the point of writing a rejection
# down. Grouped by why, all figures from the 2026-09-06 packet:
#   * goal + assist (2,267 SOCCER rows + 409 EPL) -- soccer_other quotes
#     player_goal_+_assist (493 snapshots) and player_goals_assists (431), and
#     neither normalises. Summing a separate goals line and a separate assists
#     line is NOT the same event: it prices P(goal) + P(assist) as though the
#     two were independent, when the player likeliest to be involved twice is
#     the one who scored. A composite needs its own market.
#   * goalie saves (524 + 111) -- soccer_other's player_goalie_saves (129
#     snapshots, prizepicks) and player_saves (41, underdog), plus soccer_epl's
#     player_saves (60, novig and sleeper). None of the three normalises and
#     none is on a consensus book. The canonical save key player_total_saves
#     does exist, but no soccer sport key emits it; it reaches the index for
#     hockey only, and rule 4 forbids carrying a key across sport keys.
#   * goalie fantasy score (62) -- a DFS composite, rejected on the same two
#     grounds as every other fantasy stat in this file: scoring differs per
#     operator, so one site's points are not PrizePicks' points, and the only
#     quotes are player_goalie_fantasy_score (26 snapshots, prizepicks itself,
#     the purest circularity available) and soccer_epl's
#     player_goalie_fantasy_points (203, sleeper).
#   * shots assisted (48), attempted dribbles (47), clearances (39),
#     crosses (27) -- each has a same-named soccer_other market, at 19, 23, 17
#     and 5 snapshots respectively, and every one of the four is quoted by
#     PRIZEPICKS ALONE. None normalises, so index_props would drop them even if
#     the circularity were somehow acceptable. Nothing to reach, and nothing to
#     devig if it were reachable.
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
    # --- added 2026-09-06, reasons in the block above ---
    "goal + assist": None,
    "goalie saves": None,
    "goalie fantasy score": None,
    "shots assisted": None,
    "attempted dribbles": None,
    "clearances": None,
    "crosses": None,
}

# THREE MAPPINGS IN HERE ARE CONFIGURED AND PRICE NOTHING. Found 2026-09-08 by
# crossing this map against the packet in the direction nobody had run yet --
# not "which stat has no market", but "which mapped key does the feed never
# produce". Three of the eleven NFL keys are absent from every market in
# americanfootball_nfl today, and in each case the feed carries the market under
# a LONGER SPELLING that normalize_market does not know:
#
#   mapped key                 feed sends instead        consensus books  snaps
#   player_rush_attempts       player_rushing_attempts        8           7,470
#   player_pass_attempts       player_passing_attempts        7           3,761
#   player_pass_interceptions  player_interceptions           8           3,898
#
# This is the docstring's second failure mode wearing the first one's clothes.
# The keys here are canonical, so the namespace test passes them and the map
# reads as correct; what is missing is the alias on the other side. The feed has
# both spellings for yards (player_rush_yds AND player_rushing_yards both map),
# and PARLAY_TO_ODDS_MARKET simply never grew the -ing- forms for attempts and
# interceptions.
#
# The cost is worse than zero coverage, because it is INVISIBLE coverage:
# board_gaps() counts a row as mapped whenever map_stat_for returns a key, so
# the NFL board's 255 Rush Attempts, 132 Pass Attempts and 12 INT rows -- 399
# rows, 8% of the NFL board -- are counted in today's 61.1% while matching
# nothing at all. Every other gap in this file is honest about being a gap.
#
# LEFT MAPPED ON PURPOSE. These are the correct canonical keys for the stats;
# unmapping them would trade a silent zero for a loud one and lose the coverage
# the moment the alias lands. Three one-line additions to PARLAY_TO_ODDS_MARKET
# in shared/feeds/parlayapi.py turn on ~15,000 snapshots of two-sided
# consensus-book data, which is more than any mapping written here has ever been
# worth. TOP OF THE OPERATOR LIST, ahead of the pass-TD split below.
#
# PARTLY OVERTAKEN 2026-09-18, and the correction lands on the first row of
# that table rather than on the finding. The NFL feed now ALSO sends the
# canonical `player_rush_attempts` itself ("Rush Attempts", 2,040 snapshots),
# so that mapping is no longer invisible: it reaches bovada -- 1 of 11
# CONSENSUS_BOOKS -- with pinnacle, prizepicks and underdog alongside it and
# unusable. Two of three, not three of three. The other two rows are unchanged
# and still reach nothing at all: player_passing_attempts (8 consensus books,
# 2,967 snapshots) and player_interceptions (9 books, 2,806), neither
# normalising and neither with a canonical twin anywhere in today's listing.
#
# The alias is worth exactly what it was, and for rush attempts it is now worth
# something more specific: player_rushing_attempts is still there at 4,859
# snapshots on NINE consensus books, so the alias is the difference between one
# book and ten on a stat that is already mapped and already counted. The
# 2026-09-08 figures in the table above are left as they were -- they are that
# day's evidence, and restating them with today's would erase the comparison
# this paragraph exists to make.
NFL_MAP: dict[str, str | None] = {
    "pass yards": "player_pass_yds",
    "rush yards": "player_rush_yds",
    "receiving yards": "player_reception_yds",
    "receptions": "player_receptions",
    "pass tds": "player_pass_tds",
    "pass attempts": "player_pass_attempts",
    "pass completions": "player_pass_completions",
    "int": "player_pass_interceptions",
    # "rush+rec yards" WAS mapped to player_rush_reception_yds on this line and
    # set to None again 25 lines below, in the same dict literal. Python keeps
    # the last value and says nothing, so the mapping here was already dead:
    # map_stat_for returned None and markets_for("NFL") never contained the key.
    # The map read as though the stat priced while the None did the deciding.
    # Removed 2026-09-08, when the entry below was the real one and its reason
    # was the true one: player_rush_reception_yds was not emitted for the NFL
    # at all, absent from every americanfootball_nfl market in that packet.
    #
    # SUPERSEDED 2026-09-17: the feed now does emit it, so the entry below is a
    # live mapping rather than a rejection -- see its own block for the
    # evidence. What this note still records is the BUG, which is unchanged and
    # is why the general duplicate-key guard in the tests exists: the same stat
    # appeared twice in one dict literal, Python kept the last value silently,
    # and the visible mapping decided nothing. The stat is mapped again today
    # from ONE place, not two.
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
    #
    # RE-CHECKED 2026-09-22 and the verdict holds, but the figures are worth
    # refreshing because these three are the LARGEST PRICEABLE-IN-PRINCIPLE
    # BLOCK ON THE WHOLE BOARD and the reason has never been about books:
    #     player_longest_reception  1,292 snaps  4 consensus  bet365,
    #                               draftkings, fanduel, fliff   (1,122 rows)
    #     player_longest_rush         935 snaps  3 consensus  bet365,
    #                               draftkings, fliff              (373 rows)
    #     player_longest_completion   204 snaps  3 consensus  bet365,
    #                               betmgm, draftkings             (243 rows)
    # That is 1,738 NFL board rows, two-sided, on real books, blocked by three
    # missing aliases in shared/feeds/parlayapi.py and nothing else. Writing
    # any of them here would be the silent zero the module docstring describes:
    # normalize_market returns None for all three, so index_props never holds a
    # row for a key written here to name. FLAGGED FOR THE OPERATOR, unchanged
    # in substance since 2026-09-02 and now with four consensus books behind
    # the biggest one rather than two.
    #
    # REFRESHED 2026-09-23 from the FULL 664-market listing rather than the
    # packet's top-80 cut, and all three have grown a book again:
    #     player_longest_reception  4,114 snaps  5 consensus  bet365, caesars,
    #                               draftkings, fanduel, fliff     (632 rows)
    #     player_longest_rush       2,868 snaps  5 consensus  bet365, caesars,
    #                               draftkings, fanduel, fliff     (117 rows)
    #     player_longest_completion   608 snaps  4 consensus  bet365, betmgm,
    #                               draftkings, fanduel            (162 rows)
    # 911 NFL board rows today against 1,738 on 2026-09-22 -- the ROW count
    # fell with the slate, the BOOK count rose on all three. That is the pair
    # of numbers that matters for an alias: rows are a slate and will come
    # back, books are the market's shape and have gone 2 -> 4 -> 5 on the
    # biggest of the three since 2026-09-02. Three one-line additions to
    # PARLAY_TO_ODDS_MARKET, unchanged as the ask and now the cheapest real
    # coverage on the board. STILL TOP OF THE OPERATOR LIST.
    #
    # REFRESHED 2026-09-30 from the full 647-market listing, and every one of
    # the three is now on EIGHT consensus books -- the strongest this block
    # has ever been, and the eighth straight packet it has been top of the
    # operator list:
    #     player_longest_reception  7,213 snaps  8 consensus  bet365,
    #                               betrivers, caesars, draftkings, fanduel,
    #                               fliff, hardrock, parx          (530 rows)
    #     player_longest_rush       3,452 snaps  8 consensus  same eight
    #                                                               (98 rows)
    #     player_longest_completion   691 snaps  8 consensus  bet365, betmgm,
    #                               betrivers, caesars, draftkings, fanduel,
    #                               hardrock, parx                 (154 rows)
    # ONE NAMING POINT THAT MATTERS FOR WRITING THE ALIAS, because the audit
    # has recorded two different keys for one stat on different mornings and
    # a reader picking the wrong one gets a third of the volume. Longest
    # completion is quoted under TWO feed keys today:
    # `player_longest_completion` (the eight books above) AND
    # `player_longest_passing_completion` (1,558 snapshots, draftkings and
    # fliff -- the spelling the packet's 80-market cut happens to surface,
    # because it has more snapshots). Both mean the same event and BOTH need
    # an alias; aliasing only the one the packet shows would leave six
    # consensus books unreachable. The same is true one rung down for
    # longest reception: `player_longest_rec` (bovada and underdog, 2,047)
    # is a third spelling of the same market. 782 NFL board rows behind
    # three-to-five one-line additions to PARLAY_TO_ODDS_MARKET, and the book
    # count on the biggest has gone 2 -> 4 -> 5 -> 8 since 2026-09-02.
    "longest reception": None,
    "longest rush": None,
    # REASON REWRITTEN 2026-09-22 -- the old one ("Sleeper is the only book
    # quoting these ... zero usable rows behind all three") had stopped being
    # true for two of the three, in the direction that matters. It is kept as
    # a correction rather than an append because a stale reason still reads as
    # a checked one, which is the SOCCER_MAP "goals" lesson of 2026-09-06.
    #   * longest completion -- NOT sleeper-only: `player_longest_completion`
    #     is bet365, betmgm and draftkings, 3 consensus books, 204 snapshots.
    #     It is a genuine two-sided line on the board's own stat, and it is
    #     blocked for the same reachability reason as its two neighbours
    #     above, not for want of a book. Counted in the 1,738 rows there.
    #   * pass+rush yds -- also not sleeper-only, and the most broadly quoted
    #     blocked market in the league: `player_passing_rushing_yards` sits on
    #     SEVEN consensus books (bet365, betmgm, betrivers, draftkings,
    #     fanduel, fliff, parx) at 48 snapshots. Non-normalising, so out of
    #     reach. Note it is NOT `player_rushing_receiving_yards` (9 consensus
    #     books), which is rush+rec and already has its own mapped stat -- the
    #     two differ by one word and by which player they describe.
    #   * fg made -- the verdict is unchanged and the book list still fails.
    #     `player_field_goal_made` is sleeper alone (100 snapshots),
    #     `player_fg_made` is prizepicks and underdog (57), and the one
    #     consensus quote, draftkings' `player_field_goals_made`, is 11
    #     snapshots against a 124-row stat. None of the three normalises, and
    #     `player_field_goals_made_milestones` beside them is one-sided.
    #
    # "FG MADE" CORRECTED AGAIN 2026-09-23, one day after the correction
    # above, and this time the ground moves out from under it completely. The
    # paragraph immediately above rejects the stat ON THE BOOKS -- "the book
    # list still fails", draftkings alone at 11 snapshots. That is no longer
    # true and it is the kind of false reason that sends a reader looking for a
    # market, finding a good one, and concluding the verdict is wrong too:
    #     player_field_goals_made   275 snaps   4 consensus books
    #                               betmgm, draftkings, fanatics, fliff
    #                               label "Field Goals Made"
    # A straight count of made field goals on four real books, named exactly
    # after the board's stat. On the books alone it would now clear rule 5
    # comfortably. Its two prizepicks/sleeper neighbours are unchanged
    # (player_field_goal_made 676 snapshots, player_fg_made 520, both 0 of 11).
    #
    # THE REJECTION HOLDS ON A DEEPER BLOCKER THAN THE ALIAS BACKLOG, and this
    # is the part worth the operator's attention. The three "longest" markets
    # above need ONE LINE each in PARLAY_TO_ODDS_MARKET, because their targets
    # (player_longest_reception and friends) would be canonical the moment an
    # alias pointed at them. Field goals have NO TARGET TO POINT AT: there is
    # no field-goal key anywhere in _CANONICAL_MARKETS, which holds 47 keys
    # covering baseball, basketball, football, hockey and soccer and not one
    # about field goals. So this needs a NEW CANONICAL KEY as well as an
    # alias -- two changes in parlayapi.py, not one -- and until both land,
    # any key written here names something index_props can never hold.
    # 101 NFL rows plus 21 CFB rows sit behind it; CFB's own listing carries
    # only the prizepicks/underdog `player_fg_made` (363 snapshots, 0 of 11),
    # so the four-book quote is an NFL fact and must not be carried across to
    # CFB_MAP -- rule 4, the same way NCAAF spells receiving yards differently.
    #
    # BOTH FIGURES REFRESHED 2026-09-30 from the full 647-market listing, and
    # they moved in OPPOSITE directions, which is the reason to refresh them
    # together rather than let either stand:
    #   * pass+rush yds -- `player_passing_rushing_yards` is up to EIGHT
    #     consensus books (bet365, betmgm, betrivers, draftkings, fanduel,
    #     fliff, hardrock, parx) at 166 snapshots, from seven on 2026-09-22.
    #     Still non-normalising, so still out of reach, and still NOT to be
    #     confused with `player_rushing_receiving_yards` (rush+rec, TEN
    #     consensus books at 348 snapshots today, up from nine) which belongs
    #     to the mapped "rush+rec yds" stat below. Two keys, one word apart,
    #     different players, and both would need their own alias.
    #   * fg made -- `player_field_goals_made` has LOST HALF ITS BOOKS: two
    #     consensus today (draftkings, fliff, plus pick6) at 269 snapshots,
    #     against the four (betmgm, draftkings, fanatics, fliff) the
    #     2026-09-23 paragraph records at 275. Volume held and the book count
    #     halved, so the rule 5 objection the 2026-09-22 text made and the
    #     2026-09-23 text withdrew is now half-true again. It changes
    #     nothing: the rejection rests on the missing canonical key, which is
    #     the deeper blocker and is unaffected by any book coming or going.
    #     Its two circular neighbours are unchanged in shape and smaller
    #     (player_field_goal_made sleeper alone at 930, player_fg_made
    #     prizepicks and underdog at 321).
    #
    # "FG MADE" BOOKS BACK TO FOUR 2026-10-01, which REVERSES the figure in
    # the paragraph directly above after one day. From the full 895-market
    # listing, `player_field_goals_made` is draftkings, fanatics, fliff AND
    # hardrock (plus pick6) at 748 snapshots, against the two the 2026-09-30
    # text records. So the count has now gone 1 -> 4 -> 2 -> 4 across four
    # packets while the verdict has not moved once, and that is the point
    # worth keeping rather than the number: this rejection rests on the
    # MISSING CANONICAL KEY, there is still no field-goal key among the 47 in
    # _CANONICAL_MARKETS, and a book count that swings by half in a day
    # cannot touch a blocker that lives in the namespace. Recorded only so
    # the next reader does not find four books, read "down to two", and
    # conclude the verdict is as stale as the figure. Its two circular
    # neighbours are unchanged in shape (player_field_goal_made sleeper alone
    # at 1,339, player_fg_made prizepicks and underdog at 511), and
    # `player_field_goals_made_milestones` beside them is still one-sided.
    # 93 NFL board rows today.
    "longest completion": None,
    "pass+rush yds": None,
    "fg made": None,
    # MAPPED 2026-09-17, the first NFL stat to leave this rejected block, and
    # the only new mapping the 2026-09-17 packet supports in any league.
    #
    # The reason it was None -- "the canonical player_rush_reception_yds is
    # never emitted for the NFL" -- stopped being true today. Today's
    # americanfootball_nfl listing carries the feed key
    # `player_rush_reception_yds` itself, and normalize_market leaves it
    # unchanged (it is already its own canonical name), so index_props holds
    # those rows under exactly the key written here. Label
    # "Jeremiyah Love - Rushing + Receiving Yds", 424 snapshots: a straight
    # full-game player over/under on rushing plus receiving yards, which is the
    # same event as the board's "Rush+Rec Yds" -- not an alternate line, not a
    # milestone ladder, not a rush+rec TD market.
    #
    # THIN, AND SAID PLAINLY BECAUSE IT IS THE WEAK PART OF THIS ENTRY. The
    # sole quoting book is fanduel: 1 of 11 CONSENSUS_BOOKS, against the 9-10
    # behind receptions and the yardage keys. fanduel is real (rule 5's
    # objection is to a market nobody but a sharp-only book quotes, and this is
    # not that), but it is one book, so dispersion will be None rather than
    # small -- unmeasurable disagreement, which match.py already refuses to
    # read as agreement -- and fanduel two-sides only ~2% of prop rows, so most
    # matched rows land on the ONE_SIDED_VIG_HAIRCUT estimate and carry
    # one_sided=True for downstream weighting. A weak reference that is
    # flagged weak beats 112 board rows priced against nothing; it does not
    # beat a two-sided consensus, and this is not claimed to be one.
    # fanduel is also not in DAILY_BOOKS, so this key earns its rows on the
    # full run and not on the cheap daily one -- it is deliberately NOT added
    # to CHEAP_MARKETS["NFL"], which stays the four high-coverage keys.
    #
    # One doubt, recorded rather than smoothed over: the sample label names a
    # college back, and prophetx's americanfootball_nfl rows in the same packet
    # name college players too ("Carnell Tate Total Receptions"), so some
    # college rows are evidently bucketed under the NFL sport key by some
    # books. That is a feed-side join question -- a row whose player is not on
    # an NFL board slate simply never matches -- and not a rule 1 question: the
    # market means rushing plus receiving yards either way.
    #
    # Still blocked and still worth the operator's alias: the BULK of this
    # market is `player_rushing_receiving_yards` (nine consensus books on
    # 2026-09-16), which does not normalise and so cannot be named here at all.
    # It is absent from today's top listing; the mapping below reaches fanduel's
    # rows only. One alias in shared/feeds/parlayapi.py turns the other nine on.
    #
    # "rush+rec yards" is the older board spelling and "Rush+Rec Yds" is the
    # one the board posts today; both mean the same stat, so both map, and
    # leaving one behind would just be the split-brain this dict already had
    # once.
    "rush+rec yards": "player_rush_reception_yds",
    "rush+rec yds": "player_rush_reception_yds",
    # REASON CORRECTED 2026-09-22. The old text -- "No targets market at any
    # book in the packet" -- is no longer true and would have sent the next
    # reader looking for something they would then find. There ARE two:
    # `player_targets` (underdog, 112 snapshots) and `player_rec_targets`
    # (prizepicks, 7). The verdict is unchanged and now rests on rule 5 and
    # rule 3 rather than on absence: underdog and prizepicks are both pick'em
    # products, so 0 of 11 consensus books, and neither key normalises, so
    # index_props drops their rows regardless. 157 board rows behind it.
    #
    # FIGURES REFRESHED 2026-09-26 from the full listing, verdict and both
    # objections unchanged: `player_targets` is underdog alone at 2,205
    # snapshots (up from 112) and `player_rec_targets` is prizepicks alone at
    # 135 (up from 7). Twentyfold and nineteenfold growth on two pick'em
    # products is still 0 of 11 consensus books, and neither key normalises.
    # 146 board rows. Volume is not the test and never has been here.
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
    # THE LABEL MOVED 2026-09-18 and the rejection survives it, which is worth
    # the ink because the reason underneath it is now a different reason -- the
    # exact failure mode this file keeps catching, where a rejection stays
    # correct while the sentence explaining it quietly stops being true.
    # americanfootball_nfl's player_points is bovada's "Fantasy Points" today
    # (2,604 snapshots, bovada and underdog). "Total Points Range" has moved to
    # pinnacle's `player_game_props` (2,231 snapshots), which does not normalise
    # and therefore cannot be named from this file at all. So the NFL trap has
    # turned into the MLB and CFB one: a genuine player fantasy-points market
    # rather than a game total wearing a player_ prefix.
    #
    # It stays unmapped on the grounds this file applies to fantasy everywhere.
    # Rule 1: fantasy score is a scoring formula, not an event -- bovada's
    # weights are not PrizePicks' weights, so the same afternoon settles
    # differently on each and a name match says nothing about whether the two
    # resolve together. Rule 5: one consensus book at 2,604 snapshots is thin.
    # "Fantasy Score" (273 rows) stays None, nothing in NFL_MAP may point at
    # player_points, and the tests still pin both.
    #
    # THE LABEL MOVED BACK 2026-09-21, and the paragraph above would now be
    # wrong if read on its own, so it is corrected here rather than left to
    # age: americanfootball_nfl's player_points is labelled "Total Points
    # Range" again today (583 snapshots, bovada and underdog), which is the
    # 2026-09-03 banded game total, not the fantasy market it wore on
    # 2026-09-18. The bovada key `player_total_points` sits beside it at 1,080
    # snapshots with the same "Total Points" label and does not normalise;
    # pinnacle's player_game_props has dropped out of the listing (today's cut
    # is 532 snapshots, so it is below that rather than gone).
    #
    # NOTHING CHANGES, and the flip is the point worth recording. This key has
    # now been a game total, then a fantasy market, then a game total again
    # inside nineteen days, on one consensus book throughout. Whichever label
    # it is wearing on the morning an audit reads it, the rejection has held
    # for a different reason each time -- which is the argument for rejecting
    # it on the key rather than on the label, as the tests do: no football
    # stat may point at player_points, however it is labelled today.
    #
    # A FOURTH LABEL 2026-09-23, and this one is different in kind from the
    # three above, so it gets its own paragraph rather than another tally
    # mark. americanfootball_nfl's player_points is bovada's "KICKING POINTS"
    # today, 1,303 snapshots, still one consensus book. Every previous
    # disguise was a WRONG-EVENT trap -- a banded game total, or a fantasy
    # formula -- and was rejected under rule 1 on what the market means. This
    # one is not wrong about the event at all: kicking points are a real,
    # countable, two-sided player total, and the board posts exactly that stat.
    #
    # It stays unmapped for a reason this key has never had before. "kicking
    # points" IS ALREADY MAPPED, to `player_kicking_points`, which is carried
    # by SEVEN consensus books (bet365, betmgm, caesars, draftkings, fanatics,
    # fliff, parx) at 946 snapshots against bovada's one. The two keys name the
    # same event; the feed simply splits it, and this map already points the
    # stat at the better half. A board stat can name only one market, so there
    # is no second stat to give player_points and no gain in taking it from
    # player_kicking_points -- that trade would swap seven consensus books for
    # one. The WNBA_MAP test that forbids two basketball stats sharing a market
    # is the same objection from the other side.
    #
    # So the standing summary in the audit blocks below -- "player_points is
    # the only reachable consensus-quoted key in a configured league that no
    # stat points at" -- is still literally true today and now means something
    # softer than it has on any previous morning: not an unpriced event, but a
    # duplicate of one already priced better. The tests still pin that no
    # football stat may point at player_points, and that pin is doing more work
    # than usual today, because this is the first label under which a careless
    # reader could map it and be right about the event while losing six books.
    #
    # Everything else on the NFL board was re-checked and the reasons above
    # still hold: interceptions (5 books) and rushing/passing attempts (5-6
    # books) are genuine two-sided markets that normalise to nothing, and
    # extra_point_made / field_goal_made are sleeper-only.
    #
    # A FIFTH LABEL 2026-09-29, and it is the third flip back: bovada's
    # "Total Points Range" again, 1,212 snapshots, bovada plus underdog, so
    # ONE consensus book as it has been on every one of the five mornings.
    # The banded game total of 2026-09-03 and 2026-09-21, not the fantasy
    # market of 2026-09-18 or the kicking points of 2026-09-23. Tallied and
    # not re-argued: the key has now worn a game total three times and a
    # player total twice inside twenty-six days, and the tests reject it on
    # the KEY rather than the label for exactly this reason. No football stat
    # may point at player_points, whatever it is called this morning.
    #
    # --- 2026-09-06 re-probe: no new mappings, one HAZARD ON AN EXISTING ONE ---
    # Recorded rather than acted on, because acting on it from this file would
    # cost more coverage than it saves. "pass tds" above maps to the canonical
    # player_pass_tds, and TWO feed keys normalise into that one canonical name
    # for americanfootball_nfl:
    #   player_pass_tds            label "1Q Pass TDs"      10,256 snapshots
    #                              bovada, prizepicks, underdog
    #   player_passing_touchdowns  label "passing_touchdowns" 3,229 snapshots
    #                              fliff, sleeper
    # bovada and fliff are both CONSENSUS_BOOKS, so the consensus behind NFL
    # pass TDs is currently a blend of a FIRST-QUARTER line and a full-game one.
    # That is rule 7's period-prop guard reaching an active mapping from the
    # feed side, where no key written here can see it: index_props keys on
    # normalize_market(feed_key) and the label never reaches it.
    #
    # It stays mapped, deliberately. Setting "pass tds" to None would discard
    # fliff's genuine full-game rows along with bovada's 1Q ones and grow the
    # unpriceable pile on evidence that is a sample label per key, not a
    # per-row audit -- bovada may well emit full-game rows under the same key.
    # The honest fix is a split in shared/feeds/parlayapi.py (route the 1Q rows
    # away from player_pass_tds, as player_strikeouts is already split by line),
    # and it is out of scope here. FLAGGED FOR THE OPERATOR.
    #
    # WIDENED 2026-09-16: the "1Q Pass TDs" feed key is now quoted by bovada
    # AND fanduel (5,063 snapshots), against the full-game
    # player_passing_touchdowns on draftkings and fliff (2,930). Two of the
    # four consensus books behind NFL pass TDs are now pricing a first
    # quarter. Still a parlayapi.py split, still not writable here.
    #
    # The same re-probe confirms the two biggest blocked NFL markets have GROWN
    # their book counts and are still unreachable, both needing one alias each:
    #   player_passing_tds ("11 Passing Tds", 505 snapshots) -- now EIGHT
    #     consensus books: bet365, betrivers, caesars, draftkings, fanatics,
    #     fanduel, hardrock, parx. This is the straight full-game passing-TD
    #     line the mapping above should be pricing against.
    #   player_rushing_receiving_yards ("66 Rushing Receiving Yards", 524) --
    #     now NINE consensus books, against 109 "Rush+Rec Yds" board rows.
    # Neither may be written here: they are feed keys, so naming them would be
    # rule 3's silent-zero bug.
    #
    # --- 2026-09-10: five stats new to the NFL board since 2026-09-08 ---
    # Tackles+Ast has a real near miss: `player_tackles_and_assists` (1,357
    # snapshots, label "tackles_and_assists"), but it does not normalise --
    # index_props drops it before any map is read -- and the sole book is
    # sleeper, a DFS flat-payout app _usable() excludes as circular. Same shape
    # as the longest-completion / pass+rush-yds rejections above: even if it
    # normalised, one non-consensus book is nothing to devig.
    #
    # 2026-09-19 GIVES THIS STAT A BETTER TEMPTATION AND THE SAME ANSWER, and
    # it is worth the ink because `player_assists` is the ONLY market in the
    # whole of today's packet that normalises, sits on a consensus book, and
    # is mapped by nothing. americanfootball_nfl now lists it at 5,690
    # snapshots (draftkings, plus sleeper and underdog), canonical because
    # player_assists is basketball's and hockey's key, so it would clear the
    # namespace test and clear rule 5's floor on the book.
    #
    # It is still not this stat. Tackles+Ast is tackles PLUS assists, one
    # number; draftkings' Assists is the assist half on its own. Mapping the
    # composite to the component would price a board line that includes solo
    # tackles against a market that excludes them -- the two do not settle
    # together on any afternoon, which is rule 1 exactly. The component half
    # has no board stat of its own either (the NFL board posts no plain
    # "Assists" line), so there is nothing else here for the market to be
    # honestly mapped to. `player_solo_tackles`, the other half, is fliff and
    # underdog at 2,698 snapshots and does not normalise. The composite's own
    # key remains sleeper-only and non-normalising, as above.
    #
    # 2026-09-22: the temptation described above has WEAKENED, which is worth
    # a line because the paragraph would otherwise overstate what is on offer.
    # `player_assists` is down to underdog alone (128 snapshots) -- draftkings
    # has stopped quoting it, so it is now 0 of 11 consensus books and fails
    # rule 5 as well as rule 1. `player_solo_tackles` is likewise underdog
    # alone at 64 snapshots, not the fliff-and-underdog 2,698 above. The
    # composite's own key, `player_tackles_plus_ast`, is prizepicks at 3
    # snapshots: the board quoted back at the board. 830 board rows, and
    # nothing here has moved toward priceable.
    #
    # 2026-09-26 PRODUCES THE FIRST MARKET THAT MEANS THE RIGHT EVENT, and it
    # is worth its own paragraph because every rejection above was rule 1 --
    # the composite priced against one of its halves. From the FULL 921-market
    # listing, `prophetx_player_total_tackles_assists`, labelled "Cody Barton
    # Total Tackles & Assists", is a straight two-sided over/under on tackles
    # PLUS assists: the board's stat exactly, no half missing, no milestone
    # ladder, no yes/no. Rule 1 finally has nothing to say.
    #
    # It fails rule 5 about as hard as rule 5 can be failed. ONE SNAPSHOT, on
    # prophetx, which is not in CONSENSUS_BOOKS -- so 0 of 11, one price, and
    # nothing to measure dispersion against even if it were usable. The key
    # does not normalise either, and it is per-player-named ("cody_barton" is
    # IN the key), so it is not one market key at all but one per defender,
    # which no single entry here could ever name. The three other candidates
    # are unchanged in shape and refreshed in size: `player_assists` is
    # underdog alone at 3,960 snapshots (not the 128 of 2026-09-22, and still
    # the assist half only), `player_solo_tackles` underdog alone at 1,965
    # (the tackle half only), and the composite's own `player_tackles_plus_ast`
    # is prizepicks at 168 snapshots, up from 3 and still the board quoted back
    # at the board. fanatics' player_tackles_milestones_2/3/4/5/6/7_or_more
    # ladder (10-121 snapshots) is one-sided under rule 2.
    # 138 board rows. The market to watch is now prophetx's, and what it needs
    # is a consensus book carrying it under a stable key -- not an alias.
    #
    # 2026-09-29: ALL FOUR CANDIDATES ARE GONE. Read from the full
    # 548-market americanfootball_nfl listing, not the packet's 80-market cut:
    # there is no tackles market of any spelling today. `player_assists`, the
    # assist half, is absent -- the NFL sport key lists no player_assists
    # entry at all. `player_solo_tackles` is absent. `player_tackles_plus_ast`
    # is absent. prophetx's per-defender
    # `prophetx_player_total_tackles_assists`, the one market that ever meant
    # the right event, is absent. fanatics' one-sided
    # player_tackles_milestones ladder is absent. 669 board rows, the third
    # largest NFL gap, and the market side of it is now empty rather than
    # thin. Recorded because the paragraphs above read as a list of near
    # misses to go back and check, and there is nothing left there to check.
    #
    # 2026-09-30: TWO OF THE FOUR CAME BACK IN ONE DAY, so the paragraph
    # directly above is already false and is corrected here rather than left
    # to age. It is the strongest argument in this file for dating an absence
    # claim and never asserting one timelessly -- "the market side is now
    # empty rather than thin" survived exactly twentyfour hours. From the
    # full 647-market americanfootball_nfl listing today:
    #     player_solo_tackles        underdog alone      145 snapshots
    #     player_tackles_plus_ast    prizepicks alone     13 snapshots
    #     player_assists             underdog alone      296 snapshots
    # prophetx's per-defender composite is still absent, and so is fanatics'
    # milestone ladder. THE VERDICT IS UNCHANGED and now rests where it rested
    # on 2026-09-22 rather than on absence: 0 of 11 consensus books on all
    # three, every quoting book a pick'em product _usable() drops as
    # circular, and not one of the three normalises. Rule 1 still sits
    # underneath for two of them -- player_assists is the assist half and
    # player_solo_tackles the tackle half of a composite the board posts as
    # one number -- and player_tackles_plus_ast, the only one that means the
    # right event, is prizepicks: the board quoted back at the board. 44
    # board rows today against 669 yesterday; the slate shrank, the market
    # side did not stay empty.
    #
    # 2026-10-01 PRODUCES THE COMPOSITE ON THREE CONSENSUS BOOKS, which is a
    # first for this stat and the one line here worth the operator's eye.
    # Every rejection above fell to rule 1 (the composite priced against one
    # of its halves) or rule 5 (the right event on prophetx alone). From the
    # full 895-market listing today, `player_tackles_assists` is DRAFTKINGS,
    # FLIFF AND HARDROCK -- three consensus books -- and it is the whole
    # stat, tackles plus assists, not a half and not a ladder. Rule 1 has
    # nothing to say and rule 5's book test is passed.
    #
    # It fails on VOLUME and on the namespace, and the volume is why this is
    # a watch and not a mapping: 29 SNAPSHOTS across the three books. That is
    # not a line anyone is maintaining, it is a market that opened; three
    # books at 29 snapshots is thinner than one book at 1,000, because a
    # devig needs both sides quoted at the same moment and 29 observations
    # cannot show that they were. The key does not normalise either, and
    # unlike the "longest" family it has no canonical target to be aliased
    # TO -- there is no tackles key among the 47 in _CANONICAL_MARKETS -- so
    # this is the two-change shape, new canonical key AND alias, exactly like
    # NFL "fg made" and NHL "power play points". WATCHED, NOT MAPPED: the
    # empty-slate rule of 2026-09-23 run forwards instead of backwards, and
    # the thing to check is whether the 29 becomes a few hundred, not
    # whether a fourth book arrives.
    #
    # The other three candidates, refreshed from the same listing, all moved
    # and none changed shape:
    #     player_assists            draftkings, sleeper, underdog   1,013
    #     player_tackles            draftkings, sleeper               724
    #     player_solo_tackles       fliff, underdog                   148
    #     player_tackles_plus_ast   prizepicks alone                   47
    # DRAFTKINGS IS BACK ON `player_assists`, so the "underdog alone at 296"
    # of 2026-09-30 is false and the key is 1 of 11 consensus rather than 0.
    # This is the fourth time that market has changed hands in twelve days
    # (draftkings 09-19, underdog alone 09-22, absent 09-29, back today), and
    # it changes nothing, because the objection to it was never the book:
    # player_assists is the ASSIST HALF of a composite the board posts as one
    # number, which is rule 1, and the NFL board still posts no plain
    # "Assists" line for the half to be mapped to on its own. It remains the
    # only canonical key in the league quoted by a consensus book and mapped
    # by nothing, and it stays that way deliberately.
    "tackles+ast": None,
    # The other four have no candidate market of any shape in today's packet --
    # not thin, not one-sided, absent. americanfootball_nfl's 793 markets
    # include nothing on completion rate, yards-per-carry, or a
    # first-N-attempts subset. The last two would also fail rule 7 even if a
    # market existed: a book quotes the full game, and "first 10 pass
    # attempts" / "first 5 rush attempts" are a slice of it, not the same event.
    #
    # "ABSENT" CORRECTED 2026-09-26 FOR FOUR STATS AT ONCE, and this is the
    # failure mode this file keeps catching: a rejection stays right while the
    # sentence explaining it quietly stops being true, and "no market exists"
    # is the most dangerous wording available because the next reader who finds
    # one concludes the verdict is wrong too. Read from the FULL 921-market
    # americanfootball_nfl listing rather than the packet's top-80 cut, all
    # four of these markets exist today and every one of them is PRIZEPICKS:
    #     player_completion_percentage   "Completion Percentage"   31 snaps
    #     player_rush_yards_per_carry    "Rush Yards Per Carry"    31 snaps
    #     player_punts                   "Punts"                   29 snaps
    #     player_sacks_taken             "Sacks Taken"             24 snaps
    # 29, 29, 31 and 26 board rows respectively, against 24-31 snapshots from
    # the product being priced. So the ground moves from ABSENCE to the board
    # quoted back at the board -- 0 of 11 consensus books, _usable() drops
    # every row as circular -- and none of the four normalises, so index_props
    # holds nothing for a key written here to name in any case. That is a
    # worse position than absence, not a better one, and it is worth writing
    # down precisely because a market appearing looks like progress.
    #
    # This paragraph corrects three older ones as well as the one directly
    # above: the 2026-09-18 "Punts ... rejected on absence ... if either exists
    # at all it sits below 720 snapshots" (it exists, at 29), and the
    # 2026-09-19 "No sacks-taken market appears in the top 80 either" (it does
    # now, below the cut). Both of those entries carry a pointer to here.
    # The SHAPE objections underneath are untouched and are what still decides
    # all four: rule 7 for the first-N-attempts pair below, and rule 1 for
    # sacks taken -- player_sacks is the DEFENDER's line and "Sacks Taken" is
    # the quarterback being sacked, which no market appearing can change.
    "completion percentage": None,
    "completions in first 10 pass attempts": None,
    "rush yards per carry": None,
    "rush yards in first 5 attempts": None,
    # --- 2026-09-18: three stats new to the NFL board, all rejected ---
    # Anytime TDs (451 rows) is the same rule 2 rejection as CFB's, recorded in
    # full in CFB_MAP and the same in every respect here: americanfootball_nfl
    # quotes player_anytime_touchdown_scorer (18,689 snapshots on SIX consensus
    # books), player_anytime_td (14,502, bovada and fanduel) and
    # player_anytime_touchdowns (12,264, fliff and sleeper). Enormous volume,
    # real books, and every one of them ONE-SIDED -- "will he score", a yes/no
    # on a single event, with nothing on the other side to devig against the
    # board's over/under count. None of the three normalises either. The
    # first-half and first-quarter variants (player_anytime_td_1st_half /
    # _1st_quarter, bovada) fail rule 7 on top of that.
    #
    # Punts (26 rows) and Yards on First Reception (83) are rejected on
    # absence, and the absence is worth stating precisely rather than as "no
    # market exists". The packet lists the top 80 markets per sport key by
    # volume, and for americanfootball_nfl that cut lands at 720 snapshots.
    # Neither a punt market nor a first-reception market appears anywhere in
    # those 80 -- not thin, not one-sided, not there -- so if either exists at
    # all it sits below 720 snapshots, thinner than every market this file has
    # already rejected as too thin to devig. Yards on First Reception would
    # also fail rule 7 if it appeared: a book quotes the full game, and the
    # yardage on one particular catch is a slice of it, the same objection as
    # Rush Yards in First 5 Attempts directly above.
    #
    # PUNTS: THE ABSENCE CLAIM ABOVE IS NO LONGER TRUE -- corrected 2026-09-26
    # in the prizepicks-only block above "completion percentage". `player_punts`
    # is in the full listing at 29 snapshots, prizepicks alone, and does not
    # normalise; draftkings' two punt markets (player_team_to_record_most_punts
    # at 73 snapshots, player_total_punts at 23) are TEAM-level with no player
    # for match_board() to join to. Read that block, not this paragraph, for
    # the live reason. Anytime TDs and Yards on First Reception are unchanged.
    "anytime tds": None,
    "punts": None,
    "yards on first reception": None,
    # --- 2026-09-19: three stats new to the NFL board, all rejected ---
    # Player Touchdowns (Combo) (97 rows) fails twice, and the first failure
    # is the one that would survive a better market. "(Combo)" is two players'
    # touchdowns added together, and match_board() joins ONE board row to ONE
    # player, so a multi-player composite has nothing to join to before the
    # market question is asked -- the same rejection as MLB's "Pitcher
    # Strikeouts (Combo)" and WNBA's "Points (Combo)". Underneath that sits
    # the ordinary NFL touchdown problem, unchanged today: every TD market in
    # the americanfootball_nfl listing is one-sided, and the volume is
    # enormous enough to be tempting -- player_anytime_touchdown_scorer at
    # 16,215 snapshots on SIX consensus books (bet365, caesars, draftkings,
    # fanatics, fanduel, hardrock), player_anytime_td at 11,722 (bovada,
    # fanduel), player_anytime_touchdowns at 10,979 (fliff, sleeper), plus
    # first/last scorer and the 2+/3+ ladders. "Will he score" is a yes/no on
    # one event with no other side to devig, and none of them normalises
    # either. Rule 2 before rule 5, as with "anytime tds" directly above.
    #
    # Yards on First Rush Attempt (36 rows) is the twin of "Yards on First
    # Reception" added yesterday, and gets the same two-part answer. On
    # absence: the packet lists the top 80 markets per sport key by volume and
    # for americanfootball_nfl that cut lands at 848 snapshots today, with no
    # first-rush market among them -- so anything that exists is thinner than
    # every market this file has already rejected as too thin. On shape: a
    # book quotes the full game, and the yardage on one particular carry is a
    # slice of it, which is rule 7 in the same form as Rush Yards in First 5
    # Attempts.
    #
    # Sacks Taken (31 rows) is the sharpest rule 1 case in today's packet,
    # because the market that would be mapped to it is ALREADY IN THIS FILE
    # and already working. `player_sacks` is canonical, quoted by draftkings
    # and fliff at 3,182 snapshots, two-sided, and labelled plainly "Sacks" --
    # it would pass the namespace test, pass the shape test, and pass the book
    # test. It is a DEFENDER's sacks-recorded line, and "Sacks Taken" is the
    # quarterback being sacked: the opposite side of the same play, a
    # different player on a different roster, settling off a different box
    # score column. The board already posts "Sacks" as its own stat and that
    # is what player_sacks is mapped to eight lines above; pointing a second
    # stat at it would price a QB against a pass rusher and look configured
    # doing it. No sacks-taken market appears in the top 80 either.
    #
    # THE LAST SENTENCE STOPPED BEING TRUE 2026-09-26: `player_sacks_taken` is
    # in the full 921-market listing, prizepicks alone at 24 snapshots and
    # non-normalising -- see the prizepicks-only block above "completion
    # percentage". It changes nothing, and the rule 1 argument above is the
    # reason it changes nothing: a market meaning "the QB was sacked" is still
    # not the market meaning "the defender recorded a sack", however many books
    # quote it. Recorded so the next reader who finds the market does not read
    # the stale half-sentence as the whole verdict.
    "player touchdowns (combo)": None,
    "yards on first rush attempt": None,
    "sacks taken": None,
    # --- 2026-09-20: three stats new to the NFL board, all rejected, and all
    # three the same shape -- a COUNT OF PERIODS in which a yardage threshold
    # was cleared. Halves with 25+ Receiving Yards (36 rows), Halves with 25+
    # Rush Yards (35) and Quarters with 5+ Receiving Yards (30) settle at 0-2
    # or 0-4, and what is being counted is a half or a quarter clearing a
    # milestone, not yards.
    #
    # That fails three rules before the book list is reached, which is why no
    # alias and no new market could rescue them:
    #   * rule 7 -- the unit measured is a half or a quarter. The NFL's period
    #     keys do exist (player_1h_receiving_yards at 50,553 snapshots,
    #     player_1q_receiving_yards at 37,188, both pick6-only, neither
    #     normalising), and this stat is not even one of those: it is a count
    #     OVER them.
    #   * rule 2 -- "25+ receiving yards in a half" is a yes/no per half, and
    #     the markets shaped like it are milestone ladders: draftkings'
    #     player_receiving_yards_milestones___1st_half (2,580 snapshots),
    #     ___1st_quarter (1,696), and player_receiving_yards_milestones_50_or_
    #     more (1,543) on FIVE consensus books. One-sided, nothing to devig,
    #     while the board line is an over/under on the count.
    #   * rule 1 -- even a two-sided per-half yardage line would not settle
    #     with this. 24 yards in each half is 48 receiving yards and ZERO
    #     qualifying halves; 25 and 0 is fewer yards and ONE. The two numbers
    #     do not move together, so a yardage market is not this event however
    #     it is priced.
    # No count-of-qualifying-periods market appears anywhere in the 80 markets
    # the packet lists for americanfootball_nfl, and today that listing reaches
    # down to 1,524 snapshots -- thinner than anything already rejected here.
    "halves with 25+ receiving yards": None,
    "halves with 25+ rush yards": None,
    "quarters with 5+ receiving yards": None,
    # --- 2026-09-21: two more of the same family, and that is the finding.
    # Quarters with 5+ Rush Yards (37 rows) and Halves with 100+ Pass Yards
    # (30) are the fourth and fifth count-of-qualifying-periods stats the
    # board has posted in two days. The block directly above rejects the
    # first three and every word of it applies here unchanged, so this entry
    # records only what is NEW rather than restating the argument:
    #
    #   * the rush and pass sides now have the same milestone ladders the
    #     receiving side had, and they are bigger. player_rushing_yards_
    #     milestones_25_or_more is at 23,371 snapshots on THREE consensus
    #     books (draftkings, fanatics, fanduel) and the _10_or_more rung at
    #     25,926 on FOUR; player_passing_yards_milestones_150_or_more is at
    #     8,572 on FIVE (bet365, betmgm, draftkings, fanatics, fanduel).
    #     "25+ rushing yards" and "150+ passing yards" are exactly the board's
    #     thresholds wearing exactly the board's wording, on more consensus
    #     books than most markets this file HAS mapped. They are still
    #     one-sided "N or more" props with no under to devig (rule 2) and
    #     none of them normalises, so index_props never holds them either.
    #   * there is no 5-yard rushing rung and no 100-yard passing rung in the
    #     listing at all, so even the name match is partial.
    #
    # The rule 1 objection is the one that survives all of that, and it is
    # worth restating in the rush and pass numbers because it is what makes
    # these unmappable rather than merely unpriced today: 4 rushing yards in
    # each of four quarters is 16 rush yards and ZERO qualifying quarters,
    # while 5 and 0 and 0 and 0 is fewer yards and ONE. 99 passing yards in
    # each half is 198 pass yards and ZERO qualifying halves, while 100 and 0
    # is fewer yards and ONE. The count and the yardage move in opposite
    # directions, so player_rush_yds and player_pass_yds -- canonical, on
    # nine consensus books each, and already mapped to Rush Yards and Pass
    # Yards -- are not this event however they are priced.
    "quarters with 5+ rush yards": None,
    "halves with 100+ pass yards": None,
    # --- 2026-09-26: ONE stat new to the NFL board, and the only stat in the
    # whole of today's packet that was not already an explicit None here.
    # Anytime TDs (Combo) (70 rows) is rejected three times over, and the
    # order matters because each objection survives the other two being fixed:
    #   * "(Combo)" is two players' touchdowns added together, and
    #     match_board() joins ONE board row to ONE player, so a multi-player
    #     composite has nothing to join to before the market question is even
    #     asked. Same rejection as "player touchdowns (combo)" above, MLB's
    #     "Pitcher Strikeouts (Combo)", WNBA's "Points (Combo)" and CFB's
    #     "Rush Yards (Combo)".
    #   * "anytime" is a yes/no on a single event with no other side to devig,
    #     which is rule 2 and the whole reason "anytime tds" above is None.
    #   * the one market that names it is `player_anytime_tds_combo`,
    #     PRIZEPICKS ALONE at 70 snapshots against exactly 70 board rows --
    #     the board quoted back at the board. It does not normalise either.
    # Read from the FULL 921-market americanfootball_nfl listing rather than
    # the packet's top-80 cut, so the "it must be below the cut" hedge the
    # 2026-09-18 and 2026-09-19 absence rejections needed does not apply: the
    # market is there, it is PrizePicks', and that is worse than absent.
    "anytime tds (combo)": None,
    # --- 2026-09-28: FIFTEEN stats this map had no entry for at all, which is
    # the largest single batch of absences this file has ever closed, and the
    # finding is about HOW they were found rather than about any one of them.
    #
    # Today's packet lists twenty unmapped NFL stats and ALL TWENTY were
    # already explicit Nones above -- read from the packet alone the NFL map
    # is complete. It is not. board_gaps() run directly, past the packet's
    # MIN_ROWS=25 floor, returns THIRTY-NINE unmapped NFL stats, and fifteen
    # of them were absent from this dict rather than rejected in it. The
    # packet cannot show them because gather() drops every stat under 25 rows
    # before the league is even assembled, and fourteen of these fifteen are
    # under 25. That floor is the stat-level twin of the 8-league cap that hid
    # LA LIGA (2026-09-19) and NHLP (2026-09-23): both hide the small, and
    # small is where absences accumulate.
    #
    # They fall into three families, and each family already has decided
    # members in this dict, so none of these is a new judgement -- only a new
    # row. All figures from the FULL 566-market americanfootball_nfl listing
    # pulled today, not the packet's 80-market cut.
    #
    #   * PERIOD COUNTS (rule 7 in stat form). "Quarters with 25+ Pass Yards"
    #     (27 rows), "Quarters with 1+ Reception" (26), "Quarters with 10+
    #     Receiving Yards" (3), "Quarters with 10+ Rush Yards" (2), "Halves
    #     with 40+ Receiving Yards" (1). Each counts how many PERIODS clear a
    #     threshold; books quote the full game, so this is a different event
    #     twice over -- the period slice and the count-of-periods wrapper --
    #     and the threshold makes each period leg one-sided besides. Five
    #     siblings are already None above ("quarters with 5+ rush yards" and
    #     the rest). Each has exactly one market and it is prizepicks':
    #     player_quarters_with_25_plus_pass_yards (1 snapshot),
    #     player_quarters_with_1_plus_reception (3),
    #     player_quarters_with_5_plus_receiving_yards (1). 0 of 11 consensus.
    #   * MULTI-PLAYER COMPOSITES ("(Combo)"). "Receiving Yards (Combo)" (19),
    #     "Punt Touchbacks (Combo)" (15), "Field Goal Yards (Combo)" (13),
    #     "Longest FG Made Yds (Combo)" (13), "Pass Yards (Combo)" (13),
    #     "Shortest FG Made Yds (Combo)" (13), "Rush Yards (Combo)" (11),
    #     "FG Made (Combo)" (10). Two players' totals added together, and
    #     match_board() joins ONE board row to ONE player, so there is nothing
    #     to join to before the market question is asked -- the rejection
    #     "anytime tds (combo)" got four days ago, and MLB's "Pitcher
    #     Strikeouts (Combo)", WNBA's "Points (Combo)" and CFB's "Rush Yards
    #     (Combo)" before it. Every one has a market and every market is
    #     PRIZEPICKS ALONE at 1-2 snapshots (player_receiving_yards_combo 2,
    #     player_pass_yards_combo 1, player_rush_yards_combo 1,
    #     player_fg_made_combo 1, player_field_goal_yards_combo 1,
    #     player_longest_fg_made_yds_combo 1, player_shortest_fg_made_yds_combo
    #     1, player_punt_touchbacks_combo 1) -- the board quoted back at the
    #     board, 0 of 11 consensus books on all eight.
    #   * TWO ONE-OFFS. "Punts Inside 20" (14) -- prizepicks'
    #     player_punts_inside_20, 1 snapshot, 0 of 11, non-normalising, and a
    #     narrower event than "punts" (already None above) rather than a
    #     synonym for it. "Pass+Rush+Rec TDs" (7) -- a THREE-stat composite
    #     that no book quotes at all: the closest thing in the listing is
    #     underdog's player_rush___rec_tds and pick6's player_rush__rec_td,
    #     which are two of the three components and neither is on a consensus
    #     book. Summing three separate touchdown lines prices them as
    #     independent when they are the same player's scoring, the same
    #     objection SOCCER_MAP's "goal + assist" carries.
    #
    # `.get()` returned None for all fifteen already, so this changes no
    # behaviour. It changes the record, and the record is the point: an absent
    # stat says nobody looked, a None says somebody did.
    "quarters with 25+ pass yards": None,
    "quarters with 1+ reception": None,
    "quarters with 10+ receiving yards": None,
    "quarters with 10+ rush yards": None,
    "halves with 40+ receiving yards": None,
    "receiving yards (combo)": None,
    "pass yards (combo)": None,
    "rush yards (combo)": None,
    "fg made (combo)": None,
    "field goal yards (combo)": None,
    "longest fg made yds (combo)": None,
    "shortest fg made yds (combo)": None,
    "punt touchbacks (combo)": None,
    "punts inside 20": None,
    "pass+rush+rec tds": None,
    # --- added 2026-09-30: eight more stats with no entry at all, the same
    # two shapes as the fifteen above and found the same way -- board_gaps()
    # past gather()'s 8-league cap and past MIN_ROWS=25. All eight are at 1-2
    # board rows, so no packet could ever have shown them; read against the
    # FULL 647-market americanfootball_nfl listing. Grouped by why:
    #
    #   * MULTI-PLAYER COMPOSITES. "First FG Distance (Combo)" (1 row),
    #     "Kicking Points (Combo)" (1), "Last FG Distance (Combo)" (1),
    #     "PAT Made (Combo)" (1), "Punts (Combo)" (1). Two players' totals
    #     added together, nothing for match_board() to join to, which is the
    #     rejection the eight "(Combo)" stats above already carry. Every one
    #     has exactly one market and every market is PRIZEPICKS at ONE
    #     snapshot (player_first_fg_distance_combo, player_kicking_points_combo,
    #     player_last_fg_distance_combo, player_pat_made_combo,
    #     player_punts_combo) -- the board quoted back at the board, 0 of 11
    #     consensus, and none of the five normalises. "Kicking Points (Combo)"
    #     is the one worth a second look, because "kicking points" IS mapped,
    #     to player_kicking_points on six consensus books: the composite would
    #     look like it could borrow that key, and it cannot, because the board
    #     row names two kickers and the market names one.
    #   * ONE PERIOD COUNT. "Quarters with 1+ Kicking Point" (2) -- rule 7 in
    #     stat form, identical to the five period-count siblings above: a
    #     count of QUARTERS clearing a threshold against a book that quotes
    #     the full game, one-sided per leg besides. Its market is
    #     prizepicks' player_quarters_with_1_plus_kicking_point at 2
    #     snapshots, and the trap beside it is the mapped
    #     player_kicking_points again.
    #   * TWO ONE-OFFS, both rejected on the books rather than on absence,
    #     and both stated with the market so the next reader does not go
    #     looking. "Consecutive Pass Completions" (2) --
    #     player_consecutive_pass_completions, prizepicks, 2 snapshots; it is
    #     also a RUN rather than a count, so it does not settle with
    #     player_pass_completions (already mapped, 7 consensus books) on any
    #     afternoon. "Passer Rating" (2) -- player_passer_rating, prizepicks,
    #     2 snapshots; a composite formula like fantasy score, so rule 1
    #     applies underneath rule 5, and there is no rating key among the 47
    #     in _CANONICAL_MARKETS for an alias to reach.
    "first fg distance (combo)": None,
    "kicking points (combo)": None,
    "last fg distance (combo)": None,
    "pat made (combo)": None,
    "punts (combo)": None,
    "quarters with 1+ kicking point": None,
    "consecutive pass completions": None,
    "passer rating": None,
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
    #
    # UPDATED 2026-09-06, and the picture got worse in a way worth recording.
    # betr no longer sits alone behind this key. Two feed keys normalise into
    # player_pass_tds for americanfootball_ncaaf today:
    #   player_passing_touchdowns  "passing_touchdowns"  847 snapshots
    #                              betr, sleeper
    #   player_pass_tds            "1H Pass TDs"         542 snapshots
    #                              prizepicks, underdog
    # So the canonical key now also collects a FIRST-HALF line -- the same
    # period-prop leak as the NFL one, arriving from the feed side where no key
    # written here can see it. Here it is inert rather than harmful: betr is
    # not in CONSENSUS_BOOKS and sleeper, prizepicks and underdog are all
    # circular pick'em, so 0 of 11 consensus books reach this key and CFB pass
    # TDs price off nothing at all today. Left mapped because it is still the
    # honest canonical key for the stat, and unmapping it would hide the gap
    # rather than close it. `player_passing_tds` -- the straight two-sided "11
    # Passing Tds" line -- is unchanged on FIVE consensus books (bet365,
    # caesars, fanduel, hardrock, parx) at 230 snapshots and still blocked for
    # want of that one alias. Third day running that it is the most valuable
    # blocked market in the packet, and it still cannot be fixed from here.
    #
    # 2026-09-08: the mapping is unchanged, the RANKING is not, and the claim
    # above should not be carried forward a fourth day. `player_passing_tds` has
    # shrunk to bet365 and hardrock at 24 snapshots for NCAAF, and it has left
    # the americanfootball_nfl listing altogether. The alias is still worth
    # adding, but it is no longer the biggest thing blocked on one: that is now
    # the three missing NFL attempt/interception aliases recorded above NFL_MAP,
    # followed by player_longest_reception at eight consensus books and 14,459
    # snapshots. Volume moves week to week; a superlative written down once does
    # not.
    "pass tds": "player_pass_tds",
    # Reachable market, unreachable key. The feed quotes these two-sided on
    # bet365, but normalize_market() has no entry for player_longest_reception /
    # player_longest_rush / player_longest_completion / player_rushing_attempts
    # / player_passing_attempts, so index_props() DROPS those rows before the
    # map is ever consulted. Naming them here would look configured and price
    # nothing, which is the bug above. Priceable only after an alias is added to
    # PARLAY_TO_ODDS_MARKET in shared/feeds/parlayapi.py -- out of scope here.
    #
    # CORRECTED 2026-09-08 for "rush attempts", which no longer belongs to that
    # group and would read as checked if left in it. The NCAAF feed has stopped
    # sending player_rushing_attempts and now sends `player_rush_attempts`
    # ("Rush Attempts", 11 snapshots) -- already in PARLAY_TO_ODDS_MARKET, so it
    # IS canonical, index_props does hold it, and the namespace test would wave
    # a mapping through. The rejection moves to the books: the two quoting it
    # are prizepicks and underdog, both pick'em products _usable() drops as
    # circular, so 0 of 11 consensus books, at 11 snapshots. The CFB board also
    # posted no Rush Attempts rows at all today, so a mapping would price
    # nothing against nothing. Stays None on rule 5, not on reachability.
    #
    # RE-CHECKED 2026-09-18: half of that has gone out of date and the verdict
    # has not. The board HAS posted Rush Attempts rows today -- 124 of them --
    # so "would price nothing against nothing" no longer applies and should not
    # be read as though it did. What still applies is the books.
    # americanfootball_ncaaf's canonical player_rush_attempts is up to 778
    # snapshots, and the two quoting it are still prizepicks and underdog, both
    # pick'em products _usable() drops as circular. 0 of 11 consensus books, so
    # mapping it would price 124 board rows against the board itself. Stays
    # None on rule 5, exactly as before, for a reason that is still true.
    # (player_passing_attempts is unchanged and still in the old group: bet365
    # and hardrock quote it, 10 snapshots, and it does not normalise.)
    #
    # RE-CHECKED 2026-09-19, and both attempt stats now sit on the SAME
    # rejection, which the parenthesis above no longer describes. Both canonical
    # keys have grown -- player_rush_attempts to 1,112 snapshots against 176
    # board rows, player_pass_attempts to 720 against 188 -- and both are quoted
    # by prizepicks and underdog and nobody else, so pass attempts has moved off
    # the reachability objection and onto rule 5 alongside rush attempts. The
    # non-normalising player_passing_attempts that used to carry bet365 and
    # hardrock has dropped out of the listing entirely (the packet shows the top
    # 80 markets by volume and today's NCAAF cut is 480 snapshots), so the
    # honest statement is that it is now below 480, not that it is gone.
    # Mapping either stat would price 364 board rows against two pick'em
    # products, which is the board against the board.
    #
    # The three longest-* rejections below are unchanged and still reachability,
    # not books: player_longest_completion (bet365, hardrock, 1,054 snapshots)
    # and player_longest_reception (bet365, hardrock, 901) have real consensus
    # books behind them and normalise to nothing, so index_props drops the rows
    # before any key written here could name them. Still one alias each in
    # shared/feeds/parlayapi.py, still out of scope from this file.
    #
    # CORRECTED 2026-09-30, and the correction is to the SENTENCE ABOVE, not
    # to a 2026-09-19 figure: "reachability, not books" has stopped being the
    # whole story for CFB. hardrock has left all three keys, so from the full
    # 146-market americanfootball_ncaaf listing each is on ONE consensus book
    # today -- bet365 alone:
    #     player_longest_rush        940 snaps  1 consensus (bet365)  31 rows
    #     player_longest_completion  492 snaps  1 consensus (bet365)   0 rows
    #     player_longest_reception   287 snaps  1 consensus (bet365)  59 rows
    #     player_longest_rec       1,427 snaps  0 consensus (underdog)
    # The verdict is unchanged and the namespace blocker is unchanged, but an
    # alias written for CFB today would buy one book, not the "real consensus
    # books" the paragraph above promises. THIS IS RULE 4 ARRIVING FROM THE
    # OPERATOR'S SIDE: the same three aliases are worth eight consensus books
    # in NFL_MAP and one here, so the NFL figures must not be read as the
    # case for the NCAAF half. Note also that NCAAF spells longest completion
    # `player_longest_completion` while americanfootball_nfl carries BOTH
    # that and `player_longest_passing_completion` -- one alias covers the
    # college key, two are needed for the pro one.
    "longest reception": None,
    "longest rush": None,
    "longest completion": None,
    "rush attempts": None,
    "pass attempts": None,
    # On the board, with no two-sided market behind them. Listed explicitly so
    # a future reader sees they were considered and rejected, not overlooked:
    # touchdown and FG props are quoted as anytime/milestone markets only.
    "player touchdowns": None,
    # ADDED 2026-09-18, and it is the largest unmapped stat in the whole packet:
    # 2,059 CFB board rows, 27% of the CFB board, behind one stat that had no
    # entry here at all. `.get()` already returned None, so this changes no
    # behaviour; it changes the record, and this one was worth the record
    # because by BOOK COUNT it is the strongest market in the NCAAF listing
    # that nothing maps to, and it is still unusable.
    #
    # americanfootball_ncaaf quotes anytime touchdowns three ways:
    #   player_anytime_touchdown_scorer  "62 Anytime Touchdown Scorer"  8,296
    #     snapshots on SIX consensus books (bet365, caesars, draftkings,
    #     fanatics, fanduel, hardrock) -- exactly the profile rule 5 says to
    #     prefer, on a market rule 2 refuses.
    #   player_anytime_touchdowns   "anytime_touchdowns"   51,372 snapshots,
    #     sleeper only, circular.
    #   player_anytime_tds          "Anytime TDs"          1,194, prizepicks
    #     itself, the purest circularity available.
    # None of the three normalises, so index_props drops them all before any
    # map is read -- but that is the reachability objection, and the one that
    # would survive an alias is the shape. "Will he score?" is a yes/no on one
    # event with no other side to devig; the board's Anytime TDs line is priced
    # over and under. Its neighbours in the listing are the same shape for the
    # same reason -- first and last scorer, to score 2+ and 3+, and the
    # receiving/rushing/passing yardage milestone ladders, all one-sided and
    # all on 4-6 consensus books. Volume and book count are not the test.
    "anytime tds": None,
    # Refined 2026-09-03. "anytime/milestone only" was true of Player
    # Touchdowns (anytime/first/last/2+/3+ across 5-6 books) but not quite of
    # these two: betr does quote a straight "Receiving TD" / "Rushing TD" /
    # "Rush+Rec TD" line. They stay None for the OTHER reason in this file --
    # player_receiving_touchdowns / player_rushing_touchdowns /
    # player_rushing_receiving_touchdowns normalise to nothing, so index_props()
    # drops them -- and betr is one book, below the bar in any case.
    #
    # THE BETR CLAIM IS DEAD, corrected 2026-09-30. betr does not appear
    # anywhere in the full 146-market americanfootball_ncaaf listing, for
    # these keys or any other, so the paragraph above describes a book that
    # has left the feed -- and it reads as the near miss to go back and check
    # when there is nothing there to check. What quotes the two stats today:
    #     player_rec_tds     "Rec TDs"    214 snaps  prizepicks    (144 rows)
    #     player_rush_tds    "Rush TDs"    82 snaps  prizepicks     (60 rows)
    #     player_rush___rec_tds            4,048     underdog  (the composite)
    # 0 of 11 consensus books on all three, every quote a pick'em product
    # _usable() drops as circular, and none of them normalises -- so the
    # verdict now has THREE independent grounds and none of them is the one
    # written above. The 1H/1Q variants beside them
    # (player_receiving_tds_1st_half 1,521, player_rush_tds_1st_half 1,133,
    # player_rush_tds_1st_quarter 838, all underdog) fail rule 7 on top. The
    # only touchdown markets on real books here are the anytime/first/last/2+
    # family, which is rule 2 and is argued under "anytime tds" below.
    "rec tds": None,
    "rush tds": None,
    "int": None,
    "fg made": None,
    "pat made": None,
    "pass+rush yds": None,
    # STAYS None 2026-09-17, and this is rule 4 in its clearest form: the NFL
    # map gained "rush+rec yds" -> player_rush_reception_yds today, and that
    # key must NOT be copied down here. Market keys differ by sport, and
    # americanfootball_ncaaf's listing carries no rush+rec YARDS market of any
    # spelling -- the nearest thing is `player_rush___rec_tds` ("Rush + Rec
    # TDs", underdog, 244 snapshots), which is touchdowns rather than yards,
    # does not normalise, and sits on a pick'em product. Carrying the NFL key
    # across would be the silent zero one namespace over: canonical, so the
    # namespace test waves it through, and matched against an index that holds
    # no such key for this sport. 41 board rows stay unpriced, honestly.
    "rush+rec yds": None,
    # Stays None, and 2026-09-06 gave it a much better disguise than it had.
    # americanfootball_ncaaf now lists `player_points` labelled "Fantasy
    # Points" -- canonical (player_points is basketball's key, so the namespace
    # test passes it), 90 snapshots, and quoted by BETMGM, an actual consensus
    # book. That makes it the first fantasy-points market in this file that is
    # neither a game total in disguise (the NFL "Total Points Range" trap) nor
    # pick'em-only (the MLB underdog one). It is rejected on the other two
    # rules instead. Rule 5: one book at 90 snapshots is thin, not a consensus.
    # Rule 1: fantasy score is not one event but a scoring formula, and betmgm's
    # weights are not PrizePicks' weights, so the same afternoon settles
    # differently on each -- a name match on "fantasy" says nothing about
    # whether the two resolve together.
    #
    # THE BOOK CHANGED 2026-09-19 and the paragraph above would now be wrong if
    # read on its own, so: betmgm has left this key. americanfootball_ncaaf's
    # player_points today is UNDERDOG ALONE at 1,643 snapshots, still labelled
    # "Fantasy Points". Volume is up eighteenfold and the quality is down --
    # the one consensus book that made this the best-disguised of the three
    # player_points traps is gone, so CFB's trap has collapsed into the MLB
    # one: a genuine fantasy-points market on a DFS pick'em product that
    # _usable() drops as circular, 0 of 11 consensus books. Rule 5 now rejects
    # it outright and the rule 1 objection underneath is unchanged and is
    # still the one that would survive a consensus book coming back.
    # (TestCFBPlayerPointsIsBetmgmFantasyPoints keeps its name and its
    # 2026-09-06 assertions, which are about what was true that day; the live
    # claim is the one here.)
    "fantasy score": None,
    # ADDED 2026-09-20. Rush Yards (Combo) (25 rows) is two players' rushing
    # yards added together, and it is rejected exactly as MLB's "Pitcher
    # Strikeouts (Combo)", WNBA's "Points (Combo)" and NFL's "Player
    # Touchdowns (Combo)" are: match_board() joins ONE board row to ONE
    # player, so a multi-player composite has nothing to join to before the
    # market question is even asked. No "Combo" market has appeared in an
    # NCAAF listing in any packet this file has seen.
    #
    # It is also the only CFB decision today that could NOT have been read off
    # the packet's market list, because there is no market list:
    # americanfootball_ncaaf returned exactly THREE markets -- moneyline
    # (1,098 snapshots, 7 consensus books), spreads (583) and totals (266) --
    # and no player prop of any spelling. Re-probed live against
    # /sports/americanfootball_ncaaf/props/markets on 2026-09-20 and confirmed
    # at 3 markets, all game-level.
    #
    # NOTHING ABOVE THIS LINE IS UNMAPPED ON THAT BASIS, and the note exists so
    # the next reader does not do it either. The packet was generated at 08:00
    # on a Saturday, before any kickoff, and college props post close to game
    # time; one empty listing is a slate, not evidence that bet365 has stopped
    # quoting college receiving yards. It is the same rule that kept
    # player_pass_completions mapped through its absence on 2026-09-16, and
    # the cost of getting it wrong is asymmetric -- unmapping six working keys
    # on a morning slate would cost 4,447 priced rows to save nothing.
    #
    # CONFIRMED 2026-09-21, one day later, and it is worth recording because a
    # judgement call that turns out right is as much evidence as one that
    # turns out wrong. americanfootball_ncaaf returned EIGHTY markets today
    # against yesterday's three, and the player props are back:
    # player_reception_yds at 441 snapshots on bet365 (plus prizepicks and
    # sleeper), player_pass_yds and player_rush_yds at 104 each on bet365,
    # player_pass_tds at 35. Four of the six keys mapped above are quoting
    # again by a consensus book less than 24 hours after the listing that
    # held none of them. Saturday morning before kickoff was a slate, exactly
    # as assumed, and the six mappings that were kept are pricing today.
    #
    # Two genuine CFB changes today, neither of them a new mapping. Both
    # attempt stats have gone the other way: player_rush_attempts and
    # player_pass_attempts -- canonical, prizepicks/underdog-only, and
    # rejected on rule 5 in the block above -- are absent from today's
    # listing altogether, and that listing runs all the way down to ONE
    # snapshot, so this is absence rather than a volume cut. The rejection
    # does not move; its ground is now absence on top of the books. And
    # player_passing_tds, the alias-blocked "11 Passing Tds" line this file
    # has flagged for the operator since 2026-09-04, is back on bet365 -- one
    # consensus book at 4 snapshots, so the alias is worth no more today than
    # it was yesterday, but it has not vanished.
    "rush yards (combo)": None,
    # --- 2026-09-28: the two remaining "(Combo)" absences, and the day's
    # NCAAF slate note, which is the part that matters more than either stat.
    #
    # THE SLATE: americanfootball_ncaaf lists SEVENTY-EIGHT EVENTS today and
    # NINE MARKETS, every one of them game-level -- spreads (6,831 snapshots,
    # 9 consensus books), moneyline (6,093, 9), totals (4,344, 9), pinnacle's
    # alternate lines and team totals, a CFP futures market and two prophetx
    # first-half lines. NOT ONE PLAYER PROP OF ANY SPELLING. This is the third
    # time this map has seen that listing (2026-09-20 at 3 markets,
    # 2026-09-21 at 80 with the props back) and the reading is unchanged and
    # now twice-confirmed: a Monday-morning listing is a slate, not evidence
    # that bet365 has stopped quoting college receiving yards. Seven working
    # mappings stay exactly where they are. Unmapping them would cost every
    # priced CFB row to save nothing -- the asymmetry the 2026-09-21 entry
    # above recorded when this judgement was vindicated inside 24 hours.
    #
    # It does mean every CFB decision below is decided on the CANONICAL
    # NAMESPACE and on rule 4, not on books: there are no books to count
    # today, and NFL's counts must not be carried across.
    #
    # THE TWO STATS, both absent from this dict rather than rejected in it,
    # both found by running board_gaps() past the packet's MIN_ROWS=25 floor:
    #   * Receiving Yards (Combo) (9 rows) and Pass Yards (Combo) (1) --
    #     two players' yardage added together, which match_board() cannot join
    #     because it joins one board row to ONE player. Identical to "rush
    #     yards (combo)" one line above, added 2026-09-21 for the same reason.
    #     americanfootball_ncaaf quotes no combo market today because it
    #     quotes no player market today; the NFL listing carries
    #     player_receiving_yards_combo and player_pass_yards_combo at TWO and
    #     ONE snapshots from PRIZEPICKS ALONE, and that is an NFL fact which
    #     rule 4 forbids importing here -- it is recorded as context, not as
    #     grounds.
    "receiving yards (combo)": None,
    "pass yards (combo)": None,
}

# NHL, PROBED FOR THE FIRST TIME 2026-09-23. Until today this map had no
# comment block at all -- not a stale one, none -- because every audit since
# this file started tracking dates ran against a board on which NHL had zero
# rows. It has 139 today, at 71.9% mapped, and it is INVISIBLE TO THE PACKET:
# gather() sorts leagues by unmapped rows and stops at eight, NHL has 39
# unmapped, and the eighth league in today's packet (R6) has 114. So this
# block exists because board_gaps() was run directly, past the cap -- the
# method the 2026-09-20 audit had to invent to rescue LA LIGA, now earning its
# keep a second time.
#
# THE STATE OF icehockey_nhl TODAY: 23 markets, of which exactly ONE
# normalises -- `player_goals`, fanduel, 531 snapshots, 1 of 11 consensus
# books. The rest are futures, game lines (moneyline, puck_line, totals) and a
# draftkings ladder of season-long and yes/no specials: "Player to Record X+
# Regular Season Points", "Goalie to Record X+ Shutouts", "Team to Win with a
# Shutout". Nothing in that list is a two-sided player over/under except
# possibly the one key already mapped.
#
# FIVE OF THE SIX LIVE MAPPINGS ABOVE REACH NOTHING TODAY, and none of them is
# unmapped on that basis. player_shots_on_goal, player_points, player_assists,
# player_blocked_shots and player_total_saves are absent from all 23 markets.
# This is ABSENCE OF THE MARKET, not the missing-alias failure the NFL block
# describes: there is no longer-spelled feed key sitting beside them waiting
# for a PARLAY_TO_ODDS_MARKET entry, there is simply no player prop menu on
# this sport key yet. The NHL regular season has not started; the board's own
# rows are preseason and opening-week. Unmapping six keys on that would be the
# empty-NCAAF-slate mistake of 2026-09-20 with a longer time horizon, and the
# cost is asymmetric in exactly the same way -- it would cost every NHL row
# the moment the prop menu arrives, to save nothing now.
#
# A HAZARD ON THE ONE MAPPING THAT DOES REACH A BOOK, recorded and not acted
# on, for the same reason as the basketball one above. `player_goals` is
# labelled "Total Goals", and icehockey_nhl separately lists `totals` (also
# "Total Goals"), `player_team_total_goals`, `player_puck_line`,
# `player_moneyline` and `player_total` -- so in this sport key the `player_`
# prefix is not a promise that the event is a player's. fanduel's
# player_goals may be a GAME total wearing the canonical player-goals key,
# which would be the basketball player_points shape exactly. It may equally be
# a real player line; one sampled label cannot tell, and the 2026-09-19
# per-row check on basketball_wnba is the precedent for not guessing.
# FLAGGED FOR THE OPERATOR alongside the NBA check above: props_multi per-row
# against live icehockey_nhl once the NHL posts a real slate.
#
# The three stats below had NO ENTRY IN THIS MAP AT ALL before today --
# silently absent rather than explicitly rejected, which `.get()` makes
# indistinguishable at runtime and which is the whole reason this file records
# Nones.
#
# ---------------------------------------------------------------------------
# 2026-09-29: THE SEASON STARTED AND EVERY FACT ABOVE THIS LINE IS OUT OF
# DATE. The paragraphs above are kept because they are dated and were true on
# 2026-09-23, but a reader who stops there will be wrong about this league in
# every particular, so the correction goes here rather than in a later block.
#
# icehockey_nhl lists 251 MARKETS today, not 23, and SEVEN of them normalise,
# not one. Read from the full listing rather than the packet's 80-market cut
# (whose floor today is 87 snapshots), consensus counts against
# CONSENSUS_BOOKS:
#     player_goals          17,657 snaps  2 consensus  bovada, fanduel
#     player_points          7,420        4 consensus  bovada, caesars,
#                                                      draftkings, hardrock
#     player_assists         4,144        4 consensus  same four
#     player_shots_on_goal   2,470        5 consensus  the four plus fanduel
#     player_blocked_shots     165        0 consensus  underdog alone
#     batter_hits              126        0 consensus  prizepicks, underdog
#     player_blocks             29        2 consensus  draftkings, hardrock
# So FOUR of the six live mappings now reach real books, where on 2026-09-23
# five of six reached nothing. The 2026-09-23 decision not to unmap them on an
# empty menu is the one this file got right by waiting; it is recorded here
# because the cost of that call was asymmetric in exactly the direction
# claimed, and the menu arrived six days later.
#
# THE HAZARD FLAGGED ABOVE IS PARTLY SETTLED AND PARTLY NOT. player_goals is
# still labelled "PLAYER_GOALS 0.5" on bovada and fanduel, which is a player
# line and not the game total the 2026-09-23 paragraph feared; but
# player_points' and player_assists' sampled labels are now "Player To Record
# 2 Or More Points" and "Player To Record 1 Or More Assists", which are
# MILESTONE spellings. One sampled label per key still cannot settle it -- the
# same key carries "Assists" on other books in the same listing -- and the
# answer decides whether four consensus books are two-sided or one-sided, not
# whether the event is right. The props_multi per-row check flagged on
# 2026-09-23 is therefore still the ask, and it is now worth more than it was.
#
# TWO NHL ALIAS GAPS, both new today and both the NFL "longest" shape:
#   * GOALIE SAVES, 52 board rows, is mapped to player_total_saves, which is
#     canonical and ABSENT from all 251 markets -- so the stat reads mapped
#     and prices nothing. `player_saves` is right there on FOUR consensus
#     books (caesars, draftkings, fanatics, hardrock, plus novig and
#     underdog) at 250 snapshots and does not normalise. One line in
#     PARLAY_TO_ODDS_MARKET -- player_saves -> player_total_saves -- turns 52
#     rows on, and no value writable in this file can do it.
#   * POWER PLAY POINTS, 62 rows, needs a NEW CANONICAL KEY as well as an
#     alias, which is the NFL "fg made" shape rather than the "longest" one.
#     See its own reason below.
# FLAGGED FOR THE OPERATOR, under the three NFL "longest" aliases.
#
# 2026-09-30 SETTLES BOTH OF THE 2026-09-29 NHL ITEMS -- the alias gaps
# directly above and the declined swap directly below -- AND IN OPPOSITE
# DIRECTIONS. Read this before either, because one of them is now describing
# a market that no longer exists.
#
#   * GOALIE SAVES: `player_saves` IS GONE. /save/ matches NOTHING in
#     today's full 261-market icehockey_nhl listing -- not player_saves, not
#     player_total_saves, not a save market of any spelling from any book.
#     Yesterday it was four consensus books at 250 snapshots and the
#     cheapest real coverage on the board; twentyfour hours later there is
#     nothing to alias. The mapping is LEFT ALONE: "goalie saves" still
#     points at the canonical player_total_saves, which still reaches
#     nothing, and unmapping a working canonical key because one morning's
#     listing is empty is the empty-NCAAF-slate mistake -- the same call the
#     2026-09-23 audit made for five NHL keys and which came good in six
#     days. The operator ask survives with a caveat rather than a figure: the
#     alias is still one line and still correct, but it is worth writing on a
#     morning the market is there. 56 board rows today, up from 52, all of
#     them counted as MAPPED and none of them priced -- which is why this
#     one is invisible in the coverage number and has to be written down.
#   * BLOCKED SHOTS: THE WATCH RESOLVED AGAINST THE SWAP, which is the
#     useful outcome of having declined it. `player_blocks` has NOT held its
#     two consensus books for a week -- draftkings has left, so it is
#     hardrock and prizepicks today, ONE consensus book at 35 snapshots --
#     while the incumbent `player_blocked_shots` has gone the other way,
#     fliff plus sleeper and underdog at 301 snapshots, also one consensus
#     book but ten times the volume. Swapping on 2026-09-29's one day of
#     evidence would have traded a key that is now the stronger of the two
#     for one that is now the weaker. Recorded as a check that came back,
#     not as a fact about hockey: one day of evidence was the objection, and
#     two days is not the answer to it either. The mapping stays. 59 board
#     rows, and neither key reaches a book that _usable() keeps, so they are
#     priced off nothing either way -- the choice was never worth a swap on
#     one morning, and today is why.
#
# ONE MAPPING WORTH SWAPPING AND DELIBERATELY NOT SWAPPED. "blocked shots"
# maps to player_blocked_shots, which today is UNDERDOG ALONE (165 snapshots,
# 0 of 11) -- a pick'em product, so _usable() drops every row and the mapping
# prices nothing. The new `player_blocks` key in the same listing is the same
# event (a skater blocking a shot), is canonical, and is on TWO CONSENSUS
# BOOKS, draftkings and hardrock. It was not taken because it is 29 snapshots
# against 165 on ONE DAY of evidence, 8 board rows ride on it, and swapping a
# live mapping on one morning's listing is the mistake the empty-NCAAF-slate
# rule exists to prevent -- run backwards. Coverage does not move either way:
# "blocked shots" already counts as mapped. RECORDED AND WATCHED; if
# player_blocks holds its two books for a week it is the better half.
# ---------------------------------------------------------------------------
NHL_MAP: dict[str, str | None] = {
    "points": "player_points",
    "shots on goal": "player_shots_on_goal",
    "goals": "player_goals",
    "assists": "player_assists",
    "blocked shots": "player_blocked_shots",
    # 2026-10-15: the deferred player_saves -> player_total_saves alias is
    # written (shared/feeds/parlayapi.py) -- the market came back on six books.
    "goalie saves": "player_total_saves",
    "fantasy score": None,
    # --- added 2026-09-23, REASONS CORRECTED 2026-09-29 ---
    # Power Play Points (62 rows, up from 30). REASON CORRECTED, VERDICT
    # UNCHANGED, and corrected rather than appended to because the 2026-09-23
    # text it replaces would now send a reader hunting for a market they
    # would then find:
    #
    #   "the nearest market is draftkings' player_power_play_goals_scored,
    #    and power-play GOALS are not power-play POINTS ... it is draftkings
    #    alone, 1 of 11 consensus books."
    #
    # That was rule 1 on a SUBSET market, and it is not the situation today.
    # icehockey_nhl now carries `player_powerplay_points`, labelled "1042
    # Powerplay Points", on CAESARS AND HARDROCK -- two consensus books, 187
    # snapshots -- and it is the stat itself, goals AND assists, not a subset
    # of it. Rule 1 has nothing left to say and rule 5 is satisfied at the
    # two-book margin. Its prizepicks/underdog twin `player_power_play_points`
    # (893 snapshots, 0 of 11) is the circular one, and this does not rest on
    # that either.
    #
    # THE REJECTION NOW RESTS ENTIRELY ON THE NAMESPACE, which is a different
    # fact and a more actionable one. Neither spelling normalises, and this is
    # the DEEPER of the two blockers this file distinguishes: there is no
    # power-play key of any kind among the 47 in _CANONICAL_MARKETS, so an
    # alias would have nothing to point at. It needs a NEW CANONICAL KEY as
    # well as an alias in shared/feeds/parlayapi.py -- two changes, the NFL
    # "fg made" shape rather than the one-line NFL "longest" shape -- and
    # until both land, any value written here names something index_props can
    # never hold. 62 board rows. FLAGGED FOR THE OPERATOR.
    #
    # STRENGTHENED 2026-09-30, figures only, verdict and grounds unchanged.
    # `player_powerplay_points` has gained a book and an order of magnitude
    # of volume in one day: CAESARS, FLIFF AND HARDROCK -- three consensus
    # books -- at 2,191 snapshots, against two books and 187 yesterday. It is
    # sleeper's fourth quote and nothing else has changed about it: it is the
    # stat itself, two-sided, and it does not normalise. 83 board rows today.
    # This is now the best-supported market in this file that no alias can
    # reach, and it is the one on the operator list that needs TWO changes
    # rather than one. Its circular twin `player_power_play_points`
    # (prizepicks and underdog, 444 snapshots) and draftkings'
    # `player_power_play_goals_scored` (181, the subset market the
    # 2026-09-23 reason wrongly rested on) are both unchanged in shape.
    #
    # STRENGTHENED AGAIN 2026-10-01, figures only, and the trend is now the
    # finding. `player_powerplay_points` holds its three consensus books
    # (CAESARS, FLIFF, HARDROCK, with sleeper fourth) at 6,936 snapshots from
    # the full 320-market listing -- 187 on 2026-09-29, 2,191 on 2026-09-30,
    # 6,936 today, so a 37x rise in volume over three packets with the book
    # count steady. A market behaving like that is being maintained, not
    # posted and forgotten, which is the distinction the "three books at 29
    # snapshots" note under NFL "tackles+ast" turns on. 101 board rows today,
    # up from 83. IT REMAINS THE BEST-SUPPORTED MARKET IN THIS FILE THAT NO
    # ALIAS CAN REACH, and nothing about the blocker has moved: no power-play
    # key among the 47 in _CANONICAL_MARKETS, so it still needs a new
    # canonical key AND an alias. STILL FLAGGED FOR THE OPERATOR.
    #
    # ONE SHAPE CHANGE WORTH A LINE, in the twin rather than the market: the
    # circular `player_power_play_points` HAS CHANGED HANDS, from prizepicks
    # and underdog on 2026-09-30 to NOVIG AND UNDERDOG today (2,003
    # snapshots). It is still 0 of 11 consensus and still unusable, but it is
    # unusable for a differently-shaped reason now -- novig is an EXCHANGE,
    # excluded from CONSENSUS_BOOKS because its price is already no-vig and
    # devigging it would shave a margin that is not there, not because it is
    # a pick'em product quoting the board back at itself. Recorded because
    # "prizepicks and underdog" is the phrase this file uses to mean circular,
    # and it would be the wrong phrase for this key tomorrow.
    # draftkings' `player_power_play_goals_scored` (150) is the subset market
    # the 2026-09-23 reason wrongly rested on and is unchanged in shape.
    "power play points": None,
    # Plus/Minus (34 rows, up from 6). REASON CORRECTED, VERDICT UNCHANGED.
    # The 2026-09-23 text said "no market of any shape ... plus/minus appears
    # nowhere in icehockey_nhl's 23 markets". There are 251 markets today and
    # one of them is `player_plus_minus`, labelled "Plus Minus", 683
    # snapshots. A rejection resting on ABSENCE is the kind this file keeps
    # having to correct, because the market turning up reads as the verdict
    # being wrong too.
    #
    # It still fails, twice, and neither failure is absence: the two books are
    # PRIZEPICKS AND UNDERDOG, 0 of 11 consensus -- the board priced against
    # the board, which _usable() drops as a DFS flat payout -- and the key
    # does not normalise, so index_props holds no row for it regardless. No
    # canonical key describes plus/minus either, so like power play points it
    # would need a new canonical key as well as an alias; unlike power play
    # points there is no consensus book behind it to make that worth asking
    # for.
    #
    # RE-CHECKED 2026-10-01, figures only, both failures intact.
    # `player_plus_minus` is 1,022 snapshots from the full 320-market listing
    # (683 on 2026-09-30) and the two books are STILL PRIZEPICKS AND UNDERDOG
    # -- 0 of 11 consensus, the board priced against the board. The key still
    # does not normalise and there is still no plus/minus key among the 47 in
    # _CANONICAL_MARKETS. 74 board rows, up from 34. Noted beside power play
    # points above because the two moved together in volume and did not move
    # together in books, which is exactly the difference that keeps one on the
    # operator list and the other off it: growth on two pick'em products is
    # not evidence of anything a devig could use.
    "plus/minus": None,
    # Goals Allowed (3 rows). REASON CORRECTED 2026-09-29 on the same
    # absence-turned-presence pattern as plus/minus. The 2026-09-23 text said
    # "the only candidates are team or game totals"; `player_goals_allowed` is
    # in today's listing, labelled "Goals Allowed", a goalie's own number and
    # the board's stat exactly. It is PRIZEPICKS ALONE at 8 snapshots and does
    # not normalise, so it now fails rule 5 and rule 3 rather than rule 1. The
    # old team-total objection still disposes of `totals` and
    # `player_team_total_goals` -- a team total has no player to join to, and
    # match_board() joins one board row to one player -- but they are no
    # longer the only candidates and the reason must not say they are.
    "goals allowed": None,
    # --- added 2026-09-29: three stats with NO ENTRY IN THIS MAP AT ALL,
    # found the way the 2026-09-23 three were, by running board_gaps() past
    # gather()'s 8-league cap. NHL is 1,168 rows at 88.7% today with 132
    # unmapped, against 357 for the eighth league that did make the packet --
    # so a league that has nearly finished being mapped stays invisible to
    # this audit precisely BECAUSE it is nearly finished. All three also sit
    # under MIN_ROWS=25, so no packet could have shown them at any cap. ---
    #
    # Hits (14 rows) -- the sharpest trap anywhere in today's evidence,
    # because it would PASS the namespace test that catches everything else.
    # icehockey_nhl's feed key `player_hits` normalises to `batter_hits`:
    # normalize_market is sport-blind, so BASEBALL'S key is the one
    # index_props would file an NHL body-check line under, and "hits" ->
    # "batter_hits" written here would be canonical, would be the right event
    # (an NHL hit is a hit), and would actually match rows. It fails on the
    # BOOKS alone: prizepicks and underdog, 126 snapshots, 0 of 11 consensus,
    # both pick'em products that _usable() drops as circular. Same shape as
    # the MLB underdog player_points trap -- right namespace, right event, no
    # reference -- and better disguised, because nothing in the key's spelling
    # warns that it arrived from another sport.
    "hits": None,
    # Time On Ice (13 rows) -- `player_time_on_ice` exists, labelled "Time On
    # Ice", PRIZEPICKS ALONE at 13 snapshots. 0 of 11 consensus, and it does
    # not normalise; there is no minutes-played key in _CANONICAL_MARKETS for
    # an alias to reach, so this is the two-change shape again. Recorded as
    # rule 5 and rule 3, explicitly NOT as absence.
    #
    # RE-CHECKED 2026-10-01: unchanged in shape and larger on both sides.
    # `player_time_on_ice` is PRIZEPICKS ALONE at 33 snapshots from the full
    # 320-market listing, still 0 of 11 consensus and still non-normalising,
    # against 27 board rows (up from 13). The stat crossed into the packet's
    # visible unmapped list for the first time today, which is a board-size
    # fact rather than a market one -- nothing here moved toward priceable.
    "time on ice": None,
    # Faceoffs Won (6 rows) -- `player_faceoffs_won`, labelled "Faceoffs Won",
    # prizepicks and underdog at 277 snapshots. Right event, 0 of 11 consensus
    # books, does not normalise, and no canonical faceoff key exists. The one
    # consensus quote anywhere near it is draftkings'
    # `player_first_faceoff_winning_team` (16 snapshots), which is a TEAM
    # market on ONE faceoff -- rule 1 twice over, and rule 2 besides.
    "faceoffs won": None,
    # --- added 2026-09-30: the three stats this map still had no entry for,
    # found the same way as the 2026-09-29 three and also under MIN_ROWS=25.
    # With these, every stat the NHL board posts today has an entry. ---
    #
    #   * Goalie Fantasy Score (8 rows) -- the fantasy rejection this file
    #     applies everywhere, and for once ABSENCE is the first objection
    #     rather than the second: /fantasy/ matches NOTHING in the full
    #     261-market icehockey_nhl listing -- no player_goalie_fantasy_score,
    #     no player_fantasy_points, no fantasy key of any spelling, from any
    #     book including prizepicks itself. Underneath that the standing rule
    #     1 objection is unchanged and is what would survive a market
    #     appearing: fantasy score is a scoring formula, not an event, so one
    #     operator's weights are not PrizePicks' weights and the same night
    #     settles differently on each. SOCCER_MAP's "goalie fantasy score"
    #     carries the same reason against a market that does exist there.
    #   * Goals (Combo) (5 rows) and Goalie Saves (Combo) (4) -- two players
    #     added together, nothing for match_board() to join to, the rejection
    #     MLB's "Pitcher Strikeouts (Combo)", WNBA's "Points (Combo)" and
    #     NFL's eight "(Combo)" stats already carry. "Combo" appears nowhere
    #     in the 261, so the market side is empty as well; the traps are the
    #     mapped `player_goals` (4 consensus books) and the mapped-but-
    #     unreachable `player_total_saves`, and a composite may borrow
    #     neither -- the board row names two players and the market names one.
    "goalie fantasy score": None,
    "goals (combo)": None,
    "goalie saves (combo)": None,
    # --- added 2026-10-18 ---
    #
    #   * Shots On Goal (Combo) (33 rows) -- two players' shots summed, so
    #     match_board() has no single player to join it to, the rejection the
    #     two NHL combos above already carry. Unlike them, a combined market
    #     DOES exist: draftkings' `player_combined_player_shots_on_goal_milestones`
    #     (16,365 snapshots). It is a milestone ladder ("X+"), one-sided and
    #     not devigable (rule 2), on one book (rule 5), and does not
    #     normalise. The trap is the mapped single-player
    #     `player_shots_on_goal`; the combo may not borrow it.
    "shots on goal (combo)": None,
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
#
# ---------------------------------------------------------------------------
# 2026-09-06 coverage audit: again ZERO new mappings, and the reason is now
# structural rather than circumstantial.
#
# Same exhaustive method, run from the MARKET side because that direction
# terminates: for every market in every candidate sport key of
# data/coverage_evidence.json, the canonical key was taken from the packet's
# normalises_to (NOT use_this_key -- see below), then the bookmaker list was
# intersected with CONSENSUS_BOOKS. Board 59,427 rows, 20,917 mapped.
#
# The result in one line: across MLB, NFL and CFB there is exactly ONE
# reachable canonical market that no stat maps to, `player_points`, and it is a
# trap in all three sports. NFL player_assists is a second, and the board has no
# stat for it (it is defensive assists, draftkings). Everything else reachable
# is already mapped. Every stat the packet calls unmapped in those three
# leagues was ALREADY an explicit None before this audit ran -- 33 of 33. The
# MLB/NFL/CFB gap is not a mapping backlog and cannot be closed from this file.
#
# A method note for whoever runs this next, because it cost time. The packet's
# `use_this_key` field is only trustworthy for markets that normalise: where a
# market does NOT normalise, use_this_key is filled in with the FEED key, so
# writing it into a map here produces exactly the silent zero this module's
# docstring warns about. `normalises_to` is the field that is null in that
# case, so filter on that first and read use_this_key second.
#
# What is new today, none of it a mapping:
#   * a HAZARD on an existing NFL mapping. The feed key player_pass_tds carries
#     "1Q Pass TDs" from bovada (a consensus book) into the canonical
#     player_pass_tds that NFL_MAP already uses, alongside fliff's genuine
#     full-game line. A period prop reaching an active mapping from the feed
#     side, invisible to every key written here. Recorded in NFL_MAP, not acted
#     on: the fix is a split in parlayapi.py, and unmapping the stat would
#     discard the honest rows with the bad ones. Top of the operator list.
#     CFB has the same leak ("1H Pass TDs", prizepicks/underdog) but inert,
#     because no consensus book reaches that key at all.
#   * a THIRD player_points trap, the best-disguised yet: NCAAF "Fantasy
#     Points" from betmgm, an actual consensus book, so it is neither a game
#     total (NFL) nor pick'em-only (MLB). Rejected on thinness and on fantasy
#     scoring not being one event. All three are pinned by name in the tests,
#     because no mechanical filter in this file can catch any of them.
#   * seven soccer stats and their rejections written down for the first time
#     (SOCCER_MAP), and the stale "anytime-scorer only" reason for Goals
#     corrected -- a two-sided player_goals exists now; it is the books that
#     fail, 0 of 11.
#   * UFC's reason re-derived: mma_ufc returns 0 markets today, not one-sided
#     ones, which is a stronger rejection than the text it replaces.
#
# The unconfigured leagues have not moved. SOCCER, EPL, TENNIS and CS2 are
# quoted by 0 of 11 consensus books on every normalising market for the fifth
# consecutive probe -- novig, sleeper, underdog and prizepicks only. That run
# length is now long enough that these should be treated as structurally
# unpriceable rather than re-probed daily.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-08 coverage audit: no stat became priceable, the two leagues new to
# the packet are both rejections, and the day's real finding is in three
# mappings that ALREADY EXIST and reach nothing -- see NFL_MAP, and the bullet
# below. Board 36,242 rows, 13,303 mapped.
#
# Same method as 2026-09-06, run from the market side: for every market in every
# candidate sport key, take the canonical key from `normalises_to` (never from
# `use_this_key`, which falls back to the FEED key when a market does not
# normalise), then intersect its bookmaker list with CONSENSUS_BOOKS.
#
# In the three configured leagues in today's packet the finding is the same one,
# now for the third consecutive audit: all 25 stats the packet lists as unmapped
# for MLB, NFL and CFB were ALREADY explicit Nones -- 25 of 25, none silently
# absent. Reading it the other way round, from the markets: exactly two reachable
# canonical keys in those leagues have no stat pointing at them, and both are
# already-documented traps (NFL player_points "Total Points Range" on bovada and
# fanduel, and NFL player_assists, which is draftkings' DEFENSIVE assists market
# with no board stat to join to). MLB has zero unmapped reachable keys. The
# remaining gap in those leagues is still not a mapping backlog.
#
# The two new leagues, both added to NO_BOOK_REFERENCE below:
#   * FIBA (168 rows) -- its own sport key, basketball_fiba_world_cup_women,
#     lists six markets, all pinnacle and all game-level. The rest of its
#     candidate list is other sports' keys, and that is rule 4 in its clearest
#     form: basketball_nba holds NBA events, so a FIBA player row has nothing
#     there to join to even where the key names match perfectly.
#   * DARTS (76 rows) -- the feed carries no darts sport key at all. All six
#     candidates are name-similarity artifacts (tennis_atp, esports, valorant,
#     cs2, lol, a Danish football key) and the only canonical markets among them
#     are the two Counter-Strike collisions.
#
# Also today, none of it a new mapping:
#   * a DUPLICATE KEY removed from NFL_MAP. "rush+rec yards" appeared twice in
#     one dict literal, mapped first and None second; Python kept the None
#     silently, so the visible mapping had never priced a row. Deleted, with the
#     reason left on the surviving entry. Behaviour identical, record honest.
#   * CFB "rush attempts" re-derived. Its old reason -- the feed key does not
#     normalise -- has stopped being true; the NCAAF feed now sends the canonical
#     player_rush_attempts. It stays None on the books instead (prizepicks and
#     underdog, 0 of 11 consensus, 11 snapshots). Same class of correction as
#     the CS2 and soccer-Goals reasons rewritten on earlier passes: a reason
#     that has quietly stopped being true still reads as checked.
#   * THE FINDING OF THE DAY, and it is not a missing mapping but three
#     PRESENT ones. Crossing the map against the packet in the unrun direction
#     -- which mapped key does the feed never emit? -- shows
#     player_rush_attempts, player_pass_attempts and player_pass_interceptions
#     absent from every NFL
#     market, because the feed spells all three the long way
#     (player_rushing_attempts, player_passing_attempts, player_interceptions)
#     and PARLAY_TO_ODDS_MARKET has no alias for any of them. 7-8 consensus
#     books each. 399 NFL board rows are counted as MAPPED today while matching
#     nothing. Recorded in full above NFL_MAP; the fix is three lines in
#     parlayapi.py and it is now top of the operator list.
#   * a hazard on the BASKETBALL player_points mapping, seen only because FIBA's
#     candidate list drags basketball_nba and basketball_wnba into a packet on a
#     day neither league had board rows. Recorded in full above WNBA_MAP,
#     deliberately not acted on, flagged for the operator.
#
# TENNIS, SOCCER and CS2 were in today's packet and each has today's re-probe
# appended to its existing reason rather than replacing it, because nothing
# changed and the run length is the point: sixth consecutive probe at 0 of 11
# consensus books. EPL, UFC, KBO, NPB, LoL, VAL and MLBLIVE were NOT in today's
# packet -- no board rows, so no candidate sports, so nothing was checked -- and
# their reasons keep their older dates untouched. A stale date is information; a
# restamped one would be a lie about work that was not done.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-10 coverage audit. Board 19,763 rows, 8,754 mapped (44.3%). Eight
# leagues in the packet: NFL, CFB, SOCCER, CS2, TENNIS, FIBA, and two new
# ones, TT and LOL.
#
# One real mapping backlog this time, all in NFL: five stats new to the board
# since 2026-09-08. Four have no candidate market of any shape in today's
# packet -- Completion Percentage, Completions in First 10 Pass Attempts, Rush
# Yards Per Carry, Rush Yards in First 5 Attempts. The fifth, Tackles+Ast, has
# a near miss (player_tackles_and_assists, 1,357 snapshots) that does not
# normalise and is sleeper-only regardless. All five recorded as explicit
# Nones in NFL_MAP. CFB had no unmapped stat that was not already an explicit
# None; nothing to add there.
#
# TT (table tennis) is a first appearance and goes straight to
# NO_BOOK_REFERENCE: table_tennis's one canonical market is the same
# Odd/Even-parity player_points trap already on record from the TENNIS
# candidate list, this time on a consensus book (bovada) -- and still rejected
# on shape, not the book, because rule 2 needs an over/under. Everything else
# in its candidate list is a game prop or a match-level tennis market with no
# player attached.
#
# LOL was already in NO_BOOK_REFERENCE, spelled "LoL" -- a key no caller could
# ever read, because base_league() upper-cases the board name before any
# lookup reaches this file (the identical bug was found and fixed in
# run/stream.py on 2026-09-07). Renamed to "LOL" and re-derived rather than
# just re-cased, since the old text ("esports props are not carried two-sided")
# predates this file tracking dates or consensus-book counts at all. Verdict
# unchanged in substance: 0 of 11 consensus books, and the two markets that do
# normalise are Maps-1+2+3 composites of the wrong stat besides.
#
# SOCCER, CS2, TENNIS and FIBA were all in today's packet and all hold at 0 of
# 11 consensus books, each with today's re-probe appended to its existing
# reason. Nothing moved from NO_BOOK_REFERENCE to LEAGUES and nothing moved
# the other way.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-16 coverage audit. Board 34,680 rows, 13,059 mapped (37.7%). Eight
# leagues in the packet: SOCCER, TENNIS, NFL, MLB, CFB, CS2, VAL and, for the
# first time, PGA. ZERO new mappings.
#
# Same method, market side first: `normalises_to` (checked again against the
# live normalize_market) and then the bookmaker list against CONSENSUS_BOOKS.
#   * NFL, MLB, CFB: all 23 stats the packet lists as unmapped were ALREADY
#     explicit Nones. Every reachable canonical key on a consensus book is
#     already mapped, except NFL player_points ("Total Points Range", now
#     bovada only), the standing trap.
#   * The NFL markets that WOULD move coverage are all non-normalising feed
#     keys on 6-10 consensus books: player_passing_tds (9), player_longest_
#     reception (8, 5,095 snapshots, against 563 Longest Reception rows --
#     the largest unmapped NFL stat), player_rushing_attempts (9),
#     player_passing_attempts (8), player_interceptions (8), player_longest_
#     rush (6). Every one needs an alias in parlayapi.py. The packet's
#     use_this_key for each is the FEED key, so writing it here would be the
#     silent zero this module's docstring describes.
#   * NFL Pass+Rush Yds (186 rows) and Rush+Rec Yds (48): the only markets
#     are sleeper's player_passing_and_rushing_yards / _rushing_and_receiving_
#     yards, which don't normalise, and sleeper is circular. Unchanged.
#   * The NFL "1Q Pass TDs" hazard has widened to fanduel. See NFL_MAP.
#   * Absent from today's packet but still mapped, left alone because one
#     day's absence is a slate, not evidence: CFB player_pass_completions and
#     MLB pitcher_walks (feed player_walks_allowed), alongside the three NFL
#     attempt/interception keys already recorded above NFL_MAP.
#   * PGA is new and goes to NO_BOOK_REFERENCE. SOCCER, TENNIS, CS2 and VAL
#     get today's re-probe appended. VAL's reason was undated and last
#     touched before this file tracked consensus counts, so it now has one.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-18 coverage audit. Board 45,681 rows, 20,324 mapped (44.5%). Eight
# leagues in the packet: SOCCER, CFB, NFL, EPL, MLB, CS2, TENNIS and WNBA.
# ZERO new mappings, SIX new rejections, and three reasons corrected that had
# stopped being true.
#
# Method unchanged and run from the market side, because that direction
# terminates: for every market in every candidate sport key, take the canonical
# key from `normalises_to` (never from `use_this_key`, which falls back to the
# FEED key when a market does not normalise), re-check it against the live
# normalize_market, then intersect the bookmaker list with CONSENSUS_BOOKS.
# Re-checking the packet against the live function is not ceremony: it is the
# only way to notice an alias landing, and today it found one disagreement --
# baseball_mlb's player_strikeouts, which the packet reports as
# non-normalising because it is scored without a line, while normalize_market
# splits it by line into batter_ and pitcher_strikeouts. Both already mapped.
#
# The result in the configured leagues, for the seventh consecutive audit:
# every reachable canonical key quoted by at least one consensus book is
# already mapped. MLB 17 of 17, WNBA 8 of 8, CFB 5 of 5, NFL 9 of 9. The only
# unmapped reachable key in any of them is NFL player_points, the standing
# trap, and today it changed disguise again -- see NFL_MAP.
#
# The six new rejections, all stats the board has started posting and none of
# which had an entry in its map:
#   * CFB Anytime TDs (2,059 rows, 27% of the CFB board and the largest
#     unmapped stat in the packet) and NFL Anytime TDs (451). Rule 2, and the
#     clearest case of it yet: player_anytime_touchdown_scorer is on SIX
#     consensus books in both sports at 8,296 and 18,689 snapshots. It is a
#     yes/no on one event with no other side to devig, while the board line is
#     an over/under count. Book count is not the test.
#   * NFL Punts (26) and Yards on First Reception (83) -- absent from the 80
#     markets the packet lists for americanfootball_nfl, a listing truncated by
#     volume at 720 snapshots, so anything that exists is thinner than every
#     market already rejected here as too thin. First Reception is a rule 7
#     slice of the game besides.
#   * WNBA Points (Combo) (36) -- two players summed, and match_board joins one
#     row to one player; no book quotes it either.
#   * WNBA FG Attempted (33) -- prizepicks alone at 36 snapshots, and it does
#     not normalise.
#
# The three corrections, each of the same class this file keeps finding -- a
# rejection that is still right for a reason that has stopped being true:
#   * NFL player_points is bovada's "Fantasy Points" today, not the banded
#     "Total Points Range" game total the 2026-09-03 note describes; that label
#     has moved to pinnacle's non-normalising player_game_props. Still
#     unmapped, now on the fantasy grounds rather than the wrong-event ones.
#   * player_rush_attempts is no longer one of the three NFL mappings that
#     reach nothing. The feed now sends the canonical spelling as well (2,040
#     snapshots, bovada), so that stat reaches one consensus book instead of
#     none. Two of three remain blocked on an alias; see above NFL_MAP.
#   * CFB "rush attempts" was rejected partly because the board posted no such
#     rows. It posts 124 today. The books are still prizepicks and underdog, so
#     the verdict holds on rule 5 alone, which is what the note now says.
#
# What would still move coverage is not in this file, and it has not changed:
# the biggest blocked markets are non-normalising feed keys on 8-9 consensus
# books -- player_longest_reception (8 books, 14,007 snapshots, against 901
# NFL Longest Reception rows), player_interceptions (9), player_rushing_
# attempts (9), player_longest_completion (8), player_passing_attempts (8),
# player_longest_rush (7) and NCAAF player_passing_tds (5). Each needs one
# alias in shared/feeds/parlayapi.py. Writing any of them here would be the
# silent zero this module's docstring exists to describe.
#
# SOCCER, EPL, TENNIS and CS2 were in today's packet and hold at 0 of 11
# consensus books, each with today's re-probe appended to its existing reason
# rather than replacing it. UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT
# and PGA were NOT in today's packet and are not restamped.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-20 coverage audit. Board 81,141 rows, 29,328 mapped (36.1%). Eight
# leagues in the packet: SOCCER, LA LIGA, EPL, NFL, CFB, MLB, TENNIS, CS2.
# ZERO new mappings, FOUR new stat rejections, and SEVEN leagues moved out of
# neither pile -- the last of those is the day's finding and the only one that
# changes how the audit sees the board.
#
# Method unchanged and run from the market side, because that direction
# terminates: for every market in every candidate sport key, take the
# canonical key from `normalises_to` (never from `use_this_key`, which falls
# back to the FEED key when a market does not normalise), re-check it against
# the live normalize_market, then intersect the bookmaker list with
# CONSENSUS_BOOKS. The packet and the live function agreed on every key today.
#
# In the configured leagues, for the ninth consecutive audit, every reachable
# canonical key quoted by at least one consensus book is already mapped. NFL
# 9 of 9, MLB 14 of 14. Exactly two reachable keys in those leagues have no
# stat pointing at them and both are standing traps: NFL player_assists
# (draftkings' DEFENSIVE assists, 14,671 snapshots, and the board posts no
# plain Assists line to join it to -- see the Tackles+Ast note) and NFL
# player_points (bovada's "Fantasy Points", 3,423 snapshots, one consensus
# book). 46 of the 46 stats the packet calls unmapped across NFL, CFB and MLB
# were already explicit Nones, except the four added today.
#
# The four new stat rejections, each a stat the board has started posting with
# no entry in its map at all:
#   * NFL Halves with 25+ Receiving Yards (36 rows), Halves with 25+ Rush
#     Yards (35), Quarters with 5+ Receiving Yards (30) -- a count of PERIODS
#     clearing a milestone, which fails rules 7, 2 and 1 in that order. The
#     nearest markets are draftkings' one-sided milestone ladders, including
#     the 1st-half and 1st-quarter receiving-yards variants. See NFL_MAP.
#   * CFB Rush Yards (Combo) (25) -- two players summed, and match_board()
#     joins one row to one player. See CFB_MAP.
#
# A SLATE NOTE THAT MUST NOT BE READ AS EVIDENCE, recorded in CFB_MAP as well:
# americanfootball_ncaaf returned THREE markets today -- moneyline, spreads,
# totals -- and no player prop of any spelling. Confirmed live, so it is not a
# stale packet. The packet was built at 08:00 on a Saturday and college props
# post near kickoff; one empty listing is a slate, not a market disappearing,
# and CFB's six working mappings are untouched. The same rule kept
# player_pass_completions mapped through its absence on 2026-09-16.
#
# THE FINDING: seven leagues were in neither pile, and the packet could never
# have shown them. gather() sorts by unmapped rows and stops at eight leagues;
# everything below that cut is invisible to this audit however long it sits
# unrecorded. LA LIGA was rescued on 2026-09-19 because it happened to be big
# enough to make the cut. So board_gaps() was run directly, past the cap:
# thirteen leagues were in neither LEAGUES nor NO_BOOK_REFERENCE, seven of
# them clearing the audit's own MIN_ROWS=25 bar on at least one stat.
# EUROGOLF (184 rows), RL (106), DOTA2 (83), AFL (61), R6 (60), BANANA BALL
# (48) and HANDBALL (42) are each probed on their own account below and each
# is rule 8: 0 of 11 consensus books, mostly because no book quotes the sport
# at all. The six sub-threshold leagues are named in that block too, so the
# next reader sees thirteen accounted for rather than seven.
#
# A SECOND, SMALLER HOLE found on the way: candidate_sports() can miss a
# league's real sport key entirely. "RL" scores highest against
# rugbyleague_nrl and never reaches
# esports_rocket_league_rlcs_world_championship; "R6" returns rugbyleague_nrl
# and tennis_utr and never reaches esports_rainbow_six_siege. Both real keys
# were found by substring over the 842-sport list and probed. Neither changes
# a verdict today -- one returns 0 markets and the other one prizepicks-only
# per-map prop -- but a league whose key the scorer cannot find would look
# like a league with no markets, and those are not the same finding. FLAGGED
# FOR THE OPERATOR; the fix is in run/coverage_audit.py, not writable here.
#
# SOCCER, LA LIGA, EPL, TENNIS and CS2 were in today's packet and hold at 0 of
# 11 consensus books, each with today's re-probe APPENDED to its existing
# reason rather than replacing it. UFC, KBO, NPB, LOL, VAL, FIBA, DARTS,
# MLBLIVE, TT and PGA were not in today's packet and are not restamped.
# ---------------------------------------------------------------------------
#
# ---------------------------------------------------------------------------
# 2026-09-22 coverage audit. Board 51,940 rows, 26,985 mapped (52.0%). Eight
# leagues in the packet: SOCCER, NFL, TENNIS, MLB, CFB, LA LIGA, WNBA, CS2.
# ZERO new mappings, TWO new stat rejections (both WNBA), FOUR leagues
# re-probed and held, ZERO leagues moved pile. THREE stale reasons corrected.
#
# Method unchanged and still run from the market side, because that direction
# terminates: for every market in every candidate sport key, take the
# canonical key from `normalises_to` -- NEVER from `use_this_key`, which falls
# back to the FEED key when a market does not normalise and is therefore a
# trap wearing the name of the field the prompt tells you to use -- re-check
# it against the live normalize_market, then intersect the bookmaker list with
# CONSENSUS_BOOKS. The packet and the live function agreed on every key today.
#
# ONE DEPARTURE FROM THE PACKET, and it changed nothing, which is the point of
# recording it. The packet truncates each sport to its 80 highest-volume
# markets; americanfootball_nfl has 444 and baseball_mlb 543, so more than
# four fifths of the NFL listing was invisible. sport_markets() costs 0
# credits, so the full listing was pulled for all four configured sport keys
# and re-run through normalize_market. It surfaced five normalising NFL keys
# the packet's top-80 had hidden (player_rush_attempts, player_pass_attempts,
# player_rush_reception_yds, player_assists, player_kicking_points) and one
# MLB key (pitcher_walks). EVERY ONE OF THEM IS ALREADY MAPPED. Counting the
# full listings rather than the packet's: of the canonical keys quoted by at
# least one consensus book, CFB has 6 of 6 mapped, WNBA 8 of 8, MLB 15 of 15,
# and NFL 8 of 9. The ninth is the documented trap and not a gap -- NFL
# player_points, bovada's "Total Points Range", a BANDED GAME TOTAL wearing
# basketball's canonical points key, rejected on the event under rule 1 and
# left deliberately unmapped (see the MLB_UNPRICEABLE note, which describes
# the same key's MLB twin). It is the only reachable, consensus-quoted key in
# any configured league that no stat points at. But "the packet showed me
# nothing" and "there is nothing" were not the same sentence until the full
# listing was read, and on a 444-market sport they could easily diverge.
#
# WHY NOTHING WAS MAPPED. Of the 36 stats the packet calls unmapped across the
# four configured leagues (NFL 20, MLB 7, WNBA 5, CFB 4), 34 were already
# explicit Nones in the map for their league. The two that were
# not are both WNBA and both rejected under rule 1, and they share a shape
# worth naming: each has a canonical, well-quoted near-neighbour that is
# ALREADY MAPPED TO A DIFFERENT STAT. "3-PT Attempted" against player_threes
# (which "3-pt made" holds) is attempts against makes; "Offensive Rebounds"
# against player_rebounds (which "rebounds" holds) is a subset against the
# whole. Mapping either would not merely price the wrong quantity, it would
# point two board stats at one market and return identical prices for two
# stats that do not settle together. See WNBA_MAP.
#
# THE FINDING: THE REMAINING NFL GAP IS A FEED-ALIAS BACKLOG AND IT HAS GROWN
# A BOOK. NFL is 12,831 rows at 59.3% and its three largest priceable-shaped
# holes are one file away from being priced, in a file this job may not edit:
#     player_longest_reception  4 consensus books  1,122 board rows
#     player_longest_rush       3 consensus books    373 board rows
#     player_longest_completion 3 consensus books    243 board rows
# All three are two-sided over/unders on real books, named exactly after the
# board's stat, and all three return None from normalize_market, so
# index_props drops their rows before any key written here could name them.
# 1,738 NFL rows behind three aliases in shared/feeds/parlayapi.py. The
# longest-reception market was on two consensus books when this was first
# recorded on 2026-09-02 and is on four today. FLAGGED FOR THE OPERATOR.
#
# THREE STALE REASONS CORRECTED, each one a rejection whose VERDICT still
# holds but whose stated GROUNDS had stopped being true. They are corrected
# rather than appended to, because a wrong reason reads as a checked one:
#   * NFL "rec targets" said "No targets market at any book in the packet."
#     There are two (player_targets on underdog, player_rec_targets on
#     prizepicks). The rejection now rests on rules 5 and 3, not on absence.
#   * NFL "longest completion" / "pass+rush yds" / "fg made" shared the reason
#     "Sleeper is the only book quoting these." False for two of the three:
#     player_longest_completion is on bet365, betmgm and draftkings, and
#     player_passing_rushing_yards is on SEVEN consensus books. Both are
#     blocked on reachability, not on books -- a materially different fact for
#     anyone deciding where an alias is worth writing.
#   * NFL "tackles+ast" described player_assists as draftkings-quoted at 5,690
#     snapshots, the strongest temptation in the 2026-09-19 packet. It is
#     underdog alone at 128 today, so it now fails rule 5 as well as rule 1.
# The first two would each have sent a reader hunting for a market they would
# then have found, and concluding the note was wrong about the verdict too.
#
# SOCCER, LA LIGA, TENNIS and CS2 were in today's packet and hold at 0 of 11
# consensus books, each with today's re-probe APPENDED to its existing reason
# rather than replacing it. EPL had no board rows today and is NOT restamped,
# along with UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA, EUROGOLF,
# RL, DOTA2, AFL, R6, BANANA BALL and HANDBALL.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-09-23 coverage audit. Board 39,899 rows, 25,272 mapped (63.3%). Eight
# leagues in the packet: TENNIS, NFL, SOCCER, CFB, MLB, CS2, WNBA, R6. ZERO
# new mappings, FIVE new rejections, ONE new NO_BOOK_REFERENCE entry, THREE
# stale reasons corrected -- and every one of the six things worth recording
# today came from OUTSIDE the packet. That is the finding.
#
# Method unchanged and still run from the market side, because that direction
# terminates: for every market in every candidate sport key, take the
# canonical key from `normalises_to`, re-check it against the live
# normalize_market, then intersect the bookmaker list with CONSENSUS_BOOKS.
#
# ON `use_this_key`, SETTLED EMPIRICALLY THIS TIME RATHER THAN BY ASSERTION,
# because this file and the audit prompt appear to disagree and a future
# reader should not have to relitigate it. All 589 markets in today's packet
# were classified: for the 63 that normalise, use_this_key is IDENTICAL to
# normalises_to in 63 of 63 cases; for the 526 that do not, use_this_key is
# identical to feed_key in 526 of 526. gather() builds the field as
# `canon or raw`, which is exactly that behaviour. So the two rules give the
# SAME ANSWER on every market that can be mapped, and differ only on markets
# that cannot be mapped at all -- where use_this_key silently hands back the
# feed key. Filter on normalises_to first and read use_this_key second and
# both rules are satisfied at once. The packet and the live normalize_market
# agreed on 588 of 589 keys; the one disagreement is the known line-split
# baseball_mlb player_strikeouts, both halves of which are already mapped.
#
# WHY NOTHING WAS MAPPED. Every reachable canonical key quoted by at least one
# consensus book, in every configured league, is ALREADY MAPPED -- read from
# the FULL market listings rather than the packet's 80-market cut, as on
# 2026-09-22 (NFL lists 664 markets, MLB 537, NBA 418, NCAAF 143, WNBA 100,
# NHL 23). NFL 9 of 10, CFB 6 of 6, MLB 15 of 15, WNBA 8 of 8, NHL 1 of 1,
# NBA 3 of 3. The tenth NFL key is player_points and it is the standing trap,
# wearing its FOURTH label in twenty days -- see NFL_MAP, because today's
# label changes the KIND of objection for the first time.
#
# Of the 36 stats the packet calls unmapped across the four configured leagues
# it covers (NFL 10, CFB 11, MLB 8, WNBA 5), 36 of 36 were ALREADY explicit
# Nones. Not one stat in today's packet needed adding, in either direction.
#
# THE FINDING: THE PACKET COULD NOT SEE THE TWO LEAGUES THAT WOKE UP. NHL and
# NBA came out of dormancy onto this board -- the LEAGUES comment below has
# always said they "sit dormant until their seasons" and they are no longer
# dormant -- and gather() sorts leagues by UNMAPPED rows and stops at eight.
# NHL has 39 unmapped rows and NBA has 4, against 114 for the eighth league
# that did make the cut. A league that is mostly mapped is therefore invisible
# to this audit precisely BECAUSE it is mostly mapped, which is the opposite
# of the ordering anyone would want when the question is whether its mappings
# still mean what they meant. board_gaps() was run directly, past the cap:
#   * NHL (139 rows, 71.9%) had NO COMMENT BLOCK IN THIS FILE AT ALL -- not a
#     stale one, none, because every dated audit ran against a board with zero
#     NHL rows. It has one now, with three new explicit Nones (power play
#     points, plus/minus, goals allowed) and two things flagged for the
#     operator: five of its six live mappings reach nothing today because
#     icehockey_nhl has no player prop menu yet (absence of the market, NOT
#     the missing-alias failure), and the sixth may be a game total wearing a
#     player key.
#   * NBA (192 rows, 97.9%) gets its one hole recorded (double-double, rule 2)
#     and turns the 2026-09-19 basketball hazard from hypothetical into
#     dated: the milestone traps recorded that day under basketball_nba now
#     have board rows behind them. All 192 are dated 2026-10-20, so there is
#     no live mispricing -- there is a deadline. See WNBA_MAP.
#   * NHLP (30 rows) was in NEITHER PILE and is now in NO_BOOK_REFERENCE. It
#     is NHL preseason, full-game Shots On Goal, so rule 7 does not reach it;
#     icehockey_nhl simply has no player shots market to join to.
# Three leagues rescued from below the cap in five days, after LA LIGA and the
# seven of 2026-09-20. FLAGGED FOR THE OPERATOR, again: the cap is in
# run/coverage_audit.py and is not writable from here.
#
# THREE STALE REASONS CORRECTED, each a rejection whose verdict holds and
# whose stated grounds had stopped being true -- corrected rather than
# appended to, because a wrong reason reads as a checked one:
#   * NFL "fg made" was rejected ON THE BOOKS yesterday ("the book list still
#     fails", draftkings alone at 11 snapshots). `player_field_goals_made` is
#     275 snapshots on FOUR consensus books today. The verdict survives on a
#     blocker that is DEEPER than the familiar alias backlog: there is no
#     field-goal key anywhere in _CANONICAL_MARKETS, so this needs a new
#     canonical key AS WELL AS an alias -- two changes in parlayapi.py, not
#     one. 101 NFL + 21 CFB rows.
#   * NFL player_points is bovada's "Kicking Points" today. Every previous
#     disguise was a wrong-event trap; this one is the right event, and stays
#     unmapped because the stat that would name it is ALREADY mapped to
#     player_kicking_points on seven consensus books against bovada's one.
#   * The "longest" family's figures are refreshed from the full 664-market
#     listing: reception 5 consensus books (was 4), rush 5 (was 3),
#     completion 4 (was 3). Rows fell with the slate, books rose on all three.
#     Still three one-line aliases, still top of the operator list.
#
# SOCCER, TENNIS, CS2 and R6 were in today's packet and hold at 0 of 11
# consensus books, each with today's re-probe APPENDED rather than
# substituted. LA LIGA and EPL had no board rows and are NOT restamped, along
# with UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA, EUROGOLF, RL,
# DOTA2, AFL, BANANA BALL and HANDBALL.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-09-29 coverage audit. Board 43,960 rows, 20,619 mapped (46.9%). Eight
# leagues in the packet: NFL, MLB, SOCCER, WNBA, TENNIS, NHL, CFB, CS2. ZERO
# new mappings, THREE new rejections, FOUR stale reasons corrected, no new
# NO_BOOK_REFERENCE entry -- and the day's finding is about NHL, which the
# packet did show for once and which every fact in this file about it was
# wrong about.
#
# Method unchanged: for every market in every candidate sport key, take the
# canonical key from `normalises_to`, re-check it against the live
# normalize_market, then intersect the bookmaker list with CONSENSUS_BOOKS.
# Run from the market side because that direction terminates. The packet's
# per-sport market lists are cut at 80 by snapshot volume and today's cut bites
# hard on the big keys -- americanfootball_nfl lists 554 markets and the cut
# floor is 515 snapshots, hiding 474 of them -- so the FULL listings were
# fetched for all six configured sport keys (NFL 548, MLB 276, NBA 296, WNBA
# 192, NCAAF 137, NHL 251) at 0 credits, as on 2026-09-22 and 2026-09-23.
# Three of today's six recordable facts are below the packet's floor.
#
# WHY NOTHING WAS MAPPED, from the full listings rather than the cut. Of the
# canonical keys that are both reachable and quoted by at least one consensus
# book, in every configured league, all but two are ALREADY MAPPED: MLB 15 of
# 15, WNBA 8 of 8, CFB 4 of 4, NBA 3 of 3, NFL 8 of 9, NHL 4 of 5. The two
# exceptions are NFL's standing player_points trap, wearing its FIFTH label
# today, and NHL's new player_blocks, which is the declined swap below; both
# are argued in their own map blocks. Of the 79 stats board_gaps() reports
# unmapped across the configured leagues, 76 were already explicit Nones and
# the three that were not are the NHL additions below.
#
# THE FINDING: NHL'S SEASON STARTED AND THIS FILE'S NHL BLOCK WAS WRONG IN
# EVERY PARTICULAR. It was written on 2026-09-23 against a 23-market listing
# on a preseason slate and says so honestly; icehockey_nhl lists 251 markets
# today and SEVEN of them normalise. The 2026-09-23 audit's central NHL call
# -- do NOT unmap five keys that reach nothing, because the menu will arrive
# and the cost is asymmetric -- came good in six days: four of the six live
# mappings now reach consensus books. That is the one place this file's
# empty-slate rule can be checked against an outcome rather than argued, and
# it checked out. Three reasons in NHL_MAP had to be corrected because they
# rejected stats on ABSENCE and the markets are now present (power play
# points, plus/minus, goals allowed); all three verdicts survive on books or
# on the namespace instead.
#
# THREE NEW REJECTIONS, all NHL, all found by running board_gaps() past
# gather()'s 8-league cap AND past its MIN_ROWS=25 floor: Hits (14 rows),
# Time On Ice (13) and Faceoffs Won (6). "Hits" is the one to read -- NHL's
# feed key `player_hits` normalises to baseball's `batter_hits`, because
# normalize_market is sport-blind, so a mapping written for it would be
# canonical AND the right event AND would match rows. It is prizepicks and
# underdog only, and the book test is the only thing that catches it.
#
# A FOURTH STALE REASON CORRECTED, in NFL_MAP: "tackles+ast" carried three
# dated paragraphs of near misses, and ALL FOUR candidate markets they name
# are absent from today's full 548-market listing -- no player_assists, no
# player_solo_tackles, no player_tackles_plus_ast, no prophetx per-defender
# composite. 669 board rows whose market side is now empty rather than thin.
#
# TWO NEW ALIAS GAPS FOR THE OPERATOR, both NHL, joining the three NFL
# "longest" aliases that have been top of this list since 2026-09-02:
#     player_saves -> player_total_saves   4 consensus books    52 rows
#         one line in PARLAY_TO_ODDS_MARKET. "Goalie Saves" is already mapped
#         to player_total_saves, which is ABSENT from all 251 markets, so the
#         stat reads mapped and prices nothing.
#     power play points                    2 consensus books    62 rows
#         needs a NEW CANONICAL KEY as well as an alias -- the NFL "fg made"
#         shape. There is no power-play key among the 47 in
#         _CANONICAL_MARKETS.
# Today's NFL figures for the standing three, from the full listing:
# player_longest_reception 3,053 snaps / 5 consensus / 969 rows,
# player_longest_rush 1,305 / 3 / 305, player_longest_completion 404 / 5 /
# 200. 1,474 rows behind three one-line aliases.
#
# ONE SWAP DECLINED AND RECORDED. NHL "blocked shots" maps to
# player_blocked_shots, underdog alone today, so it prices nothing; the new
# canonical `player_blocks` in the same listing is the same event on two
# consensus books. Not taken: 29 snapshots against 165, one day of evidence,
# 8 board rows, and swapping a live mapping on one morning's listing is the
# empty-slate mistake run backwards. Coverage does not move either way. See
# NHL_MAP.
#
# SOCCER, TENNIS and CS2 were in today's packet and hold at 0 of 11 consensus
# books, each with today's re-probe APPENDED rather than substituted. The
# other twenty-three NO_BOOK_REFERENCE entries had no board rows today and
# are NOT restamped.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-09-30 coverage audit. Board 24,642 rows, 10,794 mapped (43.8%). Eight
# leagues in the packet: SOCCER, NFL, TENNIS, CFB, MLB, WNBA, CS2, NHL. ZERO
# new mappings, FIFTEEN new rejections, SEVEN stale reasons corrected, no new
# NO_BOOK_REFERENCE entry -- and today's finding is about how fast a reason
# goes stale, because one written YESTERDAY was false by this morning.
#
# Method unchanged: for every market in every candidate sport key, take the
# canonical key from `normalises_to`, re-check it against the live
# normalize_market, then intersect the bookmaker list with CONSENSUS_BOOKS.
# Run from the market side because that direction terminates. The packet's
# per-sport lists are cut at 80 markets by snapshot volume and today's cut
# bites as hard as any: americanfootball_nfl lists 647 and the cut floor is
# 792 snapshots, hiding 567 of them, so the FULL listings were fetched at 0
# credits for every configured sport key and for the three no-reference
# leagues in the packet (NFL 647, NHL 261, NBA 288, MLB 285, WNBA 155, NCAAF
# 146, table_tennis 130, soccer_usa_mls 67, soccer_other 26, tennis 26,
# tennis_other 20, soccer_epl 9, esports_cs2 8; soccer_fifa_world_cup, the
# key SOCCER_MAP serves, returns 0). BOTH of the packet's limits bit today:
# all FIFTEEN additions are under gather()'s MIN_ROWS=25 board floor, so no
# packet could have shown them at any cap, and FOUR of the seven corrections
# rest on markets under the 80-market snapshot cut -- NFL
# player_solo_tackles (145), player_tackles_plus_ast (13),
# player_passing_rushing_yards (166), player_field_goals_made (269), CFB
# player_rush_tds (82), and the eight-book player_longest_completion (691)
# that is the whole point of the longest-family refresh.
#
# WHY NOTHING WAS MAPPED, from the full listings rather than the cut. Of the
# canonical keys that BOTH reach the index AND are quoted by at least one
# consensus book, in every configured league: MLB 16 of 16 mapped, CFB 6 of
# 6, WNBA 8 of 8, NBA 3 of 3, NFL 9 of 10, NHL 5 of 7. The three exceptions
# are all argued in their own map blocks and none is a gap:
#   * NFL player_points -- the standing trap, wearing its FIFTH label for a
#     second day ("Total Points Range", bovada and underdog, 986 snapshots).
#   * NHL player_blocks -- the swap declined on 2026-09-29 and resolved
#     against today; "blocked shots" already holds the same event.
#   * NHL player_shots_on_target -- SOCCER'S canonical key appearing under
#     icehockey_nhl, bovada alone at 59 snapshots, and the key is
#     per-player-named in the listing ("Shots On Target - Porter Martone
#     (PHI)"), so it is one market per skater rather than one market. The
#     NHL board posts no "Shots On Target" stat to point at it in any case;
#     "Shots On Goal" is mapped to player_shots_on_goal, six consensus
#     books. Recorded because it is the sport-blind-namespace shape again --
#     the NHL "Hits" trap of 2026-09-29 run the other way.
# Every one of the 23 stats the PACKET calls unmapped across the five
# configured leagues it covers was ALREADY an explicit None; not one stat the
# packet could see needed adding in either direction, for the third packet
# running.
#
# THE FINDING: A REASON WRITTEN YESTERDAY WAS FALSE THIS MORNING. The
# 2026-09-29 audit corrected NFL "tackles+ast" to "ALL FOUR CANDIDATES ARE
# GONE ... the market side of it is now empty rather than thin", read from a
# full 548-market listing. Today two of the four are back --
# player_solo_tackles (underdog, 145 snapshots) and player_tackles_plus_ast
# (prizepicks, 13) -- along with player_assists (underdog, 296). The verdict
# never moved; it rests on the books and the namespace, as it did on
# 2026-09-22. What moved is the lifespan of an absence claim, and it is
# twentyfour hours. This file already dates every such claim and names the
# listing size it was read from; today is the argument for the rule, and for
# never letting an absence be the LOAD-BEARING half of a rejection when a
# book or namespace objection is available underneath it.
#
# THE SAME LESSON IN THE OPPOSITE DIRECTION, and this one costs an operator
# item rather than a paragraph. NHL `player_saves` was yesterday's cheapest
# real coverage on the board -- four consensus books, 250 snapshots, one line
# in PARLAY_TO_ODDS_MARKET to turn on 52 rows. It is GONE from all 261
# markets today; /save/ matches nothing at all. "Goalie Saves" (56 rows) is
# still mapped to the canonical player_total_saves and still prices nothing,
# and the mapping is deliberately LEFT ALONE on the empty-slate rule. An
# alias ask has a shelf life too.
#
# FIFTEEN NEW REJECTIONS, all found by running board_gaps() past gather()'s
# 8-league cap AND its MIN_ROWS=25 floor, and all fifteen under that floor at
# 1-16 board rows: WNBA's three "Quarters with N+ Points" (rule 7) and
# Minutes Played; NFL's five "(Combo)" composites, Quarters with 1+ Kicking
# Point, Consecutive Pass Completions and Passer Rating; NHL's Goalie Fantasy
# Score, Goals (Combo) and Goalie Saves (Combo). With these, EVERY stat the
# board posts for a configured league has an entry -- mapped, or an explicit
# None with a reason -- for the first time since the audit started.
#
# SEVEN STALE REASONS CORRECTED, verdicts unchanged on all seven, each
# APPENDED beneath the dated text it corrects rather than replacing it (the
# older paragraphs were true on their dates and the correction is worth more
# sitting under them than in a block a reader might not reach):
#   * NFL "tackles+ast" -- the absence claim above, false in one day.
#   * NFL "longest reception/rush/completion" -- all three now on EIGHT
#     consensus books, up from 5/3/5, and the block now records that longest
#     completion is quoted under TWO feed keys (player_longest_completion,
#     eight books; player_longest_passing_completion, two) so that an alias
#     written from the packet's cut alone would leave six books unreachable.
#   * NFL "pass+rush yds" -- player_passing_rushing_yards up to eight
#     consensus books from seven.
#   * NFL "fg made" -- player_field_goals_made DOWN to two consensus books
#     from four. The 2026-09-23 paragraph withdrew a rule 5 objection that is
#     now half-true again; the verdict rests on the missing canonical key,
#     which no book coming or going can touch.
#   * CFB "longest reception/rush/completion" -- hardrock has left all three,
#     so "reachability, not books" is no longer the whole story here: one
#     consensus book each (bet365). The same three aliases are worth eight
#     books in the NFL and one in college, which is rule 4 arriving from the
#     operator's side.
#   * CFB "rec tds" / "rush tds" -- the betr claim is dead; betr is absent
#     from the whole 146-market listing. Now prizepicks/underdog, 0 of 11.
#   * NHL "power play points" -- THREE consensus books now (caesars, fliff,
#     hardrock) at 2,191 snapshots, up from two at 187 in one day.
#
# ONE WATCH RESOLVED. The 2026-09-29 audit declined to swap NHL "blocked
# shots" from player_blocked_shots to the better-quoted player_blocks, and
# said it would be the better half if it held two consensus books for a week.
# It held them for one day: draftkings has left, so player_blocks is hardrock
# and prizepicks at 35 snapshots while the incumbent is at 301. Declining a
# swap on one morning's listing was right, and this is the second time in two
# days that the empty-slate rule has been checked against an outcome.
#
# OPERATOR LIST, unchanged in substance and re-ranked by today's books:
#   1. NFL "LONGEST" FAMILY, 782 rows, now EIGHT consensus books on all
#      three, top of this list since 2026-09-02. Four aliases rather than
#      three, because longest completion and longest reception each have two
#      live feed spellings; see NFL_MAP for which.
#   2. NHL POWER PLAY POINTS, 83 rows, three consensus books and 2,191
#      snapshots. Needs a NEW CANONICAL KEY as well as an alias -- there is
#      still no power-play key among the 47 in _CANONICAL_MARKETS.
#   3. NFL RUSH+REC YDS, the mapped stat that reaches one book. The live
#      mapping player_rush_reception_yds is fanduel alone (691 snapshots)
#      while player_rushing_receiving_yards carries TEN consensus books (348)
#      and cannot be named here. One alias turns the other nine on.
#   4. NHL GOALIE SAVES stays on the list with a caveat, not a figure: the
#      alias is still one line and still correct, but player_saves is absent
#      from today's listing, so it is worth writing on a morning it is there.
#   5. gather()'s MIN_ROWS=25 FLOOR and its 8-league cap in
#      run/coverage_audit.py. All fifteen additions today were under the
#      floor; flagged 2026-09-20 (cap) and 2026-09-28 (floor), still unfixed.
#   6. The basketball_nba per-row props_multi check, STILL OPEN and NOT
#      re-checked today. Its 2026-10-20 deadline stands.
#
# SOCCER, TENNIS and CS2 were in today's packet and hold at 0 of 11 consensus
# books, each with today's re-probe APPENDED rather than substituted. Two of
# the three are worth a line for the same reason: soccer_usa_mls's moneyline
# is on SEVEN consensus books and tennis's on SIX, with zero player markets
# between them -- the books are present in both sports and quote no player,
# which is a different and more final thing than a thin market. The other
# twenty-three NO_BOOK_REFERENCE entries were not in the packet and are NOT
# restamped, eleven of them despite having board rows today; the 8-league cap
# is why, and it is item 5 above.
#
# TWO LEAGUES IN NEITHER PILE, both left there deliberately: "BAD" (18 rows,
# stat "Total Points") and "SPECIALS" (7 rows, cross-sport composites like
# "3-PT Made + Shots On Goal"). Both are under MIN_ROWS=25, neither is a
# league, and SPECIALS could not be priced at any book count -- a row pairing
# a basketball stat with a hockey stat has no single market and no single
# player to join to.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-10-01 coverage audit. Board 34,339 rows, 15,292 mapped (44.5%). Eight
# leagues in the packet: SOCCER, CFB, NFL, TENNIS, MLB, WNBA, CS2, NHL. ZERO
# new mappings, ZERO new rejections, SIX stale figures corrected, one new
# WATCH, and no league moved piles.
#
# Method unchanged: for every market in every candidate sport key, take the
# canonical key from `normalises_to`, re-check it against the live
# normalize_market, then intersect the bookmaker list with CONSENSUS_BOOKS.
# Run from the market side because that direction terminates.
#
# ZERO NEW REJECTIONS IS ITSELF THE HEADLINE, and it is the first time this
# file can say it: EVERY ONE of the 38 stats the packet calls unmapped across
# the five configured leagues it covers was ALREADY an explicit None, and the
# other 23 unmapped stats it lists belong to the three no-reference leagues
# in the packet (SOCCER 11, TENNIS 9, CS2 3), all three of which were already
# in NO_BOOK_REFERENCE. 61 unmapped stats in the packet, nothing to add. Not one stat the packet could see needed an entry in
# either direction, for the fourth packet running, and this time there was no
# residue past the cap either. The board is fully triaged as of today.
#
# WHY NOTHING WAS MAPPED, from the full listings rather than the cut. Of the
# canonical keys that BOTH reach the index AND are quoted by at least one
# consensus book, in every configured league: CFB 6 of 6 mapped, MLB 12 of
# 12, WNBA 8 of 8, NBA 3 of 3, NFL 10 of 12, NHL 5 of 7. The four exceptions
# are argued in their own map blocks and not one is a gap:
#   * NFL player_points -- the standing trap, labelled "Kicking Points" today
#     (bovada and underdog, 1,269 snapshots) and still a game-total band.
#   * NFL player_assists -- the assist HALF of "tackles+ast", rule 1, with
#     draftkings back on it today; see NFL_MAP.
#   * NHL player_shots_on_target -- SOCCER'S canonical key under
#     icehockey_nhl, bovada alone, and the NHL board posts no such stat.
#   * NHL player_blocks -- the swap declined 2026-09-29 and resolved against.
#
# THE FINDING: THE PACKET MANUFACTURED FOUR FALSE ABSENCES THIS MORNING, and
# it is the 2026-09-30 finding turned inside out. That day's lesson was that
# an absence claim written from a FULL listing goes stale in twentyfour
# hours. Today's is that an absence claim read off the PACKET can be false
# the moment it is written, because the packet's 80-market cut is not a
# sample -- it is a volume threshold, and today's NFL threshold is the
# harshest yet recorded. americanfootball_nfl lists 895 markets and the
# packet shows 80, cutting at 1,041 SNAPSHOTS and hiding 815 of them. Every
# near miss this file tracks in the league sits UNDER that floor:
#     player_field_goals_made         748 snaps   4 consensus  HIDDEN
#     player_longest_completion       805 snaps   8 consensus  HIDDEN
#     player_passing_rushing_yards    296 snaps   8 consensus  HIDDEN
#     player_rushing_receiving_yards  630 snaps  10 consensus  HIDDEN
#     player_tackles_assists           29 snaps   3 consensus  HIDDEN
# A reader working from today's packet alone would have found NFL "fg made"
# on sleeper, "pass+rush yds" on sleeper and the longest family down to two
# spellings, and would have written five downgrades that are all artefacts of
# the cut. THE FULL LISTINGS WERE FETCHED AT 0 CREDITS for every configured
# sport key and every no-reference league in the packet (NFL 895, NHL 320,
# NBA 319, MLB 166, NCAAF 151, table_tennis 100, soccer_usa_mls 77,
# soccer_other 28, tennis 28, esports_cs2 15; soccer_fifa_world_cup, the key
# SOCCER_MAP serves, returns 0), and every figure written today comes from
# those and not from the packet. THE RULE THIS LEAVES: a figure in this file
# must name the listing it came from, because "absent from the packet" and
# "absent from the feed" are different facts and only one of them is about
# the market.
#
# SIX FIGURES CORRECTED, no verdict moved:
#   * NFL "fg made" -- player_field_goals_made BACK TO FOUR consensus books
#     (draftkings, fanatics, fliff, hardrock) at 748, reversing yesterday's
#     "down to two". The count has gone 1 -> 4 -> 2 -> 4 in four packets
#     while the verdict sat still, which is the argument for resting it on
#     the missing canonical key rather than on books.
#   * NFL "tackles+ast" -- draftkings is BACK on player_assists (1,013, with
#     sleeper and underdog), so "underdog alone at 296" is false. Fourth
#     change of hands in twelve days.
#   * NHL "power play points" -- three consensus books HELD and volume up
#     again: 187 -> 2,191 -> 6,936 across three packets, a 37x rise. 101
#     board rows, up from 83.
#   * NHL "power play points" twin -- the circular player_power_play_points
#     has changed hands from prizepicks/underdog to NOVIG and underdog.
#     Still 0 of 11, but unusable as an exchange rather than as a pick'em
#     product, and "prizepicks and underdog" would be the wrong phrase for it
#     tomorrow.
#   * NHL "plus/minus" -- 1,022 snapshots (from 683), still prizepicks and
#     underdog, 74 board rows from 34. Grew beside power play points and did
#     NOT grow in books, which is why one is on the operator list and one is
#     not.
#   * NHL "time on ice" -- prizepicks alone at 33 (from 13), 27 board rows
#     from 13. Entered the packet's visible unmapped list for the first time,
#     which is a board-size fact and not a market one.
#
# ONE NEW WATCH, AND IT IS A FIRST FOR ITS STAT. NFL `player_tackles_assists`
# is DRAFTKINGS, FLIFF AND HARDROCK -- three consensus books on the whole
# composite, tackles plus assists, the exact event the board posts. Every
# previous rejection of "tackles+ast" fell to rule 1 (composite priced
# against a half) or to rule 5 (right event, prophetx alone). Both are now
# answered and it is STILL NOT MAPPED, on volume: 29 SNAPSHOTS across the
# three books. Three books at 29 is thinner than one book at 1,000, because a
# devig needs both sides quoted at the same moment and 29 observations cannot
# demonstrate that they were. It does not normalise and has no canonical
# target to be aliased to either, so it is the two-change shape. The thing to
# watch is whether 29 becomes a few hundred, NOT whether a fourth book
# arrives -- recorded this way on purpose, because the 2026-09-29 blocked-
# shots watch was written as a book count and resolved as one in a day.
#
# OPERATOR LIST, unchanged in substance and re-ranked by today's full
# listings:
#   1. NFL "LONGEST" FAMILY, 903 rows, EIGHT consensus books on all three
#      (longest reception 14,210 snapshots, longest rush 6,889, longest
#      completion 805), top of this list since 2026-09-02. Four aliases, not
#      three: longest completion and longest reception each have two live
#      feed spellings, and today's packet shows only the thinner one of each
#      pair -- player_longest_passing_completion (2 books) over
#      player_longest_completion (8), player_longest_rec (1) over
#      player_longest_reception (8). Writing either alias from the packet
#      would buy the smaller half.
#   2. NHL POWER PLAY POINTS, 101 rows, three consensus books and 6,936
#      snapshots, tripling in volume for a second day. Needs a NEW CANONICAL
#      KEY as well as an alias -- still no power-play key among the 47 in
#      _CANONICAL_MARKETS.
#   3. NFL RUSH+REC YDS, the mapped stat that reaches one book. The live
#      mapping player_rush_reception_yds is fanduel alone (1,120 snapshots)
#      while player_rushing_receiving_yards carries TEN consensus books (630)
#      and cannot be named here. One alias turns the other nine on. Note it
#      was hidden by today's packet cut.
#   4. NHL GOALIE SAVES keeps its caveat and does NOT get a figure for the
#      second consecutive morning: /save/ matches NOTHING in the full
#      320-market icehockey_nhl listing today, as on 2026-09-30. The alias is
#      still one line and still correct; it is still not a morning to write
#      it, and the entry says so rather than reprinting the 2026-09-29
#      four-book number.
#   5. gather()'s MIN_ROWS=25 FLOOR and its 8-league cap in
#      run/coverage_audit.py, flagged 2026-09-20 (cap) and 2026-09-28
#      (floor), still unfixed. TODAY ADDS A THIRD AND SHARPER ASK: the
#      packet's 80-market per-sport cut. The floor and the cap hide stats;
#      the cut hides MARKETS, and it hid five consensus-backed ones in NFL
#      alone this morning. Raising it costs 0 credits -- /props/markets is
#      not in /v1/meta/credit-costs -- so the audit now fetches the full
#      listings itself every run and the packet's market lists are, as of
#      today, decorative for any league with more than 80 markets.
#   6. The basketball_nba per-row props_multi check, STILL OPEN and NOT
#      re-checked today. Its 2026-10-20 deadline stands.
#
# SOCCER, TENNIS and CS2 were in today's packet and hold at 0 of 11 consensus
# books, each with today's re-probe APPENDED rather than substituted. SOCCER
# is worth its line again and for a sharper reason than usual: soccer_other
# carries FIVE canonical player keys -- player_goals (2,371 snapshots),
# player_assists (1,907), player_shots (1,745), player_shots_on_target
# (1,432) and player_shots_on_goal (135) -- every one of which would clear
# the namespace test, against 5,985 board rows and 0.0 coverage. They are
# quoted by PRIZEPICKS AND UNDERDOG AND NOBODY ELSE. That is the largest
# single pile of rows in the packet sitting behind a pure rule 5 failure,
# and it is why SOCCER cannot be moved by any amount of alias work. The
# other twenty-three NO_BOOK_REFERENCE entries were not in the packet and are
# NOT restamped; the 8-league cap is why, and it is item 5 above.
#
# NO LEAGUE IN NEITHER PILE TODAY. "BAD" and "SPECIALS", left out of both
# piles on 2026-09-30, have no rows in today's packet.
# ---------------------------------------------------------------------------

# Keys are PrizePicks board league names. Leagues configured here activate
# automatically the moment (a) the board has rows for them and (b) The Odds
# API has upcoming events. NFL, NBA and NHL used to be described here as
# sitting "dormant until their seasons"; as of 2026-09-23 all three have board
# rows, NBA's dated a month out at 2026-10-20 and NHL's on a preseason slate,
# so the dormant case is now a historical note rather than a current state.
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
# The standard applied to each is the same three questions, in order: does the
# market survive normalize_market (or index_props never holds it), is it a
# two-sided over/under (or there is nothing to devig), and does any of the 11
# CONSENSUS_BOOKS quote it (novig is an exchange and sleeper, underdog and
# prizepicks are pick'em products, so none of the four is a reference). A
# league needs all three to leave this dict.
#
# Each reason carries the date of the packet it was derived from, and the date
# is not decorative -- a reason with an old date is a reason nobody has checked
# lately, and the tests fail a league whose reason has neither a date nor a
# consensus-book count. TENNIS, EPL, SOCCER, CS2 and UFC were re-derived from
# the 2026-09-06 packet. KBO, NPB, LoL, VAL and MLBLIVE were NOT: those leagues
# had no rows on the 2026-09-06 board, so they contributed no candidate sports
# to probe, and their reasons deliberately keep their older dates rather than
# being restamped with a date nothing was checked on.
#
# 2026-09-08 applies the same rule to a smaller packet. TENNIS, SOCCER and CS2
# were in it, and each carries today's re-probe APPENDED to its existing reason
# rather than replacing it: nothing changed, and the run of consecutive zeros is
# itself the finding. FIBA and DARTS are new entries, dated today. EPL and UFC
# dropped out of the packet -- no board rows, so no candidate sports, so nothing
# checked -- and they keep their 2026-09-06 text for exactly the reason KBO and
# the rest keep theirs.
#
# 2026-09-17 applies it to five: SOCCER, TENNIS, EPL, CS2 and PGA, each with
# today's re-probe appended rather than substituted. EPL is the one worth
# noting -- it had been out of the packet for three runs and kept its
# 2026-09-06 date throughout, exactly as this block requires, and it is dated
# today only because it came back with board rows and was actually checked.
# PGA is the day's most interesting non-change: golf_pga_championship went
# from one pinnacle moneyline to six player markets named almost exactly after
# the board's stats, and every one of them is prizepicks/underdog and
# non-normalising, so the league stays here. UFC, KBO, NPB, LOL, VAL, FIBA,
# DARTS, MLBLIVE and TT were not in today's packet and are NOT restamped.
#
# 2026-09-18 applies it to four: SOCCER, EPL, TENNIS and CS2, each with today's
# re-probe appended rather than substituted, and all four still at 0 of 11
# consensus books. PGA joins the not-restamped list this time -- it had board
# rows on 2026-09-17 and none today, so it keeps yesterday's date, which is the
# same rule that kept EPL's 2026-09-06 date through three packets.
#
# 2026-09-19 applies it to the same four, all still at 0 of 11, and adds a
# FIFTH ENTRY: LA LIGA. That one is the day's actual finding and the reason to
# read this block before the appends. LA LIGA posted 2,786 rows -- the fifth
# largest league on the board -- and was in NEITHER pile: not in LEAGUES, so
# nothing priced it, and not here, so nothing recorded why. It had been seen
# once before and only sideways, as a name-similarity artifact in the LOL
# candidate list ("LoL" vs "La Liga", see that entry), which is precisely how a
# league goes years without being probed on its own account. It is probed on
# its own account below and it is rule 8: the books are there and none of them
# quotes a player.
#
# 2026-09-20 applies it to FIVE -- SOCCER, LA LIGA, EPL, TENNIS and CS2, each
# with today's re-probe appended rather than substituted, all five still at 0
# of 11 -- and adds SEVEN entries at the bottom of this dict: EUROGOLF, RL,
# DOTA2, AFL, R6, BANANA BALL and HANDBALL. Read the block above them before
# the entries themselves, because the finding is about this dict rather than
# about any of the seven: LA LIGA was rescued yesterday only because it was
# big enough to appear in the packet, and gather() stops at eight leagues, so
# a small league in neither pile can never surface here at all. board_gaps()
# was run past that cap; thirteen leagues were in neither pile and these seven
# clear the audit's own 25-row bar. UFC, KBO, NPB, LOL, VAL, FIBA, DARTS,
# MLBLIVE, TT and PGA had no board rows today and are NOT restamped, which is
# the same rule that kept EPL's 2026-09-06 date through three packets.
# 2026-09-21 applies it to the same five as yesterday -- SOCCER, LA LIGA, EPL,
# TENNIS and CS2, each appended to rather than substituted, all five still at
# 0 of 11 -- and adds no entries. Two of the five moved, and both moved the
# wrong way, which is a finding even though the verdict is unchanged: EPL's
# soccer_epl and LA LIGA's soccer_spain_la_liga now list NO normalising player
# market at all, where each had two to four (sleeper- and novig-quoted) as
# recently as yesterday. Both keys still carry a moneyline on 6 and 24 books
# respectively. A league can get further from priceable while its reason stays
# word-for-word correct, and "0 of 11 consensus books" does not distinguish
# "the market is there and no book quotes it" from "the market is gone" -- the
# appended text says which, because that is the part that would tell an
# operator whether an alias could ever help.
#
# UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA, EUROGOLF, RL, DOTA2,
# AFL, R6, BANANA BALL and HANDBALL had no board rows today and are NOT
# restamped, which is the same rule that kept EPL's 2026-09-06 date through
# three packets.
#
# 2026-09-22 applies it to FOUR, not five: SOCCER, LA LIGA, TENNIS and CS2,
# each appended to rather than substituted, all four still at 0 of 11. EPL
# DROPS OUT of the restamped set -- it posted no board rows today, so no
# candidate sports were probed for it, so it keeps its 2026-09-21 date. That
# is the same rule that kept its 2026-09-06 date through three packets, and it
# is worth naming because EPL has now been restamped and un-restamped twice;
# a reader scanning dates should read "not checked today", not "checked and
# unchanged".
#
# The slot EPL vacated went to WNBA, which is in LEAGUES rather than here and
# so appears in no list on this block -- but it is the reason today's packet
# holds eight leagues with only four of them rejected. See WNBA_MAP.
#
# LA LIGA is the one entry that moved, and it moved by NOT moving: the ZERO
# PLAYER MARKETS state that was one packet old yesterday is now two packets
# old, on both its Spanish keys. Yesterday's note said a league can get
# further from priceable while its reason stays word-for-word correct; today
# says the same distinction matters in the other direction, because a state
# that repeats is a shape rather than a bad draw, and "0 of 11 consensus
# books" still would not have told an operator which of the two they had.
#
# One methodological note that belongs here rather than in an entry. SOCCER's
# two MLS bookings/corners keys returned HTTP 502 today. A transport failure
# is NOT a finding: it is not evidence of an empty market, and it must not be
# written down as one. Both are corner and card markets with no player to join
# to, so the verdict would not turn on them either way; the 502 is recorded in
# the entry as a 502.
#
# UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA, EUROGOLF, RL, DOTA2,
# AFL, R6, BANANA BALL, HANDBALL and now EPL had no board rows today and are
# NOT restamped.
#
# 2026-09-23 applies it to FOUR, and R6 is the one that moved between the
# lists: SOCCER, TENNIS, CS2 and R6 were all in today's packet and each carries
# today's re-probe APPENDED rather than substituted, all four still at 0 of 11.
# R6 had been on the not-restamped list every day since 2026-09-20 and is
# restamped today because it actually had board rows and was actually probed --
# and its append is the one worth reading, because the packet handed it TWO
# candidate sport keys that BOTH RETURNED ZERO MARKETS. Read from the packet
# alone that is a league with no market anywhere; probed at its real key it is
# a league with two prizepicks-only markets. Same verdict, different fact, and
# the difference is exactly the candidate-scorer hole flagged for the operator
# on 2026-09-20 and still unfixed in run/coverage_audit.py.
#
# LA LIGA and EPL DROP OUT of the restamped set -- neither posted a board row
# today, so no candidate sports were probed for either, so both keep their
# 2026-09-22 and 2026-09-21 dates. UFC, KBO, NPB, LOL, VAL, FIBA, DARTS,
# MLBLIVE, TT, PGA, EUROGOLF, RL, DOTA2, AFL, BANANA BALL and HANDBALL are not
# restamped for the same reason.
#
# ONE NEW ENTRY, NHLP, at the bottom of this dict, and it did not come from the
# packet either -- see the note above it and the NHL_MAP block. It is the third
# league this file has rescued from NEITHER PILE by running board_gaps() past
# gather()'s 8-league cap, after LA LIGA on 2026-09-19 and the seven of
# 2026-09-20. That cap is now the single most reliable source of unrecorded
# leagues in this project, which is an argument for fixing it rather than for
# going around it every morning.
#
# 2026-09-28 applies it to FOUR -- SOCCER, TENNIS, CS2 and LOL, each with
# today's re-probe APPENDED rather than substituted, all four still at 0 of 11
# -- and adds THREE entries at the bottom of this dict: NASCAR, PRES and
# BOXING. After them, EVERY NON-PERIOD LEAGUE ON THE BOARD IS IN EXACTLY ONE
# OF THE TWO PILES for the first time. What is left in neither is thirteen
# leagues that all end in 1H, 1Q, 2H, 4Q, 1P or SZN, which rule 7 settles and
# is_period_league() already skips.
#
# LOL is the one that moved between the lists, and it moved the way R6 did on
# 2026-09-23: it had been on the not-restamped list every day since
# 2026-09-10, eighteen packets, and is restamped today because it actually
# posted 252 board rows and was actually probed. Its append is worth reading
# for the same reason LA LIGA's was on 2026-09-21 -- the verdict is unchanged
# and the facts under it are not. The two normalising composites its
# 2026-09-10 reason rejected are GONE from esports_lol rather than merely
# unquoted, and the key returns zero events and three markets, one of which is
# a polymarket question about a Formula 1 driver. "0 of 11 consensus books"
# would not have told an operator which of those two states they had.
#
# One methodological note, and it is the 2026-09-22 HTTP-502 note in a new
# costume rather than a new rule. Every golf and motorsport key in the feed
# returned ZERO EVENTS today, and zero events yields zero markets
# mechanically. That is a TIMING fact, not a market fact: both new leagues'
# board rows are for contests that started on 2026-09-27 and had finished by
# the time this ran. Neither NASCAR's nor PRES's verdict rests on it. Both
# rest on the canonical namespace -- PARLAY_TO_ODDS_MARKET has no key for any
# motorsport or golf stat -- which is date-independent and would still block
# them on a race morning with every book quoting.
#
# EPL, LA LIGA, UFC, KBO, NPB, VAL, FIBA, DARTS, MLBLIVE, TT, PGA, EUROGOLF,
# RL, DOTA2, AFL, R6, BANANA BALL, HANDBALL and NHLP had no board rows today
# and are NOT restamped, which is the same rule that kept EPL's 2026-09-06
# date through three packets.
#
# 2026-09-29 applies it to THREE -- SOCCER, TENNIS and CS2, each with today's
# re-probe APPENDED rather than substituted, all three still at 0 of 11 -- and
# adds no entries, because there are none left to add. The 2026-09-28 note
# that every non-period league on the board is in exactly one of the two piles
# still holds: board_gaps() was run past gather()'s cap again today and the
# leagues in neither pile are twelve whose names end in 1H, 1Q, 2H, 4Q, 1P or
# SZN, which rule 7 settles and is_period_league() already skips, plus a
# two-row league literally named "BAD".
#
# CS2 is the one that moved, and it moved sideways in a way worth the ink
# because it is the third time this dict has had to distinguish a CHANGED
# FACT from a changed verdict. Its player_shots_on_goal collision -- the NHL
# key worn by a pick'em product, canonical enough to pass a namespace test --
# has been labelled "Headshots on Maps 1+2" in every packet since 2026-09-08
# and is labelled "Headshots on Map 1" today. Same trap, same book, different
# period. A reader diffing the entry would see the label move and must not
# read that as the league moving.
#
# EPL, LA LIGA, UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA,
# EUROGOLF, RL, DOTA2, AFL, R6, BANANA BALL, HANDBALL, NHLP, NASCAR, PRES and
# BOXING had no board rows today and are NOT restamped -- twenty-three of the
# twenty-six entries, which is the highest that count has ever been and is a
# fact about the BOARD (a Monday in late September carries football, baseball
# and not much else) rather than about this dict.
#
# 2026-10-03 applies it to THREE -- SOCCER, TENNIS and CS2, each with today's
# re-probe APPENDED rather than substituted, all three still at 0 of 11 -- and
# adds THREE entries at the bottom of this dict: CFL, F1 and SPECIALS. The
# 2026-09-28/-29 claim that every non-period league on the board sits in
# exactly one of the two piles WAS FALSE THIS MORNING, and that is the day's
# first finding. board_gaps() past gather()'s 8-league cap returned three
# non-period leagues in neither pile -- CFL (22 rows), F1 (30) and SPECIALS
# (4) -- none of which had rows on 2026-09-29 and none of which the packet
# could ever have shown, because the cap admits eight leagues and all three
# sit below MIN_ROWS besides. "Every league is recorded" is a statement with a
# one-day shelf life, the same shelf life 2026-09-30 found on an absence claim;
# it has to be re-established each morning by running board_gaps(), not
# inherited from the sentence that said it yesterday.
#
# THE SECOND FINDING IS THE ONE THAT DECIDES TODAY'S ZERO, and it is about the
# maps rather than this dict. Every configured sport's FULL market listing was
# re-fetched (not read off the packet, whose cut hid 827 of 917 NFL markets
# this morning) and reduced to the canonical keys normalize_market() emits:
#
#     league  markets in full listing   canonical keys   of those, with
#                                        reachable      >=2 consensus books
#     NFL                 917               13                 7
#     CFB                 150               10                 4
#     NHL                 400                8                 4
#     MLB                 353               18               16
#     WNBA                140                8                 8
#     NBA                 328                9                 1
#
# EVERY ONE of those is already mapped. There is no canonical key, in any
# configured league, carried by two consensus books and not already in a map --
# so there was nothing honest to add today, and the shortfall is not in this
# file. It is one layer down: the 47 names in _CANONICAL_MARKETS, plus the
# aliases that reach them, are the whole ceiling, and NFL alone has fourteen
# two-sided player totals on 2-10 consensus books that no value written here
# can reach. Five of them are feed spellings of keys that ARE canonical and ARE
# mapped -- player_rushing_attempts (9 books), player_interceptions (9),
# player_passing_tds (9), player_passing_attempts (8) and
# player_rushing_receiving_yards (10) -- which is the "configured and reaches
# nothing" shape this file has recorded since 2026-09-08, now measured across
# the full listing instead of the packet. The operator ask is unchanged and
# better evidenced: those five are one PARLAY_TO_ODDS_MARKET line each in
# shared/feeds/parlayapi.py, a file this job may not edit.
#
# CFB's player_passing_tds is the same gap in a second league and is worth
# naming separately, because rule 4 is what makes it a second entry rather than
# the same one: americanfootball_ncaaf quotes it on FIVE consensus books
# (bet365, caesars, fanduel, hardrock, parx) while the two spellings that DO
# normalise to player_pass_tds there are sleeper's and prizepicks/underdog's,
# 0 of 11. So "pass tds" is mapped in CFB, counted as covered, and reaches
# nothing a devig can use -- coverage reported above what is priceable, which
# is the one direction this file's numbers must never drift.
#
# EPL, LA LIGA, UFC, KBO, NPB, LOL, VAL, FIBA, DARTS, MLBLIVE, TT, PGA,
# EUROGOLF, RL, DOTA2, AFL, R6, BANANA BALL, HANDBALL, NHLP, NASCAR, PRES and
# BOXING had no board rows today and are NOT restamped.
#
# 2026-10-12 coverage audit. Board 58,580 rows, 14,903 mapped. One league new
# to the packet, NBAP (220 rows: Points 73, Pts+Rebs+Asts 57, 3-PT Made 36,
# Assists 27, Rebounds 27), added at the bottom of this dict. The other seven
# -- SOCCER, LA LIGA, EPL, TENNIS, CS2, LOL, UFC -- were re-read off the packet
# and are unchanged: no normalising player market on any consensus book. Their
# reasons are not restamped this time; nothing about them moved.
#
# NBAP IS NBA PRESEASON, and it is the NHLP case one sport over: the feed has
# no preseason key, basketball_nba is the only candidate, and that key DOES
# carry these games -- its /scores listed Mavericks@Rockets, Magic@Cavaliers,
# Bucks@Hornets and Bulls@Nuggets completed on 2026-10-11, the exact NBAP
# slate. So the event exists, and the stats are already canonical in
# WNBA_MAP. Configuring NBAP against it would have taken one line.
#
# THE 2026-09-23 OPERATOR CHECK WAS RUN TODAY, because configuring NBAP would
# have taken these keys live a week before its 2026-10-20 deadline: /props
# (3 credits per book) narrowed to player_points, player_rebounds and
# player_assists on basketball_nba's two consensus books. Result:
#   * fanduel, 18 rows: EVERY ONE one-sided -- line 0.0, an over price, no
#     under ("Cade Cunningham player_points -10000"). These are the "To
#     Record N+" milestones flagged above WNBA_MAP. Rule 2; quotes.py already
#     returns no probability for them.
#   * bovada, 212 rows, all player_points: 107 range/odd-even rows with no
#     line, and 97 two-sided rows whose `player` is the MATCHUP STRING
#     ("Boston Celtics @ Detroit Pistons", line 21.5) -- game-level markets
#     wearing the canonical player key. Zero rows name a player.
#   * every row from both books is dated 2026-10-20 to -22. NOT ONE IS A
#     PRESEASON GAME.
# So basketball_nba has no two-sided player line on any consensus book
# today. That settles NBAP. It does not unmap NBA: its rows are dated
# 2026-10-20, and the NHL precedent (2026-09-23 -> -29) is that the prop menu
# arrives with the season, and unmapping now would cost every NBA row then.
# But the check is NOT closed for opening night, because what it found
# today is only the preseason menu.
#
# TWO OPERATOR ITEMS, both in shared/feeds/parlayapi.py:
#   1. _usable() lets the bovada matchup rows through -- " @ " is not in
#      _JUNK_NAME_MARKERS -- and index_props() files them under player keys
#      like ("boston pistons", "player_points"). They match no real player
#      today, but they are game totals sitting in a player index next to
#      best_match()'s fuzzy fallback.
#   2. basketball_nba's /events listed twelve "games" at four-minute spacing
#      on the morning of 2026-10-12 (Knicks@Celtics 12:35Z, Nuggets@Mavericks
#      12:39Z, ... Thunder in three of them inside 32 minutes). Those are not
#      real fixtures. Probably a simulated league filed under the NBA key.
#      Neither book returned props for them today. If one ever does,
#      match_board() joins on (player, market) with no event check, so a
#      simulated LeBron line would price the real one.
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
    # Re-probed again 2026-09-06 across all six tennis keys. Verdict unchanged
    # and the menu is the same shape: tennis/tennis_other carry games_won
    # (2,613), games_played (1,978), 1st_set_games_won (697), aces (516),
    # breakpts_won (413), tiebreakers_played (399), total_games_won, double
    # faults and sets_won -- not one of them normalises, and the books are
    # sleeper, underdog, novig and prizepicks itself, 0 of 11 consensus.
    #
    # ONE THING IS NEW and it is the near miss worth recording: tennis_other's
    # `player_total_games` ("Total Games", 94 snapshots) is now quoted by
    # CAESARS as well as prizepicks -- the first consensus book ever to appear
    # on a tennis player key. It changes nothing today, because
    # player_total_games does not normalise, so index_props drops the row
    # before any map is read. If an alias were ever added it would still need
    # answering whether the board's 149 "Total Games" rows mean the player's
    # games or the match's, which is the same match-total objection as below.
    # Recorded so the next probe sees a trend line rather than a fresh zero.
    "TENNIS": "re-probed 2026-09-06: tennis/tennis_other carry nine player "
              "markets (games_won, games_played, 1st_set_games_won, aces, "
              "breakpts_won, tiebreakers_played, total_games, total_games_won, "
              "double_faults, sets_won) and none of them normalises, so "
              "index_props drops them all; 0 of 11 consensus books quote any "
              "of them -- only sleeper, underdog, novig and prizepicks itself, "
              "all excluded, the one exception being caesars on "
              "player_total_games at 94 snapshots, which does not normalise "
              "either; tennis_atp/tennis_wta/tennis_atp_us_open list 4-7 "
              "game-level markets each and no player prop; the one canonical "
              "key under any tennis key is table_tennis player_points, which "
              "is both a different sport and an Odd/Even parity market rather "
              "than an over/under; and much of the board is set-level (1st Set "
              "Total Games), a period prop either way"
              "; re-probed 2026-09-08 and unchanged -- tennis/tennis_other "
              "carry the same 14 player markets, not one normalises, and the "
              "books are sleeper, underdog, novig and prizepicks, 0 of 11 "
              "consensus; the caesars near miss on player_total_games is still "
              "there and still non-normalising (104 snapshots, up from 94), so "
              "it is a trend line rather than a change"
              "; re-probed 2026-09-10 and unchanged -- tennis/tennis_other's "
              "nine player markets are still sleeper/underdog/prizepicks only, "
              "none normalises, 0 of 11 consensus; table_tennis's player_points "
              "(the Odd/Even parity trap) is now on bovada -- a consensus book, "
              "for the first time -- but it is still an Odd/Even market, not an "
              "over/under, so rule 2 rejects it on shape regardless of the "
              "book; the caesars player_total_games near miss did not reappear "
              "in today's packet"
              "; re-probed 2026-09-16 and unchanged -- tennis/tennis_other's "
              "player markets (games_won, games_played, sets_won, aces, "
              "double_faults and the 1st-set variants) are sleeper/underdog "
              "only and none normalises; the one canonical key there, "
              "player_points, is underdog's 'Points Won' at 24 snapshots, "
              "circular and not a board stat; novig's player_total/"
              "player_spread are match lines; tennis's moneyline/spreads/"
              "totals are on 4 consensus books but are match-level with no "
              "player to join to; still 0 of 11 consensus on any player "
              "market; re-probed 2026-09-17 and unchanged for the fifth "
              "consecutive packet -- tennis's player menu (games_won 1,314 "
              "snapshots, games_played 710, breakpts_won 460, aces 205, "
              "double_faults 162, total_games_won 96) is sleeper, underdog "
              "and prizepicks only and not one entry normalises; tennis_atp "
              "and tennis_wta list only match-level moneyline, spreads, "
              "totals and set handicaps, pinnacle-heavy and with no player "
              "to join to; table_tennis's player_points is still bovada's "
              "Odd/Even parity market, rejected on shape rather than book; "
              "0 of 11 consensus books on any tennis player market"
              "; re-probed 2026-09-18 and unchanged for the sixth "
              "consecutive packet -- tennis/tennis_other's player menu "
              "(games_won 1,328 snapshots, games_played 1,161, breakpts_won "
              "715, 1st_set_games_won 420, sets_won 317, double_faults 227, "
              "aces 213) is sleeper, underdog and prizepicks only and not one "
              "entry normalises; the single canonical key under any tennis "
              "sport key is underdog's player_points, and today its label is "
              "'Breakpoints Won' (322 snapshots) -- a near-perfect name match "
              "for the board's 39 Break Points Won rows, sitting on a pick'em "
              "product, which is rule 1 and rule 5 in one row; tennis's "
              "moneyline, spreads and totals are on 4 consensus books but are "
              "match-level with no player to join to, and table_tennis's "
              "player_points is still bovada's Odd/Even parity market, "
              "rejected on shape; 0 of 11 consensus books on any tennis "
              "player market"
              "; re-probed 2026-09-19 and unchanged -- tennis and "
              "tennis_other carry twenty-one and eighteen player markets "
              "(games_won 654 snapshots, games_played 433, tiebreakers_played "
              "302, sets_won 246, breakpts_won 192, sets_played 164, aces "
              "124, double_faults 127 and the 1st-set variants) and not one "
              "of them normalises, so index_props drops every row before any "
              "map is read; the books are sleeper, underdog, prizepicks and "
              "novig throughout, 0 of 11 consensus; the one canonical key "
              "under any tennis key is underdog's player_points labelled "
              "'Breakpoints Won' (258 snapshots), which is the wrong stat "
              "wearing basketball's key on a circular pick'em product; "
              "tennis_atp and tennis_utr have no player market at all and "
              "tennis_wta's three are novig's spread/moneyline/total; "
              "table_tennis is the only tennis-adjacent key with a consensus "
              "book and it is bovada alone across all 66 of its player "
              "markets, whose one normalising entry is still the "
              "player_points Odd/Even parity trap (318 snapshots) that rule 2 "
              "rejects on shape regardless of the book -- and table tennis is "
              "a different sport from the board's rows in any case; 1st Set "
              "Total Games (51 rows) and 1st Set Total Games Won (51) would "
              "fail rule 7 as set-level props even if a market existed"
              "; re-probed 2026-09-20 and unchanged for the eighth "
              "consecutive packet -- tennis and tennis_other carry the same "
              "player menu (games_won 3,238 snapshots, games_played 3,112, "
              "1st_set_games_won 2,166, sets_won 870, sets_played 607, "
              "1st_set_games_played 530, tiebreakers_played 297, "
              "double_faults 205, total_games_won 115) and not one entry "
              "normalises, so index_props drops every row before any map is "
              "read; the books are sleeper, underdog, prizepicks and novig "
              "throughout, 0 of 11 consensus; the only canonical key under "
              "any tennis sport key is tennis_other's player_points, "
              "underdog's 'Points Won' at 174 snapshots -- circular, and not "
              "a board stat; tennis_atp lists 7 match-level markets and "
              "tennis_wta 13 (novig's MONEY/SPREAD/TOTAL plus pinnacle set "
              "handicaps), none with a player to join to; table_tennis is "
              "again the only tennis-adjacent key with a consensus book and "
              "it is bovada alone across all 94 of its markets, whose one "
              "normalising entry is still the player_points Odd/Even parity "
              "trap (299 snapshots, with the non-normalising "
              "player_odd/even_total_points at 506 beside it), rejected on "
              "shape under rule 2 regardless of the book and a different "
              "sport besides"
              "; re-probed 2026-09-21 and unchanged for the ninth consecutive "
              "packet -- tennis/tennis_other's player menu (1st_set_games_won "
              "2,906 snapshots, games_played 1,918, sets_won 1,890, games_won "
              "1,197, tiebreakers_played 1,117, 1st_set_games_played 855, "
              "sets_played 722, double_faults 553, aces 351, 1st_set_aces "
              "198) is sleeper, underdog and prizepicks only and not one "
              "entry normalises, so index_props drops all of it before any "
              "map is read; the six board stats prizepicks quotes back at "
              "itself (total_games_won 207, total_games 144, total_tie_breaks "
              "22, total_sets 21, fantasy_points 6, break_points_won 3) are "
              "the board priced against the board; tennis's one canonical key "
              "is underdog's player_points 'Points Won' at 228 snapshots, "
              "circular and not a board stat; tennis_atp's nine and "
              "tennis_wta's fourteen markets are match-level moneyline, "
              "spreads, totals and set handicaps with no player to join to, "
              "and tennis's own moneyline sits on 6 consensus books while "
              "quoting no player; table_tennis's player_points is still "
              "bovada's Odd/Even parity market (851 snapshots, with the "
              "non-normalising odd/even_total_points at 678 and "
              "player_odd/even_total_points at 453 beside it), rejected on "
              "shape under rule 2 whatever the book; 0 of 11 consensus books "
              "on any tennis player market for the ninth time"
              "; re-probed 2026-09-22 and unchanged for the tenth consecutive "
              "packet, with the board's own ten stats now visible in the "
              "listing and every one of them unreachable: tennis and "
              "tennis_other carry 20 and 17 player markets, of which exactly "
              "one normalises in each (underdog's player_points 'Points Won', "
              "228 and 164 snapshots -- circular, and not a board stat); "
              "underdog and sleeper hold the volume (1st_set_games_won 2,906, "
              "games_played 1,918, sets_won 1,890, games_won 1,197, "
              "tiebreakers_played 1,117) and prizepicks quotes the rest back "
              "at the board (total_games_won 207, total_games 144, "
              "total_tie_breaks 22, total_sets 21, fantasy_points 6, "
              "break_points_won 3), so 0 of 11 consensus books across all 37; "
              "tennis_atp and tennis_wta list 14 markets each whose only "
              "player-prefixed entries are novig's MONEY/SPREAD/TOTAL, "
              "tennis_utr returns 0; table_tennis remains the only "
              "tennis-adjacent key with a consensus book and it is bovada "
              "alone across all 97, its single normalising entry still the "
              "player_points Odd/Even parity trap (641 snapshots) -- not an "
              "over/under at all under rule 2, and a different sport besides"
              "; re-probed 2026-09-23 and unchanged -- tennis and "
              "tennis_other carry the same player menu (games_won 2,958/2,985 "
              "snapshots, 1st_set_games_won 2,133, games_played 1,818, "
              "sets_won 1,293, tiebreakers_played 994, sets_played 682, aces "
              "358, breakpts_won 169, total_games 124, double_faults 60), not "
              "one of them normalises, and 0 of 11 consensus books quote any "
              "of them; the only canonical key under either is player_points "
              "labelled 'Breakpoints Won' (537 snapshots) and it too is on no "
              "consensus book; tennis_atp and tennis_wta DO reach 5-6 "
              "consensus books today, on moneyline, spreads, totals and set "
              "handicap -- every one match-level, with no player to join to, "
              "which is the distinction this entry has drawn since "
              "2026-09-06; tennis_utr returns 0 markets; table_tennis's 116 "
              "markets are bovada alone and its player_points is still the "
              "Odd/Even parity trap (730 snapshots), rejected on shape under "
              "rule 2 rather than on the book"
              "; re-probed 2026-09-28 and unchanged for the umpteenth "
              "consecutive packet -- tennis has 197 events and 23 markets, and "
              "its whole player menu (1st_set_games_won 3,347 snapshots, "
              "games_played 1,809, sets_won 1,805, tiebreakers_played 1,227, "
              "games_won 1,145, 1st_set_games_played 936, sets_played 863, "
              "aces 206) is sleeper, underdog and prizepicks, none of it "
              "normalising; tennis_atp (133 events) and tennis_wta (95) list "
              "ONLY match-level moneyline, spreads, totals and set handicaps, "
              "which do reach 5 consensus books and have no player to join "
              "to; tennis_utr's single market is a moneyline; the one "
              "canonical key anywhere in tennis is still player_points, "
              "underdog's 'Breakpoints Won' at 168 snapshots -- a name "
              "collision with basketball's points key, the CS2 "
              "player_shots_on_goal trap in another sport -- and "
              "table_tennis's 113 markets are bovada alone with the same "
              "Odd/Even player_points parity trap at 732; 0 of 11 consensus "
              "books on any tennis player market"
              "; re-probed 2026-09-29 and unchanged -- tennis and "
              "tennis_other carry 15 player markets each and the books are "
              "sleeper, underdog and prizepicks throughout (games_won 3,874 "
              "snapshots, games_played 3,675, 1st_set_games_won 3,358, "
              "sets_won 2,054, tiebreakers_played 1,145, "
              "1st_set_games_played 1,086, sets_played 1,038, aces 831, "
              "breakpts_won 426), not one of them normalising; the one "
              "canonical key is STILL underdog's player_points labelled "
              "'Breakpoints Won' (273 snapshots), the wrong stat wearing "
              "basketball's key on a circular product; tennis_atp's 9, "
              "tennis_wta's 8 and tennis_utr's 1 are match-level moneyline, "
              "spreads, totals and set handicaps on real books with no "
              "player to join to; table_tennis's 118 markets are bovada and "
              "betway_mz alone and its one normalising entry is the "
              "player_points Odd/Even parity trap at 766, which rule 2 "
              "rejects on shape whatever the book and which is a different "
              "sport besides; of the board's 7 stats and 1,275 rows, 1st Set "
              "Total Games (219) and 1st Set Total Games Won (58) are "
              "set-level and would fail rule 7 even if a market existed; 0 "
              "of 11 consensus books on any tennis player market"
              "; re-probed 2026-09-30 and unchanged for the eighth "
              "consecutive packet -- tennis lists 26 markets and "
              "tennis_other 20, with SEVENTEEN player markets each and the "
              "two menus identical, sleeper, underdog and prizepicks "
              "throughout (games_won 7,109 snapshots, games_played 4,210, "
              "1st_set_games_won 2,633, sets_won 1,557, tiebreakers_played "
              "855, aces 822, sets_played 735, 1st_set_games_played 660, "
              "breakpts_won 520, total_games 200, double_faults 109, "
              "total_games_won 102) and exactly one of the seventeen "
              "normalises; that single canonical key is "
              "STILL underdog's player_points labelled 'Breakpoints Won' at "
              "299 snapshots -- the wrong stat wearing basketball's key on a "
              "circular product, the same near miss for the fifth packet "
              "running; THE BOOKS ARE PLAINLY THERE AND QUOTE NO PLAYER, "
              "which is this league's whole finding restated -- tennis's "
              "moneyline is on SIX consensus books at 11,885 snapshots and "
              "its spreads and totals on six each, with no player to join "
              "to; table_tennis's 130 markets are bovada alone and its one "
              "normalising entry is the player_points Odd/Even parity trap "
              "at 1,941, rule 2 on shape whatever the book and a different "
              "sport besides; of the board's 9 stats and 1,640 rows, 1st Set "
              "Total Games (254) and 1st Set Total Games Won (98) are "
              "set-level and fail rule 7 before books are reached; 0 of 11 "
              "consensus books on any tennis player market; re-probed "
              "2026-10-01 from the FULL listings and unchanged -- tennis's "
              "28 markets yield exactly one normalising player key, "
              "player_points, underdog alone at 660 snapshots and circular; "
              "table_tennis's 100 markets still reduce to bovada's "
              "player_points Odd/Even parity trap (529 snapshots), rule 2 on "
              "shape whatever the book and a different sport besides; of the "
              "board's 9 stats and 1,717 rows, 1st Set Total Games (213) and "
              "1st Set Total Games Won (99) are set-level and fail rule 7 "
              "before books are reached; 0 of 11 consensus books on any "
              "tennis player market; re-probed 2026-10-03 and unchanged -- "
              "tennis's player menu (games_won 664 snapshots, games_played "
              "540, aces 296, breakpts_won 263, 1st_set_games_won 246, "
              "sets_won 150, total_games 110) is sleeper, underdog and "
              "prizepicks only and not one entry normalises, so this league "
              "fails the namespace test and the book test independently; "
              "tennis_atp (9 markets) and tennis_wta (7) carry no player "
              "market at all; table_tennis is the one that moved and it "
              "moved toward the trap rather than away from it -- BOVADA, a "
              "consensus book, now quotes all 52 of its player markets "
              "single-handed, including the canonical player_points (104 "
              "snapshots) and player_odd/even_total_points (204), so a "
              "reader skimming for 'canonical key on a consensus book' would "
              "find one here and it is still wrong three times over: table "
              "tennis is a DIFFERENT SPORT from the board's tennis rows "
              "(rule 4), one book is not a consensus (rule 5), and the "
              "parity market is not an over/under (rule 2); of the board's "
              "10 stats and 1,516 rows, 1st Set Total Games (156) and 1st "
              "Set Total Games Won (65) are set-level and fail rule 7 before "
              "books are reached; 0 of 11 consensus books on any tennis "
              "player market; re-probed 2026-10-15 from complete listings "
              "and unchanged -- tennis/tennis_other's 17 player markets are "
              "sleeper, underdog and prizepicks only, none normalises except "
              "underdog's player_points 'Breakpoints Won' (250 snapshots, "
              "circular); tennis_atp, tennis_wta and tennis_utr are "
              "match-level only; table_tennis is still bovada alone with the "
              "player_points Odd/Even parity trap (637); 0 of 11 consensus "
              "books on any tennis player market",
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
    #
    # Held a third time 2026-09-06. soccer_epl's four normalising markets are
    # unchanged in shape and smaller in volume (player_shots_on_target 1,009;
    # player_shots 742; player_goals 123; player_assists 110) and carried by
    # exactly novig and sleeper, nobody else. Fifth consecutive probe at zero
    # consensus books. The esports keys reachable from EPL's candidate list --
    # esports and esports_lol -- add only underdog "on Maps 1+2" props,
    # including the player_shots_on_goal headshots collision described in the
    # CS2 entry; they are a fixture-name collision, not football.
    "EPL": "soccer_epl lists props, but only from novig (exchange, not in "
           "CONSENSUS_BOOKS) and sleeper (DFS flat payout, excluded); no "
           "consensus book quotes one -- re-confirmed 2026-09-06, still 0 of "
           "11 consensus books on all four normalising markets, the fifth "
           "consecutive probe at zero"
           "; back in the packet and re-probed 2026-09-17 after three packets "
           "with no board rows, and the verdict is the one it left with: "
           "soccer_epl's four normalising markets (player_shots_on_target "
           "1,072 snapshots, player_goals 561, player_shots 336, "
           "player_assists 328) are novig and sleeper only, 0 of 11 consensus "
           "books; the esports keys in the candidate list (esports, "
           "esports_lol) still add only underdog Maps 1+2 props including the "
           "player_shots_on_goal headshots collision described in the CS2 "
           "entry, and esports_dota_2_epl_masters remains a name collision on "
           "'EPL' rather than football"
           "; re-probed 2026-09-18 and unchanged -- soccer_epl's four "
           "normalising markets (shots on target 1,712 snapshots, shots 928, "
           "goals 822, assists 765) are novig and sleeper only, while the "
           "SAME sport key's moneyline sits on 7 consensus books, which is "
           "this league's whole problem in one line: real books are present "
           "and none of them quotes a player prop; 0 of 11 consensus for the "
           "second consecutive packet, and the esports keys in the candidate "
           "list still contribute only underdog Maps 1+2+3 composites and the "
           "player_shots_on_goal headshots collision"
           "; re-probed 2026-09-19 and unchanged -- soccer_epl's four "
           "normalising markets (shots on target 2,503 snapshots, shots "
           "1,270, goals 560, assists 346) are novig and sleeper only, 0 of "
           "11 consensus books for the third consecutive packet, while the "
           "same sport key's game lines stay well covered; the board's two "
           "largest EPL stats are Shots (769 rows) and Shots On Target (529), "
           "so the gap is entirely the book list and not the market menu; "
           "Tackles (261) and Fouls (253) have only prizepicks' and novig's "
           "non-normalising keys, Goalie Saves (65) only novig's and "
           "sleeper's player_saves at 288 snapshots which does not normalise "
           "either, and Passes Attempted (45) is sleeper's "
           "player_passes_attempted at 282, also non-normalising; the esports "
           "keys in the candidate list still contribute only underdog Maps "
           "1+2+3 composites and the player_shots_on_goal headshots collision"
           "; re-probed 2026-09-20 and unchanged -- soccer_epl's four "
           "normalising markets (shots on target 2,394 snapshots, shots "
           "1,314, goals 307, assists 150) are novig and sleeper only, 0 of "
           "11 consensus books for the fourth consecutive packet, while the "
           "same key's 144-market listing puts real books behind the game "
           "lines; the board's two largest EPL stats are still Shots (1,170 "
           "rows) and Shots On Target (788), so the gap remains the book list "
           "rather than the market menu; Goal + Assist (504) has only novig's "
           "player_goals_assists at 170 snapshots, a two-stat composite that "
           "does not normalise, and Goalie Saves (116) has nothing but "
           "sleeper's goals_against family; esports and esports_lol still "
           "contribute only underdog Maps 1+2+3 composites and the "
           "player_shots_on_goal headshots collision"
           "; re-probed 2026-09-21 and it has got WORSE rather than merely "
           "stayed at zero, which is worth stating precisely -- soccer_epl "
           "returns thirteen markets today and NOT ONE is a normalising "
           "player prop: the four that used to be there (shots_on_target, "
           "shots, goals, assists) are gone and sleeper with them, leaving "
           "novig's player_total (10 snapshots) and player_spread (4), which "
           "are MATCH lines wearing a player_ prefix and have no player to "
           "join to; the same key's moneyline is on 1,325 snapshots across 6 "
           "consensus books, so the books are present and none of them prices "
           "an EPL player, which is this entry's standing finding in its "
           "purest form; the esports keys reachable from the candidate list "
           "still contribute only underdog/sleeper Maps 1+2 kills and "
           "headshots plus the player_shots_on_goal collision (375 snapshots) "
           "and underdog's player_points 'Fantasy Points in Games 1+2' (676), "
           "all of it Counter-Strike reached by a fixture-name collision; 0 "
           "of 11 consensus books",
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
    #
    # Re-probed 2026-09-06 across all six candidate keys; verdict unchanged.
    # soccer_other remains the closest miss on the whole board -- player_goals
    # at 11,309 snapshots against 2,475 board rows -- and it still fails on the
    # books alone: novig, prizepicks and underdog, 0 of 11 consensus. The MLS
    # key is the clearest illustration of why volume is not coverage: 276
    # markets, and every one of them game-level (moneyline, correct score,
    # btts, half-time/full-time, per-club goal totals). A per-club "Atlanta
    # United Goals" total is a TEAM market, not a player's, so it has nothing
    # for match_board to join a board row to. soccer_fai_cup and the two USA
    # national-league keys carry 3-8 game-level markets between them, and the
    # NWSL key returns nothing at all.
    #
    # The seven soccer stats this league posts that SOCCER_MAP had no entry for
    # are now explicit Nones there, with per-stat reasons -- see SOCCER_MAP.
    "SOCCER": "board league is a catch-all across competitions, so it maps to "
              "no single sport key; would need per-game league resolution. The "
              "sport keys add nothing anyway -- soccer_other/soccer_epl are "
              "novig, sleeper, underdog and prizepicks only (0 of 11 consensus "
              "books, re-confirmed 2026-09-06), soccer_usa_mls lists 276 "
              "markets and every one is game-level or per-club rather than "
              "per-player, and fai_cup/nwsl/the two usa national-league keys "
              "carry no normalising player market at all"
              "; re-probed 2026-09-08 and unchanged -- soccer_other's five "
              "normalising markets (goals 10,807 snapshots, shots on target "
              "5,544, shots 4,666, assists 2,246, the shots_on_goal collision "
              "24) are quoted by novig, prizepicks and underdog only, still 0 "
              "of 11 consensus books; soccer_epl now returns no normalising "
              "player market at all, and soccer_ligue_1's ten player markets "
              "are tenbet-only one-sided specials (hat-trick, to score and "
              "win) with nothing to devig"
              "; re-probed 2026-09-10 and unchanged -- soccer_other's goals "
              "(17,074 snapshots), shots on target (2,973), assists (2,191) "
              "and shots (481) are quoted by novig, prizepicks and underdog "
              "only; soccer_epl's shots on target (2,454) and shots (1,541) "
              "add sleeper to that list, still 0 of 11 consensus; "
              "soccer_ligue_1 and soccer_usa_mls remain tenbet-only game "
              "specials, still 0 of 11 consensus books on anything"
              "; re-probed 2026-09-16 and unchanged -- soccer_other's goals "
              "(11,531 snapshots), shots on target (2,060) and assists (1,887) "
              "are novig and underdog only, soccer_epl's three are novig only, "
              "0 of 11 consensus; soccer_usa_mls's consensus-book markets are "
              "moneyline and the like, and its player markets are tenbet "
              "one-sided specials (hat-trick, score-and-draw); Tackles (2,404 "
              "rows) has no candidate market anywhere, and Fouls (744) has "
              "only novig's player_fouls (1,091 snapshots), an exchange that "
              "does not normalise"
              "; re-probed 2026-09-17 and unchanged -- soccer_other's five "
              "normalising markets (goals 15,794 snapshots, shots on target "
              "4,667, assists 2,894, shots 2,191 and the shots_on_goal "
              "collision at 52) are quoted by novig, prizepicks and underdog "
              "and nobody else, and soccer_epl's four are novig and sleeper "
              "only, so 0 of 11 consensus books for the sixth consecutive "
              "packet; soccer_usa_mls's 115 markets put 28 books behind "
              "moneyline and none behind a player; Tackles (1,475 rows) and "
              "Goal + Assist (990, a two-stat composite no book quotes as one "
              "market) still have no candidate market of any shape"
              "; re-probed 2026-09-18 and unchanged for the seventh "
              "consecutive packet -- soccer_other's five normalising markets "
              "(goals 8,253 snapshots, shots on target 7,937, assists 7,119, "
              "the shots_on_goal 'Shots Attempted' collision 2,853 and shots "
              "791) are novig, prizepicks and underdog only, and soccer_epl's "
              "four are novig and sleeper only, so 0 of 11 consensus books; "
              "Tackles (875 rows) has only prizepicks' player_tackles at 278 "
              "snapshots and Fouls (560) only novig's and prizepicks' "
              "player_fouls at 1,262, neither of which normalises; Goal + "
              "Assist (938) is still the two-stat composite no book quotes as "
              "one market, and Passes Attempted (58) and Outfield Fantasy "
              "Score (38) are prizepicks-only at 47 and 31 snapshots"
              "; re-probed 2026-09-19 and unchanged for the eighth "
              "consecutive packet -- soccer_other's five normalising markets "
              "(shots on target 11,554 snapshots, goals 10,455, assists "
              "8,524, the shots_on_goal 'Shots Attempted' collision 3,956 and "
              "shots 3,418) are novig, prizepicks and underdog only, and "
              "soccer_epl's four are novig and sleeper only, so 0 of 11 "
              "consensus books; soccer_usa_mls has shrunk to two player "
              "markets, both tenbet one-sided specials (to score anytime, to "
              "score 2+ goals) at 81 snapshots each, and soccer_ligue_1's "
              "fourteen are the same tenbet yes/no catalogue (hat-trick, "
              "score-and-win, score-and-lose, to receive a card); Tackles "
              "(261 rows) has only prizepicks' player_tackles at 1,106 "
              "snapshots and Fouls (253) only novig's and prizepicks' "
              "player_fouls at 1,370, neither of which normalises, and Goal + "
              "Assist (331) is still the two-stat composite no book quotes as "
              "one market"
              "; re-probed 2026-09-20 and unchanged for the ninth "
              "consecutive packet -- soccer_other's five normalising markets "
              "(shots on target 5,645 snapshots, goals 4,803, assists 3,866, "
              "shots 1,859 and the shots_on_goal 'Shots Attempted' collision "
              "1,762) are novig, prizepicks and underdog only, and "
              "soccer_epl's four are novig and sleeper only, so 0 of 11 "
              "consensus books; soccer_usa_mls's 94 markets are tenbet "
              "one-sided specials throughout (hat-trick, score-and-win, "
              "score-and-draw, score in both halves, all at 39 snapshots), "
              "which fail rule 2 on shape before the book question; "
              "soccer_ligue_1 and the two USA national-league keys carry no "
              "player market at all; this is the largest league on the board "
              "at 19,831 rows and its two biggest stats, Shots (5,193) and "
              "Shots On Target (3,760), have genuine two-sided markets that "
              "no consensus book quotes"
              "; re-probed 2026-09-21 and unchanged -- soccer_other's four "
              "normalising markets (player_goals 225 snapshots, "
              "player_shots_on_target 221, player_shots 203, player_assists "
              "131) are novig and PRIZEPICKS only, and prizepicks alone "
              "carries goal_plus_assist (117), goalie_saves (28), "
              "passes_attempted (10), the two fantasy_score keys and "
              "clearances (2), which is the board quoted back at the board "
              "for six more of its thirteen stats; soccer_usa_mls lists 65 "
              "markets and every player-prefixed one is a tenbet one-sided "
              "special (hat_trick, to_score_anytime, to_score_and_win) at 3 "
              "snapshots apiece, so rule 2 rejects them before rule 5 is "
              "reached; soccer_epl's thirteen contain no normalising player "
              "market at all (see the EPL entry), the NWSL key's seven are "
              "game-level, and soccer_usa_national_soccer_league and "
              "soccer_ligue_1 return nothing; still the largest league on the "
              "board at 18,618 rows, with Shots (4,961) and Shots On Target "
              "(3,630) still two-sided and still quoted by 0 of 11 consensus "
              "books"
              "; re-probed 2026-09-22 and unchanged -- soccer_other's four "
              "normalising markets (player_goals 186 snapshots, "
              "player_shots_on_target 131, player_shots 173, player_assists "
              "82) are novig and PRIZEPICKS only, and prizepicks alone "
              "carries nine more of the board's thirteen stats "
              "(goal_plus_assist 75, tackles 42, fouls 36, goalie_saves 16, "
              "goals_allowed 11, passes_attempted 8, outfield_fantasy_score "
              "2, shots_assisted 2, clearances 1), none of which normalises; "
              "soccer_other's entire book list is betway, novig and "
              "prizepicks -- not one consensus book quotes the sport key at "
              "all, which is a stronger statement than the usual 0 of 11; "
              "soccer_usa_mls's 30 markets have no player-prefixed entry "
              "whatever this time, the NWSL key's 7 are pinnacle game-level, "
              "soccer_usa_national_soccer_league returns 0, and the two MLS "
              "bookings/corners keys answered HTTP 502 (a transport failure, "
              "NOT evidence of an empty market -- they are corner and card "
              "markets with no player to join to in any case); still the "
              "largest league on the board at 5,820 rows, with Shots (1,694) "
              "and Shots On Target (1,180) still two-sided and still quoted "
              "by 0 of 11 consensus books"
              "; re-probed 2026-09-23 and unchanged, with one distinction "
              "worth drawing against yesterday's LA LIGA note: soccer_other's "
              "four normalising player markets are all present today -- "
              "player_shots (335 snapshots), player_goals (268), "
              "player_shots_on_target (268), player_assists (168) -- so this "
              "is THE MARKETS ARE THERE AND NO CONSENSUS BOOK QUOTES THEM, "
              "which is the state no alias in parlayapi.py could ever fix and "
              "only a book could, where LA LIGA's is the market being gone; "
              "soccer_usa_mls is back to 232 markets whose single consensus "
              "quote is a moneyline on 6 books and whose player-prefixed "
              "entries are all game-level; the two MLS bookings/corners keys "
              "answered cleanly this time at 0 and 2 markets, so yesterday's "
              "HTTP 502 was transport exactly as it was recorded to be; the "
              "NWSL key's 7 are game-level and "
              "soccer_usa_national_soccer_league returns 0; 0 of 11 consensus "
              "books on every player market"
              "; re-probed 2026-09-28 and unchanged -- soccer_other has 110 "
              "events and 23 markets, of which FOUR normalise (player_shots "
              "832 snapshots, player_shots_on_target 632, player_goals 431, "
              "player_assists 340) and ALL FOUR ARE PRIZEPICKS AND NOBODY "
              "ELSE, which is the board priced against the board; soccer_epl "
              "has 20 events and 8 markets with NOT ONE normalising player "
              "market, the state its entry recorded on 2026-09-21 and now two "
              "packets deep; soccer_usa_mls is down to 3 events and "
              "soccer_usa_national_womens_soccer_league's 6 are game-level; "
              "17,163 board rows across 14 stats, the largest league on the "
              "board by a factor of two, and still 0 of 11 consensus books on "
              "every player market"
              "; re-probed 2026-09-29 and unchanged -- soccer_other is the "
              "ONLY one of six candidate keys carrying a player market at "
              "all (16 of its 25), and EVERY ONE OF THE SIXTEEN IS "
              "PRIZEPICKS AND NOBODY ELSE, which is the board priced against "
              "the board; four of them normalise (player_shots 988 "
              "snapshots, player_goals 839, player_shots_on_target 826, "
              "player_assists 366), so this is again THE MARKETS ARE THERE "
              "AND NO CONSENSUS BOOK QUOTES THEM rather than the markets "
              "being gone, the distinction drawn on 2026-09-23 and the one "
              "no alias in parlayapi.py could ever fix; soccer_usa_mls is "
              "back to 48 markets with ZERO player-prefixed entries on 12 "
              "consensus books, soccer_epl has 7 game-level markets, "
              "soccer_chile_cup 14 and the NWSL key 7, all pinnacle, and "
              "soccer_egypt_cup returns 0; 7,383 board rows across 11 stats, "
              "the largest league on the board, and 0 of 11 consensus books "
              "on every player market"
              "; re-probed 2026-09-30 and unchanged, still the largest "
              "league on the board at 4,745 rows across 11 stats, and still "
              "the shape that no alias can fix -- soccer_other is again the "
              "only one of six candidate keys carrying a player market (18 "
              "of its 26) and every one of the eighteen is PRIZEPICKS AND "
              "NOBODY ELSE, with four normalising (player_shots 852 "
              "snapshots, player_shots_on_target 673, player_goals 658, "
              "player_assists 325) so index_props would hold them and "
              "_usable() would drop every row as circular; the other "
              "fourteen are the board's own stats quoted back at it "
              "(goal_plus_assist 366, fouls 149, tackles 84, goalie_saves "
              "40, passes_attempted 34, outfield_fantasy_score 24 and the "
              "rest down to 1); soccer_usa_mls carries 67 markets with ZERO "
              "player-prefixed entries and its moneyline alone is on SEVEN "
              "consensus books, which is the whole finding in one line -- "
              "the books are present in this sport and quote no player; "
              "soccer_epl is 9 game-level markets (pinnacle and polymarket, "
              "no consensus book on any of them, against 7 yesterday) and "
              "soccer_fifa_world_cup, the key SOCCER_MAP actually serves, "
              "returns 0 markets; 0 of 11 consensus books on every player "
              "market for the eighth consecutive packet; re-probed "
              "2026-10-01 from the FULL listings rather than the packet and "
              "unchanged for the ninth consecutive packet -- soccer_other's "
              "28 markets carry FIVE canonical player keys (player_goals "
              "2,371 snapshots, player_assists 1,907, player_shots 1,745, "
              "player_shots_on_target 1,432, player_shots_on_goal 135), "
              "every one of which would clear the namespace test and every "
              "one of which is quoted by PRIZEPICKS AND UNDERDOG AND NOBODY "
              "ELSE, so 5,985 board rows at 0.0 coverage sit behind a pure "
              "rule 5 failure -- the largest such pile anywhere in today's "
              "packet, and the reason no amount of alias work can move this "
              "league; soccer_usa_mls is 77 markets whose only player "
              "entries are tenbet's one-sided 'to score / to commit X+ / to "
              "receive a card' props at 1-15 snapshots each, rule 2 before "
              "rule 5 is reached, and whose moneyline is on seven consensus "
              "books, the books present in the sport and quoting no player "
              "again; soccer_fifa_world_cup, the key SOCCER_MAP actually "
              "serves, still returns 0 markets; 0 of 11 consensus books on "
              "every player market; re-probed 2026-10-03 and unchanged -- "
              "soccer_other's four canonical player keys (goals 1,312 "
              "snapshots, assists 1,153, shots 802, shots on target 654) are "
              "prizepicks and underdog and nobody else, which is the pure "
              "rule 5 failure this league has shown every packet since "
              "2026-09-06, and it is worth restating that NOTHING ELSE is "
              "wrong with them: all four normalise untouched, so an alias "
              "would change nothing here and the operator ask that would "
              "unblock NFL cannot unblock SOCCER; soccer_epl (50 markets) "
              "and soccer_usa_mls (22) list NO PLAYER MARKET AT ALL today, "
              "not one of either key's markets carrying a player prefix, "
              "which is a stronger statement than the 'player markets "
              "present and unquoted' of 2026-09-18 and the distinction "
              "2026-09-21 asked this entry to keep making; Goal + Assist "
              "(784 rows, the board's fourth-largest soccer stat) has two "
              "candidate spellings, underdog's player_goals_assists (716) "
              "and prizepicks' player_goal_plus_assist (383), and both fail "
              "on books and namespace together; 0 of 11 consensus books for "
              "the eighth consecutive packet",
    # LA LIGA, added 2026-09-19 and the day's one real finding. 2,786 board
    # rows, fifth largest league in the packet, and until today it was in
    # neither pile: absent from LEAGUES so nothing priced it, absent from here
    # so no record said why. It had appeared once before only as a
    # name-similarity artifact in the LOL candidate list, which is not the same
    # as having been checked.
    #
    # Probed on its own account across all six candidate keys, in the usual
    # order. soccer_spain_la_liga is the only one with player markets at all:
    #   player_shots_on_target  385 snapshots  sleeper      NORMALISES
    #   player_shots            379 snapshots  sleeper      NORMALISES
    #   player_goals_against    1,244          sleeper      does not
    #   player_first_half_goals_against  866   sleeper      does not
    #   player_goalie_fantasy_points  94       sleeper      does not
    #   player_to_win_x_fouls   274            tenbet       does not
    #   player_to_commit_x_fouls 253           tenbet       does not
    #   player_player_props     3              pinnacle     does not
    # Two of those normalise cleanly onto keys SOCCER_MAP already speaks, and
    # both are SLEEPER ALONE -- a DFS flat-payout app _usable() drops as
    # circular, the same exclusion that disqualifies prizepicks and underdog.
    # The tenbet pair are "player to win/commit X+ fouls", one-sided yes/no
    # specials with nothing on the other side to devig, so they fail rule 2
    # before the book question is reached. 0 of 11 consensus books.
    #
    # This league's problem is EPL's, stated the same way: real books are
    # present and none of them quotes a player. soccer_spain_la_liga's
    # moneyline sits on SEVEN consensus books (bet365, betmgm, betrivers,
    # caesars, draftkings, fanduel, parx) out of 31 bookmakers -- the sport key
    # is well covered, and the coverage stops at the game line.
    #
    # The other five candidate keys add nothing and are worth naming so the
    # probe is not repeated: soccer_spain_segunda_division lists 85 markets and
    # not one is player-prefixed or normalising (spreads, totals, moneyline,
    # team totals, correct score, winning margin, all single-book);
    # basketball_poland_1_liga lists 5, all game-level; and
    # soccer_poland_i_liga, soccer_poland_iv_liga and hockey_slovakia_1_liga
    # return 0 markets of any kind. The three Polish/Slovak keys are a
    # fixture-list artifact rather than Spanish football in any case.
    #
    # Tackles (714 rows) is the largest stat on this board and has no candidate
    # market of any shape in any of the six keys -- not thin, not one-sided,
    # absent -- which is the same finding SOCCER records for its own Tackles
    # rows. Goal + Assist (268) is the two-stat composite no book quotes as one
    # market; summing separate goals and assists lines is a different event.
    "LA LIGA": "first probed on its own account 2026-09-19, after posting "
               "2,786 rows while sitting in neither pile: soccer_spain_la_liga "
               "is the only one of its six candidate keys with player markets, "
               "and the two that normalise (player_shots_on_target 385 "
               "snapshots, player_shots 379) are SLEEPER ALONE, a DFS "
               "flat-payout app _usable() excludes as circular, while the rest "
               "are sleeper's non-normalising goals_against/goalie fantasy "
               "keys and tenbet's one-sided 'player to win/commit X+ fouls' "
               "specials that fail rule 2 on shape; 0 of 11 consensus books "
               "quote a La Liga player prop, even though the SAME sport key's "
               "moneyline sits on 7 consensus books out of 31 bookmakers, "
               "which is EPL's problem exactly -- real books present, none of "
               "them pricing a player; soccer_spain_segunda_division's 85 "
               "markets contain no player-prefixed or normalising key at all, "
               "basketball_poland_1_liga's 5 are game-level, and "
               "soccer_poland_i_liga, soccer_poland_iv_liga and "
               "hockey_slovakia_1_liga return 0 markets of any kind; Tackles "
               "(714 rows, the league's largest stat) has no candidate market "
               "of any shape and Goal + Assist (268) is a two-stat composite "
               "no book quotes as one market"
               "; re-probed 2026-09-20, the first re-probe since the entry "
               "was written, and unchanged -- soccer_spain_la_liga's two "
               "normalising markets (player_shots 247 snapshots, "
               "player_shots_on_target 204) are SLEEPER ALONE again, beside "
               "sleeper's non-normalising goals_against (564), "
               "first_half_goals_against (477) and goalie_fantasy_points "
               "(296), plus pinnacle's one-sided 'Kylian Mbappe To Score' at "
               "5 snapshots; 0 of 11 consensus books for the second "
               "consecutive packet, while the same key's moneyline stays on 7 "
               "of them; the other five candidate keys are unchanged "
               "(segunda_division 4 game-level markets, basketball_poland_1_"
               "liga 5, and the two Polish and one Slovak key 0 apiece); the "
               "board has grown to 4,519 rows, third largest league in the "
               "packet, and Tackles is still its largest stat at 1,213 rows "
               "with no candidate market of any shape"
               "; re-probed 2026-09-21 and it has gone from zero consensus "
               "books to ZERO PLAYER MARKETS -- soccer_spain_la_liga lists 23 "
               "markets today and not one is player-prefixed or normalising, "
               "so even the sleeper-only player_shots (247) and "
               "player_shots_on_target (204) that were the near miss on "
               "2026-09-20 have dropped out, leaving moneyline, totals, "
               "spreads and tenbet game specials (correct_score, btts, htft, "
               "'Barcelona to Score 5+ Goals'); the same key's moneyline is "
               "on 797 snapshots across 24 bookmakers, so this is the EPL "
               "shape exactly -- real books, none pricing a player; "
               "segunda_division's 6 and basketball_poland_1_liga's 5 are "
               "pinnacle game lines and the two Polish and one Slovak key "
               "return 0 apiece; the board is 4,986 rows, third largest in "
               "the packet, and Tackles is still its largest stat at 1,357 "
               "rows with no candidate market of any shape; 0 of 11 consensus "
               "books"
               "; re-probed 2026-09-22 and the ZERO PLAYER MARKETS state has "
               "now HELD FOR A SECOND DAY, which is what turns yesterday's "
               "one-packet reading into a shape -- soccer_spain_la_liga lists "
               "21 markets and not one is player-prefixed or normalising, and "
               "soccer_spain_segunda_division lists 48 with the same result "
               "(pinnacle game lines throughout), while the four remaining "
               "candidate keys return 0 markets apiece; the la_liga key's "
               "game markets are still carried by 23 bookmakers, so this "
               "remains the EPL shape -- real books, none pricing a player -- "
               "and no alias in parlayapi.py could help, because there is "
               "nothing to alias; the board has fallen to 782 rows, sixth "
               "largest in the packet, and Tackles is still its largest stat "
               "at 238 rows with no candidate market of any shape; 0 of 11 "
               "consensus books",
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
    #
    # Re-probed 2026-09-06. The board has widened to seven stats (MAP 1, MAP 2,
    # MAP 3 and MAPS 1-2 Kills/Headshots) and esports_cs2 has widened to match
    # -- kills_on_map_1 (5,424), headshots_on_map_1 (4,946), kills_on_maps_1_2
    # (4,438), headshots_on_maps_1_2 (2,478), and the maps_1_2_3 pair. Every
    # one is sleeper and underdog, every one fails to normalise, and the
    # player_shots_on_goal collision is unchanged at underdog-only (118
    # snapshots now, up from 56). The five tournament-specific CS2 keys carry
    # 1-3 markets each, all pinnacle, all game-level; pinnacle is not in
    # CONSENSUS_BOOKS either. Still 0 of 11 on everything.
    "CS2": "re-probed 2026-09-06: the board's seven CS2 stats are per-map "
           "Kills/Headshots; sleeper's and underdog's player_kills_on_map_1 / "
           "_maps_1_2 / _maps_1_2_3 and their headshot twins do not normalise, "
           "and the one canonical market (underdog's player_shots_on_goal, "
           "which is the NHL key reused for Headshots on Maps 1+2) comes from "
           "a single DFS pick'em app that _usable excludes as circular, at 118 "
           "snapshots -- 0 of 11 consensus books quote a CS2 player prop, and "
           "the five tournament keys are pinnacle-only and game-level"
           "; re-probed 2026-09-08 and unchanged, with the board back to two "
           "stats (MAPS 1-2 Kills 202 rows, MAPS 1-2 Headshots 189): "
           "esports_cs2 lists three player markets, the two non-normalising "
           "sleeper/underdog ones and the underdog player_shots_on_goal "
           "collision at 73 snapshots, still 0 of 11 consensus books"
           "; re-probed 2026-09-10 and unchanged -- esports_cs2 is down to two "
           "markets, sleeper's non-normalising player_headshots_on_maps_1_2 "
           "(7,512 snapshots) and the underdog player_shots_on_goal collision "
           "(166, up from 73), still 0 of 11 consensus books; the five "
           "tournament keys carry 0-3 markets each, all pinnacle, all "
           "game-level"
           "; re-probed 2026-09-16 and unchanged -- esports_cs2's per-map "
           "kills/headshots (map 1 and maps 1-2) are sleeper/underdog or "
           "prizepicks, none normalises, and the player_shots_on_goal "
           "collision is now labelled 'Headshots on Map 1', underdog only at "
           "244 snapshots; 0 of 11 consensus books; the tournament keys are "
           "pinnacle-only game lines"
           "; re-probed 2026-09-17 and unchanged -- esports_cs2's per-map "
           "kills and headshots (map 1, maps 1-2, map 3) are sleeper, "
           "underdog or prizepicks, none of them normalises, and the "
           "player_shots_on_goal collision is back to 'Headshots on Maps "
           "1+2', underdog only at 53 snapshots; 0 of 11 consensus books, and "
           "all four board stats are per-map anyway, which is the period-prop "
           "guard before the book question is even reached; the five "
           "tournament keys carry 0-3 pinnacle game lines each"
           "; re-probed 2026-09-18 and unchanged -- esports_cs2's per-map "
           "kills and headshots (map 1 at 9,030 and 6,975 snapshots, maps 1-2 "
           "at 6,910 and 4,955, map 3) are sleeper, underdog or prizepicks "
           "and none of them normalises, and the player_shots_on_goal "
           "collision is underdog's 'Headshots on Map 1' at 2,018 snapshots, "
           "a single pick'em product wearing the NHL key; 0 of 11 consensus "
           "books, and all four board stats are per-map anyway, which is the "
           "period-prop guard reached before the book question; the five "
           "tournament keys are pinnacle-only game lines"
           "; re-probed 2026-09-19 and unchanged -- esports_cs2's per-map "
           "kills and headshots (player_kills_on_maps_1_2 at 7,092 snapshots, "
           "player_headshots_on_maps_1_2 at 5,307, plus the map 3 and "
           "prizepicks maps 1-2 variants) are sleeper, underdog or prizepicks "
           "and none of them normalises, and the player_shots_on_goal "
           "collision is underdog's 'Headshots on Maps 1+2' at 723 snapshots, "
           "a single pick'em product wearing the NHL key; 0 of 11 consensus "
           "books, and all four board stats (MAP 1 Kills, MAP 1 Headshots, "
           "MAPS 1-2 Kills, MAPS 1-2 Headshots) are per-map anyway, so rule "
           "7's period guard settles it before the book question is reached; "
           "the five tournament keys carry 0-3 game-level markets each"
           "; re-probed 2026-09-20 and unchanged -- esports_cs2's ten markets "
           "are the same per-map kills and headshots "
           "(player_kills_on_maps_1_2 2,897 snapshots, "
           "player_headshots_on_maps_1_2 1,873, plus the map 3 and prizepicks "
           "maps 1-2 variants), none normalising and all sleeper, underdog or "
           "prizepicks, with the player_shots_on_goal collision still "
           "underdog's 'Headshots on Maps 1+2' at 243 snapshots -- the NHL "
           "key on a pick'em product; 0 of 11 consensus books, and all four "
           "board stats remain per-map, so rule 7 settles it first; the five "
           "tournament keys carry 0-3 pinnacle game lines each"
           "; re-probed 2026-09-21 and unchanged -- esports_cs2's ten markets "
           "are the same per-map kills and headshots "
           "(player_kills_on_maps_1_2 3,254 snapshots on sleeper and "
           "underdog, player_headshots_on_maps_1_2 2,466 on sleeper, plus the "
           "prizepicks maps 1-2 and map 3 variants at 3-29), none normalising "
           "and none on a consensus book, with the player_shots_on_goal "
           "collision still underdog's 'Headshots on Maps 1+2' at 376 "
           "snapshots -- the NHL key on a pick'em product; the only "
           "consensus-adjacent quotes under the key are pinnacle's spreads "
           "(4), moneyline (2) and totals (1), all match-level; all four "
           "board stats (MAPS 1-2 Kills, MAPS 1-2 Headshots, MAP 3 Kills, MAP "
           "3 Headshots) are per-map, so rule 7 settles it before the book "
           "question; 0 of 11 consensus books"
           "; re-probed 2026-09-22 and unchanged -- esports_cs2's ten markets "
           "are the same per-map kills and headshots "
           "(player_kills_on_maps_1_2 19,032 snapshots on sleeper and "
           "underdog, player_headshots_on_maps_1_2 10,940 on sleeper, plus "
           "prizepicks' own maps_1_2 and map_3 variants at 86/64/33/32), none "
           "of them normalising and not one on a consensus book; the "
           "player_shots_on_goal collision is still underdog's 'Headshots on "
           "Maps 1+2' at 2,082 snapshots -- the NHL key worn by a pick'em "
           "product, canonical enough to pass a namespace test and wrong on "
           "both sport and event; the board is down to two stats, MAPS 1-2 "
           "Kills (140 rows) and MAPS 1-2 Headshots (110), and BOTH NAME "
           "THEIR PERIOD, so rule 7 settles this league before the book "
           "question is reached for the sixth consecutive packet; the five "
           "tournament keys carry 0-3 pinnacle game lines each; 0 of 11 "
           "consensus books"
           "; re-probed 2026-09-23 and unchanged for the seventh consecutive "
           "packet -- esports_cs2's 12 markets are the same per-map family "
           "(kills_on_maps_1_2 10,074 snapshots, headshots_on_maps_1_2 6,116, "
           "the maps_1_2_3 variants at 981 and 415, prizepicks' own maps_1_2 "
           "spellings at 97 and 86, and MAP 3 slices at 25 each), the "
           "player_shots_on_goal collision is still 'Headshots on Maps 1+2' "
           "at 1,295 snapshots, and the board's two stats are still MAPS 1-2 "
           "Kills (266 rows) and MAPS 1-2 Headshots (234), both naming their "
           "own period, so rule 7 settles the league before the book question "
           "is reached; two of the five tournament keys return 0 markets and "
           "three return 3 game lines each; 0 of 11 consensus books on every "
           "market of every key"
           "; re-probed 2026-09-28 and unchanged -- esports_cs2 has 4 events "
           "and 10 markets, seven of them player markets and every one "
           "sleeper, underdog or prizepicks (player_kills_on_maps_1_2 2,319 "
           "snapshots, player_headshots_on_maps_1_2 1,655, the "
           "player_shots_on_goal collision still labelled 'Headshots on Maps "
           "1+2' at 360, and prizepicks' own four at 18-29); all five "
           "tournament keys return 0 markets; and the board's four stats are "
           "MAPS 1-2 Kills (139 rows), MAPS 1-2 Headshots (133), MAP 3 "
           "Headshots (39) and MAP 3 Kills (39) -- every one naming its own "
           "map, so rule 7 settles this league before the book question is "
           "reached, and 0 of 11 consensus books settles it again after"
           "; re-probed 2026-09-29 and unchanged -- esports_cs2 lists 12 "
           "markets, 9 of them player markets and every one sleeper, "
           "underdog or prizepicks (player_kills_on_map_1 9,863 snapshots, "
           "player_kills_on_maps_1_2 6,432, player_headshots_on_map_1 6,369, "
           "player_headshots_on_maps_1_2 4,162, plus prizepicks' own four "
           "board spellings at 6-27); the player_shots_on_goal collision has "
           "MOVED FROM MAPS 1+2 TO MAP 1 -- underdog's 'Headshots on Map 1' "
           "at 1,962 snapshots -- which changes the label and neither the "
           "sport nor the verdict: it is still the NHL key worn by a pick'em "
           "product and still a per-map prop; two tournament keys return 3 "
           "pinnacle game lines each and three return 0; and the board's six "
           "stats (MAPS 1-2 Kills 96 rows, MAPS 1-2 Headshots 91, MAP 1 "
           "Kills 55, MAP 1 Headshots 43, MAP 3 Kills 30, MAP 3 Headshots "
           "28) EVERY ONE NAMES ITS OWN MAP, so rule 7 settles this league "
           "before the book question is reached for the ninth consecutive "
           "packet, and 0 of 11 consensus books settles it again after"
           "; re-probed 2026-09-30 and unchanged for the tenth consecutive "
           "packet -- esports_cs2 is down to 8 markets, three of them "
           "pinnacle game lines, and the five player entries are sleeper, "
           "underdog and prizepicks throughout (player_kills_on_maps_1_2 "
           "6,336 snapshots, player_headshots_on_maps_1_2 5,216, plus "
           "prizepicks' own two board spellings at 62 and 49); the "
           "player_shots_on_goal collision has MOVED BACK FROM MAP 1 TO "
           "MAPS 1+2 -- underdog's 'Headshots on Maps 1+2' at 560 snapshots, "
           "the label it wore from 2026-09-08 to 2026-09-28 -- so the "
           "one-day move recorded yesterday was a flip and not a trend, and "
           "a reader diffing these entries must not read it as the league "
           "moving either time: it is still the NHL key worn by a pick'em "
           "product and still a per-map prop; five of the six tournament "
           "keys now return 0 or 1-3 markets; and the board is down to four "
           "stats (MAPS 1-2 Kills 76 rows, MAPS 1-2 Headshots 70, MAP 1 "
           "Kills 60, MAP 1 Headshots 46, 292 rows in all) EVERY ONE OF "
           "WHICH NAMES ITS OWN MAP, so rule 7 settles this league before "
           "the book question is reached, and 0 of 11 consensus books "
           "settles it again after; re-probed 2026-10-01 from the FULL "
           "listings and unchanged -- esports_cs2's 15 markets yield exactly "
           "one normalising key, player_shots_on_goal at 974 snapshots, "
           "which is SOCCER'S canonical key worn by underdog, a pick'em "
           "product, and a per-map prop besides, so it fails rule 5 and rule "
           "7 at once; esports_csgo returns 0 markets; the board is back to "
           "three stats (MAPS 1-2 Kills 102 rows, MAPS 1-2 Headshots 86, MAP "
           "1 Kills 27, 286 rows in all) EVERY ONE OF WHICH STILL NAMES ITS "
           "OWN MAP, so rule 7 settles this league before the book question "
           "is reached and 0 of 11 consensus books settles it again after; "
           "re-probed 2026-10-03 and unchanged -- esports_cs2's 14 markets "
           "are sleeper, underdog and prizepicks throughout (kills_on_maps_1_2 "
           "3,530 snapshots, headshots_on_maps_1_2 2,858) and esports_csgo "
           "returns 0 markets; the player_shots_on_goal collision described "
           "above is still here at 434 snapshots and has changed hands again, "
           "to UNDERDOG from prizepicks, without changing verdict -- it "
           "remains the NHL key worn by a pick'em product, canonical enough "
           "to clear a namespace test and quoted by 0 of 11 consensus books; "
           "its label is 'Headshots on Maps 1+2' again today, reverting the "
           "'Headshots on Map 1' of 2026-09-29, which is the label-drift this "
           "entry warned a reader not to mistake for the league moving and is "
           "now demonstrated in both directions; the board is UP to SIX stats "
           "and 702 rows (MAP 1 Kills 216, MAP 1 Headshots 137, MAP 2 Kills "
           "112, MAPS 1-2 Headshots 94, MAPS 1-2 Kills 94, MAP 2 Headshots "
           "29) from three stats and 286 rows, and every one of the six still "
           "names its own map, so rule 7 settles this league before the book "
           "question is reached; 0 of 11 consensus books"
           "; re-probed 2026-10-15 from complete listings and unchanged -- "
           "esports_cs2's 14 markets are sleeper, underdog and prizepicks "
           "only, the player_shots_on_goal collision is underdog's "
           "'Headshots on Maps 1+2' at 525 snapshots, and the tournament "
           "keys are 0-3 pinnacle game lines; all five board stats (MAPS 1-2 "
           "Kills, MAPS 1-2 Headshots, Map 3 Kills, Map 3 Headshots, Map 1 "
           "Kills) name their map, so rule 7 decides it; 0 of 11 consensus "
           "books",
    # RENAMED from "LoL" 2026-09-10. base_league() upper-cases the board name
    # before any lookup reaches this file (run/stream.py hit the identical bug
    # on 2026-09-07 and fixed it the same way -- see its comment on
    # STREAM_SPORT_KEY), so the mixed-case key here was unreachable by every
    # caller that does NO_BOOK_REFERENCE.get(board_league) with an upper-cased
    # board_league: the record existed and nothing could ever read it. Content
    # re-derived from today's packet rather than just re-cased, since it was
    # last touched before this file tracked dates at all.
    #
    # esports_lol lists four markets. player_kills_on_maps_1_2_3 (underdog, 11
    # snapshots) does not normalise. player_assists and player_points DO
    # normalise -- both canonical, both underdog -- but their label is
    # "on Maps 1+2+3", a three-map composite, while the board's MAPS 1-3 Kills
    # rows are the same composite for kills specifically; the assists/points
    # keys are the wrong stat regardless of the book question. All three are
    # underdog-only in any case, 0 of 11 consensus, and MAPS 1-3 Kills (Combo)
    # -- two players' kills summed -- would fail rule 1 even with a real book
    # behind it, the same multi-player objection as MLB's combined-strikeouts
    # rejection. The rest of the candidate list (soccer_spain_la_liga,
    # soccer_portugal_primeira_liga, esports_valorant) is a name-similarity
    # artifact on "LoL" vs "La Liga" and contributes only game-level soccer
    # markets.
    "LOL": "re-probed 2026-09-10: esports_lol's player_assists and "
           "player_points normalise but are labelled Maps 1+2+3 composites, "
           "not the board's per-stat kills line, and all three of its player "
           "markets (including the non-normalising player_kills_on_maps_1_2_3) "
           "are underdog-only -- 0 of 11 consensus books; the rest of the "
           "candidate list is a name collision on soccer's La Liga, "
           "contributing only game-level markets"
           "; RE-PROBED 2026-09-28, the first time this entry has been "
           "restamped since it was written, because LOL had board rows today "
           "for the first time in eighteen days -- 252 of them -- and so "
           "contributed candidate sports and was actually checked; the "
           "verdict holds and the facts under it have changed: esports_lol "
           "now returns ZERO EVENTS and just THREE markets, two of them "
           "prizepicks' own player_map_1_kills (48 snapshots) and "
           "player_map_4_kills (8) and the third a polymarket yes/no about a "
           "Formula 1 driver that has nothing to do with the sport; the "
           "player_assists and player_points composites this entry rejected "
           "on 2026-09-10 are GONE rather than merely unquoted, which is the "
           "distinction the LA LIGA entry drew when its own keys emptied out "
           "-- a reason can stay word-for-word correct while the league gets "
           "further from priceable, and '0 of 11 consensus books' does not "
           "say which of the two you have; the candidate "
           "list is still the La Liga name collision (soccer_spain_la_liga, "
           "soccer_portugal_primeira_liga, soccer_slovenia_2_snl, "
           "basketball_slovenia_1_skl) plus esports_valorant, whose own "
           "player markets are underdog and prizepicks only; and all four "
           "board stats -- MAPS 1-3 Kills (88 rows), MAP 1 Kills (84), MAP 4 "
           "Kills (36), MAP 5 Kills (36) -- name their own map, so rule 7 "
           "decides this league before the 0 of 11 consensus books does"
           "; re-probed 2026-10-15 and the 2026-09-28 'GONE' finding has "
           "REVERSED: esports_lol lists 7 markets again and underdog's "
           "player_assists and player_points (Maps 1+2+3 composites, 300 "
           "snapshots each) are back, alongside underdog's non-normalising "
           "player_kills_on_maps_1_2_3 and prizepicks' own board spellings; "
           "the verdict is unchanged -- every player market is underdog or "
           "prizepicks, 0 of 11 consensus books, and the one board stat "
           "(MAPS 1-3 Kills, 80 rows) names its maps, so rule 7 still "
           "decides it first",
    # Re-derived 2026-09-16, the first dated probe this entry has had. The
    # original text is kept at the front because it is still true.
    "VAL": "esports props are not carried two-sided"
           "; re-probed 2026-09-16: esports_valorant lists four markets, "
           "underdog's player_kills_on_maps_1_2 (79 snapshots, does not "
           "normalise) and three prizepicks-only markets, including the "
           "board's own MAPS 1-2 Kills -- 0 of 11 consensus books; the rest "
           "of the candidate list (AHL hockey, AFL, volleyball, LFA, La Liga) "
           "is name noise, and La Liga's only canonical player markets are "
           "sleeper's soccer shots",
    # Re-derived 2026-09-06, and the new reason is STRONGER than the one it
    # replaces rather than a restatement of it. The old text said fight props
    # are one-sided method/round markets, which described a menu that existed.
    # Today mma_ufc returns market_count 0 -- not one-sided props, no props and
    # no game-level markets either, from any of the 14 books in the packet.
    # There is nothing to reject on quality because there is nothing at all.
    # The board's three UFC stats (Significant Strikes 71 rows, Takedowns 46,
    # Total Rounds 28) therefore have no candidate market of any shape, and
    # Total Rounds would be a fight-level total with no player to join to even
    # if one appeared.
    #
    # 2026-10-15: no longer empty -- mma_ufc lists pinnacle's fight moneyline
    # and total. Still no player market and no consensus book; verdict holds.
    "UFC": "re-probed 2026-09-06: mma_ufc returns 0 markets of any kind from "
           "any of the 14 books -- not one-sided player props, none at all -- "
           "so 0 of 11 consensus books quote anything for the board's "
           "Significant Strikes / Takedowns / Total Rounds rows; Total Rounds "
           "is a fight-level total with no player to join to in any case"
           "; re-probed 2026-10-15 and the '0 markets' half is no longer "
           "true: mma_ufc now lists 2, pinnacle's fight moneyline (71 "
           "snapshots) and fight total (17) -- both fight-level, both "
           "pinnacle only, so still no player market and 0 of 11 consensus "
           "books for Significant Strikes (26 rows); Total Rounds (26) is "
           "the fight total's own event, but pinnacle alone is not a "
           "consensus and it has no player to join the board row to",
    # NEW 2026-09-08. First appearance in a packet, and it is the cleanest
    # illustration of rule 4 since KBO.
    #
    # FIBA's own sport key is basketball_fiba_world_cup_women, and it lists six
    # markets: spreads, alternate_spreads, totals, alternate_totals, moneyline
    # and a gold-medal future. All six are PINNACLE only -- not a consensus book
    # -- and all six are game-level, so not one of them normalises to a
    # canonical player key. There is no player prop to reject on quality;
    # there is no player prop.
    #
    # What makes this league worth a written reason rather than silence is the
    # rest of its candidate list, which is a loaded gun. Name similarity drags
    # in basketball_nba (410 markets) and basketball_wnba (97), and those two
    # DO carry canonical player_points / player_rebounds / player_assists /
    # player_points_rebounds_assists on real consensus books. The board's three
    # FIBA stats are Points (50 rows), Pts+Rebs+Asts (46) and Fantasy Score
    # (36), so "points" -> player_points would look like a perfect match and
    # would pass the namespace test. It is wrong twice over: a market key is
    # only meaningful inside the sport key that emits it, and basketball_nba
    # holds NBA fixtures, so a FIBA player row would have no event to join to
    # even if the key were right. Borrowing it would price international
    # basketball against nothing, exactly as borrowing batter_hits_runs_rbis
    # for KBO would. The two basketball keys are also traps in their own right
    # today -- see the block above WNBA_MAP. Fantasy Score is refused on the
    # standing grounds: a scoring formula, not an event.
    #
    # tennis_itf_men_bali (5 markets), soccer_italy_serie_a (224) and
    # soccer_italy_serie_b (98) round out the candidate list and are pure name
    # noise; between them they carry zero normalising player markets, the Serie
    # A key being another 224-market reminder that volume is not coverage.
    "FIBA": "re-probed 2026-09-08: basketball_fiba_world_cup_women lists 6 "
            "markets (moneyline, spreads, totals, their alternates and a gold "
            "medal future), all pinnacle-only and all game-level, so none "
            "normalises to a canonical player key and 0 of 11 consensus books "
            "quote a FIBA player prop; the candidate list's basketball_nba and "
            "basketball_wnba keys carry the canonical basketball markets the "
            "board's Points / Pts+Rebs+Asts rows would name-match, and "
            "borrowing them would price FIBA players against NBA fixtures they "
            "never appear in -- a market key is not transferable across sport "
            "keys; Fantasy Score is a scoring formula rather than an event, as "
            "everywhere else in this file"
            "; re-probed 2026-09-10 and unchanged -- "
            "basketball_fiba_world_cup_women still lists only its six "
            "pinnacle-only game-level markets; the basketball_nba trap is "
            "unchanged (bovada, fanduel, 2 of 11 consensus, still the wrong "
            "event) and basketball_wnba's canonical keys have widened to include "
            "player_rebounds/assists/points_rebounds/points_rebounds_assists/"
            "threes/points_assists/rebounds_assists, all fanduel plus novig on "
            "two of them -- still NBA/WNBA fixtures a FIBA row has nothing to "
            "join to",
    # NEW 2026-09-08. The rarest verdict in this dict: not a bad market, not a
    # bad book, no sport at all. The feed carries no darts key -- every one of
    # the six candidates is a difflib artifact on the string "DARTS"
    # (tennis_atp, esports, esports_valorant, esports_cs2, esports_lol and
    # soccer_denmark_1st_division), and between them they list 23 markets, of
    # which the only two canonical ones are the Counter-Strike collisions
    # already rejected under CS2: underdog's player_shots_on_goal ("Headshots
    # on Maps 1+2", 73 snapshots) and player_points ("Fantasy Points in Games
    # 1+2", 19). Both are a different sport reached by accident, both are
    # underdog-only, and neither has anything to do with a dartboard. Nothing
    # anywhere in the packet quotes 180s, checkouts or legs in any form, so the
    # board's 28 "180's Thrown" rows have no candidate market of any shape.
    "DARTS": "re-probed 2026-09-08: the feed carries no darts sport key at "
             "all, so the six candidates are name-similarity artifacts "
             "(tennis_atp, esports, esports_valorant, esports_cs2, "
             "esports_lol, soccer_denmark_1st_division); their 23 markets "
             "include exactly two canonical keys, both the underdog "
             "Counter-Strike collisions already rejected under CS2, so 0 of 11 "
             "consensus books quote anything a darts row could join to and no "
             "book in the packet quotes 180s in any form",
    # NEW 2026-09-16. First appearance in a packet. The board has Strokes (35
    # rows) and Birdies Or Better (34). The three golf keys list one market
    # between them: pinnacle's tournament-winner moneyline on the DP World BMW
    # PGA Championship. golf_pga_championship and the Biltmore key list
    # nothing. No book quotes a player round-score or birdies over/under in any
    # form. The soccer keys (Peru, Liga MX, La Liga) are name noise on "PGA".
    # Liga MX's player markets are tenbet one-sided specials and La Liga's are
    # sleeper-only shots.
    "PGA": "first appearance in the packet 2026-09-16: the three golf sport "
           "keys carry one market between them, a pinnacle outright "
           "moneyline, and no player round-score or birdies market of any "
           "shape, so 0 of 11 consensus books quote anything the board's "
           "Strokes / Birdies Or Better rows could join to; the soccer keys "
           "in the candidate list are name noise; re-probed 2026-09-17 and "
           "the verdict holds while the picture changed -- "
           "golf_pga_championship now lists SIX player markets whose names "
           "are the board's stats almost exactly "
           "(player_birdies_or_better 83 snapshots, player_round_strokes 81, "
           "player_strokes 31, player_holes_played 30, plus pars and "
           "bogeys_or_worse), and not one of them normalises, so index_props "
           "drops every row before any map is read, and the only books "
           "quoting them are prizepicks and underdog -- the board priced "
           "against the board -- leaving 0 of 11 consensus books for the "
           "second probe running; the other four golf keys are still a "
           "pinnacle outright moneyline apiece and soccer_peru_liga_1 is "
           "still name noise",
    "MLBLIVE": "in-play inning props; books quote the full game, a different "
               "event -- see the period-prop guard",
    # NEW 2026-09-08 in the board, first appearance in a packet 2026-09-10.
    # table_tennis lists 137 markets, almost all bovada game props (Moneyline,
    # Game Spread, Correct Score, Race To N) with no player attached. The one
    # canonical key, player_points, is labelled "Odd/Even Total Points" --
    # bovada, a consensus book, but a parity market rather than an over/under,
    # so rule 2 rejects it regardless of the book. table_tennis_tt_cup adds one
    # betway_mz spread; table_tennis_tt_elite_series and _tt_cup_women list
    # nothing at all. tennis_atp and tennis_wta contribute 9 markets each, all
    # match-level (moneyline/spread/total on 7 consensus books), same objection
    # as the tennis Total Games entry above: a match total is not a player row
    # to join to. "1st Game Total Points" fails a second way even if a market
    # existed: books quote the full match, and a single game within it is a
    # different event, the same period-prop guard as MLB's 1st-inning stats.
    "TT": "first appearance in the packet 2026-09-10: table_tennis's only "
          "canonical market is player_points, labelled 'Odd/Even Total "
          "Points' on bovada (a consensus book) -- a parity market, not an "
          "over/under, so it fails rule 2 on shape rather than the book; "
          "every other table_tennis market is a bovada/betway_mz game prop "
          "(moneyline, game spread, correct score, race-to-N) with no player "
          "attached, and tennis_atp/tennis_wta's markets are match-level "
          "moneyline/spread/total, not player props; 1st Game Total Points is "
          "additionally a period prop under rule 7, since any total that did "
          "exist would price the full match",
    # -----------------------------------------------------------------------
    # SEVEN ENTRIES ADDED 2026-09-20, and how they were found matters more
    # than any one of them, because it is a hole in the audit rather than in
    # the board.
    #
    # LA LIGA was rescued from neither pile on 2026-09-19 by noticing it in
    # the packet. These seven could never have been noticed that way:
    # gather() sorts leagues by unmapped rows and stops at max_leagues=8, and
    # today those eight slots went to SOCCER, LA LIGA, EPL, NFL, CFB, MLB,
    # TENNIS and CS2. Every league below that cut is invisible to the packet
    # no matter how long it sits unrecorded -- so board_gaps() was run
    # directly, past the cap, and the leagues in NEITHER pile were listed.
    # There were thirteen. Seven clear the audit's own MIN_ROWS=25 bar on at
    # least one stat, which is the threshold gather() uses to decide a stat is
    # worth a mapping at all, and those seven are below.
    #
    # Each was probed today the same way the packet probes: candidate_sports()
    # over the live /sports list, then /sports/<key>/props/markets for each
    # candidate (0 credits), then normalize_market on every key and the
    # bookmaker list intersected with CONSENSUS_BOOKS. Where the name-matcher
    # returned only noise, the real sport key was found by substring over all
    # 842 sports and probed as well -- twice that turned up a key the
    # candidate scorer had missed entirely, which is recorded on those two
    # entries because it is a second, smaller hole in the same machinery.
    #
    # The six left out, all below MIN_ROWS on every stat and so never
    # surfaceable by the packet: NASCAR (44 rows, largest stat 16 --
    # motorsports_nascar was probed anyway and returns 0 markets), CFL (17,
    # americanfootball_cfl also 0 markets), LAX (17), CRICKET (12), NHLP (5)
    # and BOXING (1). Naming them here is the whole point: the next reader
    # sees thirteen leagues accounted for rather than seven, and knows the
    # other six were a decision and not an oversight.
    #
    # EUROGOLF is the DP World (European) Tour, and it is PGA's entry one tour
    # over. Its own keys are empty: golf_dp_world_bmw_pga_championship's 1st
    # and 2nd round keys return 0 markets and the tournament key returns a
    # single pinnacle moneyline at 4 snapshots. The candidate scorer offers
    # other_golf (one novig FOURTH_ROUND_MONEYLINE, 21 snapshots), disc_golf
    # and basketball_europe_euroleague (0 markets each),
    # basketball_europe_enbl (5 pinnacle game lines) and soccer_uefa_euro (a
    # pinnacle EURO 2028 outright) -- basketball and football keys reached on
    # "EURO", which is rule 4 in its plainest form. The only golf key with
    # player markets anywhere is golf_pga_championship, and it is the US PGA
    # rather than this tour: five markets (player_round_strokes 317 snapshots,
    # player_birdies_or_better 310, player_strokes 30, player_bogeys_or_worse
    # 10, player_pars 8), every one prizepicks or underdog, none normalising,
    # 0 of 11 consensus books. Even if an alias landed, borrowing another
    # tour's key for these rows is the KBO objection: a key is only meaningful
    # inside the sport key that emits it.
    "EUROGOLF": "first probed on its own account 2026-09-20, after sitting "
                "in neither pile below the packet's 8-league cap with 184 "
                "rows (Strokes 83, Birdies Or Better 67, Bogeys or Worse 17, "
                "Pars 17): its own DP World Tour keys are empty -- the BMW "
                "PGA Championship 1st and 2nd round keys return 0 markets "
                "and the tournament key one pinnacle moneyline at 4 "
                "snapshots -- while other_golf carries a single novig "
                "exchange moneyline and disc_golf nothing; the only golf key "
                "with player markets is golf_pga_championship, a DIFFERENT "
                "TOUR, and its five (player_round_strokes 317 snapshots, "
                "player_birdies_or_better 310, player_strokes 30, "
                "player_bogeys_or_worse 10, player_pars 8) are prizepicks "
                "and underdog only and none of them normalises, so 0 of 11 "
                "consensus books quote anything these rows could join to; "
                "the basketball and soccer keys in the candidate list are "
                "name noise on 'EURO', and this entry is PGA's one tour over",
    # RL is Rocket League, and it is the clearest case of the candidate
    # scorer's blind spot on the board: "RL" scores highest against
    # rugbyleague_nrl, which returns 0 markets, and the rest of its list is
    # baseball_mlb, americanfootball_nfl, icehockey_nhl and cricket_ipl --
    # four unrelated sports whose real, well-booked player markets would all
    # name-match a goals or saves stat. The actual key,
    # esports_rocket_league_rlcs_world_championship, appears in none of them;
    # it was found by substring and returns 0 markets of any kind.
    #
    # Both halves of the rejection therefore hold at once, and the second
    # would survive the first being fixed: there is no market, and every stat
    # the board posts is a MAPS 1-4 composite, which is CS2's per-map
    # objection under rule 7 -- books quote a match, not a four-map running
    # total.
    "RL": "first probed on its own account 2026-09-20, after sitting in "
          "neither pile below the packet's 8-league cap with 106 rows (MAPS "
          "1-4 Goals 36, MAPS 1-4 Saves 36, MAPS 1-4 Demos 34): the real key "
          "esports_rocket_league_rlcs_world_championship returns 0 markets of "
          "any kind, and the candidate scorer never reaches it -- 'RL' "
          "matches rugbyleague_nrl (also 0 markets), then baseball_mlb, "
          "americanfootball_nfl, icehockey_nhl and cricket_ipl, four "
          "unrelated sports whose player markets would name-match a goals or "
          "saves stat and belong to other events entirely, which is rule 4; "
          "0 of 11 consensus books quote a Rocket League player prop because "
          "no book quotes one at all, and every board stat is a MAPS 1-4 "
          "composite besides, so rule 7's period guard rejects them on shape "
          "even if a market appeared",
    "DOTA2": "first probed on its own account 2026-09-20, after sitting in "
             "neither pile below the packet's 8-league cap with 83 rows (MAPS "
             "1-2 Kills 63, MAP 3 Kills 20): esports_dota_2 lists seven "
             "markets and its four player keys are underdog and prizepicks "
             "only (player_kills_on_maps_1_2 570 snapshots, "
             "player_maps_1_2_kills 34, player_map_3_kills 15), all pick'em "
             "products _usable() drops as circular and none of them "
             "normalising; the one canonical key is player_points, and its "
             "label is 'Fantasy Points in Games 1+2' (631 snapshots, underdog "
             "alone) -- a fantasy composite over a SUBSET OF MAPS, so it "
             "fails rule 1 on the scoring formula, rule 7 on the map subset "
             "and rule 5 on the book, all three at once; "
             "esports_dota_2_pgl_wallachia adds three pinnacle game lines and "
             "the remaining candidates (tennis_wta, two soccer keys) are name "
             "noise; 0 of 11 consensus books, and both board stats are "
             "per-map composites anyway",
    "AFL": "first probed on its own account 2026-09-20, after sitting in "
           "neither pile below the packet's 8-league cap with 61 rows, all of "
           "them Disposals: aussierules_afl is in the feed's sport list and "
           "returns 0 markets of any kind, so there is no player prop to "
           "reject on quality -- there is no market, and 0 of 11 consensus "
           "books quote anything; the other candidates are "
           "americanfootball_cfl and the AHL hockey key (0 markets each) plus "
           "americanfootball_nfl, americanfootball_ncaaf and "
           "soccer_spain_la_liga, which are other sports reached on the "
           "letters 'AFL' and hold other leagues' events, which is rule 4; "
           "Disposals is an Australian-rules-specific stat with no "
           "counterpart in any sport the feed books",
    # R6 is Rainbow Six Siege and repeats RL's finding exactly, which is why
    # both are worth keeping rather than collapsing into one line: the
    # candidate scorer returns rugbyleague_nrl (0 markets) and tennis_utr (one
    # fanduel moneyline at 12 snapshots), neither of them esports at all. The
    # real key, esports_rainbow_six_siege, was found by substring over the 842
    # sports and carries exactly one market.
    "R6": "first probed on its own account 2026-09-20, after sitting in "
          "neither pile below the packet's 8-league cap with 60 rows, all of "
          "them MAP 1 Kills: the real key esports_rainbow_six_siege lists "
          "exactly one market, player_map_1_kills at 50 snapshots from "
          "PRIZEPICKS ALONE -- the board priced against the board -- and it "
          "does not normalise, so index_props drops the rows before any map "
          "is read; 0 of 11 consensus books; the candidate scorer never "
          "reaches that key either, offering rugbyleague_nrl (0 markets) and "
          "tennis_utr (one fanduel moneyline), the same blind spot recorded "
          "on the RL entry; MAP 1 Kills is a per-map prop besides, so rule "
          "7's period guard rejects it on shape regardless"
          "; re-probed 2026-09-23 and unchanged, and the packet is the "
          "finding rather than the league -- R6 made the 8-league cut today "
          "at 114 rows and its TWO CANDIDATE SPORTS BOTH RETURNED ZERO "
          "MARKETS, so the packet reads as a league with no market anywhere; "
          "the real key was probed directly again and does have markets, "
          "exactly two: player_map_1_kills (50 snapshots) and "
          "player_map_1_kills_combo (10), PRIZEPICKS ALONE on both, neither "
          "normalising, 0 of 11 consensus; a league whose key the scorer "
          "cannot find is not the same finding as a league with no market, "
          "and today the packet showed the first while the truth is the "
          "second; the combo key is a second rejection besides -- two players "
          "summed against match_board()'s one-row-one-player join",
    "BANANA BALL": "first probed on its own account 2026-09-20, after "
                   "sitting in neither pile below the packet's 8-league cap "
                   "with 48 rows (Trick Play Outs 32, Hits+Runs+RBIs 16): "
                   "the feed carries no Banana Ball or Savannah Bananas "
                   "sport key at all across its 842 sports, so every "
                   "candidate is a baseball or basketball key reached on the "
                   "word 'ball' -- baseball_mlb (517 markets), baseball_kbo "
                   "(0), baseball_npb (4 game-level), basketball_nba, "
                   "basketball_australia_nbl and soccer_national -- and "
                   "borrowing one is rule 4 at its most tempting, because "
                   "baseball_mlb's batter_hits_runs_rbis sits on 6 consensus "
                   "books and would name-match this board's 16 "
                   "Hits+Runs+RBIs rows exactly while pricing a different "
                   "league's players entirely; Trick Play Outs is a "
                   "Banana-Ball-only rule with no counterpart in any sport "
                   "any book quotes; 0 of 11 consensus books, and only one "
                   "of the two stats clears the 25-row bar in any case",
    "HANDBALL": "first probed on its own account 2026-09-20, after sitting "
                "in neither pile below the packet's 8-league cap with 42 "
                "rows, all of them Goals: the feed carries NO HANDBALL SPORT "
                "KEY at all -- checked by substring across all 842 sports, "
                "not merely absent from the candidate list -- so all six "
                "candidates are name-similarity artifacts on 'ball' "
                "(basketball_nba, basketball_wnba, baseball_mlb, "
                "baseball_kbo, baseball_npb, soccer_national), and the first "
                "three carry large, genuinely well-booked player markets "
                "belonging to other sports, which is rule 4 and exactly the "
                "trap FIBA's entry describes; 0 of 11 consensus books quote "
                "a handball player prop because no book in the feed quotes "
                "handball",
    # Added 2026-09-23, and like LA LIGA before it this league was found past
    # the packet rather than in it. NHLP is NOT a period league -- it does not
    # end in 1H, 1Q, SZN or LIVE, so is_period_league() lets it through, and
    # its rows are full-game props -- but it sits below gather()'s 8-league
    # cap at 30 rows, so it has never appeared in an evidence packet and was
    # in neither pile. See the NHL_MAP block for the direct board_gaps() run
    # that surfaced it alongside NHL itself.
    "NHLP": "first probed on its own account 2026-09-23, after sitting in "
            "neither pile below the packet's 8-league cap with 30 rows, ALL "
            "of them one stat, Shots On Goal, across 12 teams and both "
            "nights of 2026-09-21/22; the rows are full-game player props "
            "and NOT a period slice, so rule 7 does not decide this one and "
            "the market question has to be asked properly; the league is "
            "NHL preseason (the same players and teams as the NHL board, on "
            "a wider slate and a different start time -- Jack Hughes appears "
            "on both at 19:00 and 19:08), so its only possible sport key is "
            "icehockey_nhl, and the feed carries no preseason key of its own "
            "across all 798 sports (only icehockey_nhl and "
            "icehockey_sweden_shl exist); icehockey_nhl lists 23 markets "
            "today and NOT ONE IS A PLAYER SHOTS-ON-GOAL OVER/UNDER: the "
            "only shots market of any kind is draftkings' "
            "player_first_to_5_shots_on_goal (38 snapshots), a race between "
            "two teams to a threshold -- one-sided under rule 2 and a "
            "different event under rule 1 besides -- and it does not "
            "normalise; the canonical player_shots_on_goal key is absent "
            "from all 23; 0 of 11 consensus books on any player shots "
            "market; configuring this league against icehockey_nhl would "
            "add a league that prices nothing, which is the silent zero this "
            "module's docstring exists to describe, so it is recorded here "
            "instead -- and it is the entry to revisit FIRST when the NHL "
            "prop menu arrives, because unlike every other league in this "
            "dict its stat is already canonical and already mapped in "
            "NHL_MAP for the parent league",
    # Added 2026-09-28. NASCAR and PRES are the fourth and fifth leagues this
    # file has rescued from NEITHER PILE by running board_gaps() past
    # gather()'s 8-league cap, after LA LIGA (2026-09-19), the seven of
    # 2026-09-20 and NHLP (2026-09-23). Neither ends in 1H, 1Q, SZN or LIVE,
    # is_period_league() lets both through, and both clear MIN_ROWS=25 -- they
    # were invisible only because eight bigger leagues sat above them.
    #
    # ONE METHODOLOGICAL WARNING COVERS BOTH, and it is the reason these two
    # entries are worded more carefully than the rest of this dict. Every golf
    # and motorsport key in the feed returned ZERO EVENTS today, and zero
    # events means zero markets mechanically -- that is NOT evidence that no
    # book quotes the sport. Both leagues' board rows are for contests that
    # STARTED 2026-09-27, so an empty event list on the 28th is exactly what a
    # finished event looks like. Recording "no market anywhere" off it would
    # be the 2026-09-22 HTTP-502 error in a new costume: a transport or
    # timing fact written down as a market fact. So neither verdict below
    # rests on the empty listing. Both rest on the canonical namespace, which
    # is date-independent and is the blocker that would still stand on a race
    # morning with every book quoting.
    "NASCAR": "first probed on its own account 2026-09-28, after sitting in "
              "neither pile below the packet's 8-league cap with 37 rows "
              "across four stats (Fantasy Score 16, Finishing Position 15, "
              "Fastest Laps 3, Laps Led 3), all of them Cup Series drivers "
              "for a race that started 2026-09-27T15:08 ET; the feed carries "
              "TWO motorsport keys and no more -- motorsports_nascar and "
              "motorsports, checked by substring across all 775 sports rather "
              "than taken from the candidate list -- and both returned 0 "
              "events and 0 markets today, which is NOT the finding because "
              "the race had already run; the finding is that "
              "PARLAY_TO_ODDS_MARKET has NO KEY FOR ANY MOTORSPORT STAT -- "
              "its 47 canonical names cover baseball, basketball, football, "
              "hockey and soccer and not one of them is a finishing "
              "position, a lap led or a fastest lap -- so no value written in "
              "league_markets.py could reach these rows even on a race "
              "morning with every book quoting, the same missing-canonical-key "
              "blocker NFL's 'fg made' sits behind and one step deeper than "
              "the alias backlog; Finishing Position fails rule 1 "
              "independently, being a placement among 40 drivers rather than "
              "a count of anything, and Fantasy Score carries the DFS-composite "
              "rejection every league in this file gives it; 0 of 11 "
              "consensus books quote a motorsport player prop because no book "
              "in the feed quotes motorsport at all",
    "PRES": "first probed on its own account 2026-09-28, after sitting in "
            "neither pile below the packet's 8-league cap with 26 rows across "
            "three stats (Holes Lost 9, Holes Played 9, Holes Won 8); the "
            "league is the PRESIDENTS CUP -- the board's rows are Scottie "
            "Scheffler and team-mates carrying the team name 'USA', and the "
            "stats are match-play hole counts -- so it is golf and belongs "
            "beside the PGA entry above rather than being a league of its "
            "own sport; the feed carries ELEVEN golf keys, checked by "
            "substring across all 775 sports, THREE of which are the right "
            "competition by name "
            "(golf_team_events_presidents_cup_friday_foursomes, "
            "_saturday_four_ball and _sunday_singles) and every one of the "
            "eleven returned 0 events and 0 markets today, which is NOT the "
            "finding because the session started 2026-09-27T12:38 ET and had "
            "finished; the finding is that PARLAY_TO_ODDS_MARKET has NO KEY "
            "FOR ANY GOLF STAT of any kind, let alone holes won, lost or "
            "played, so this needs a new canonical key AND an alias in "
            "shared/feeds/parlayapi.py before any value written here could "
            "reach index_props -- the same two-change blocker as NFL 'fg "
            "made' and WNBA 'fg made', and the reason PGA's entry has held "
            "since 2026-09-16 while golf keys came and went; match-play holes "
            "won/lost are also a HEAD-TO-HEAD event between two named "
            "players rather than a player total, which is rule 1 before the "
            "namespace is reached; 0 of 11 consensus books quote a golf "
            "player prop -- the six name-perfect markets the 2026-09-17 PGA "
            "probe found were prizepicks and underdog, and nothing has "
            "appeared since to change that",
    # BOXING is added below the audit's own MIN_ROWS=25 bar, at ONE row, on
    # the same reasoning that recorded the NBA's 4-row "double-double" on
    # 2026-09-23: one row is the WHOLE of this league, so leaving it absent
    # would leave the only league in neither pile that rule 7 does not
    # explain. With it, every non-period league on the board is in exactly one
    # of the two piles -- the first time that has been true.
    "BOXING": "first probed on its own account 2026-09-28, at ONE board row "
              "(Fight Time (Mins), a bout on 2026-10-31) -- below the audit's "
              "MIN_ROWS=25 bar and recorded anyway because one row is the "
              "whole league, exactly as the NBA's 4-row Double-Double was on "
              "2026-09-23; the feed carries two boxing keys, boxing_boxing "
              "and boxing_boxing_matches, both returning 0 events and 0 "
              "markets, which is weak evidence on its own for a fight five "
              "weeks out; the verdict does not rest on it, and rests instead "
              "on three things that do not depend on the date -- "
              "PARLAY_TO_ODDS_MARKET has NO KEY for fight time, round counts "
              "or anything else combat-sports, so no value written here could "
              "reach the index; the nearest market in the whole feed is "
              "mma_mixed_martial_arts' player_total_rounds (draftkings and "
              "prizepicks, 15 snapshots), which is a DIFFERENT SPORT (rule 4, "
              "the trap FIBA's entry describes) and counts ROUNDS rather than "
              "minutes (rule 1) and does not normalise either; and mma_ufc, "
              "the one combat key with events today, lists 0 markets, which "
              "is the same nothing UFC's own entry has recorded since "
              "2026-09-06; 0 of 11 consensus books quote a boxing player prop",
    # The three below were in NEITHER PILE on 2026-10-03, found by running
    # board_gaps() past gather()'s 8-league cap. CFL is the one to read: it is
    # the first league ever rescued this way whose board stats are stats this
    # file ALREADY PRICES in another league, so it is the one case where rule
    # 4 had to do real work rather than confirm an obvious no.
    "CFL": "first probed on its own account 2026-10-03, at 22 board rows "
           "across four stats (Receiving Yards 14, Pass Yards 4, Rush Yards "
           "3, Pass TDs 1) -- below the audit's MIN_ROWS=25 bar and recorded "
           "anyway, as BOXING's one row was on 2026-09-28, because 22 rows is "
           "the whole league; this is the DANGEROUS case rule 4 exists for, "
           "because all four stats are mapped in NFL_MAP and CFB_MAP and the "
           "temptation is to copy one of those maps across to a third "
           "football league; the feed does carry the right key, "
           "americanfootball_cfl scores 1.0 on the candidate list and returns "
           "real markets rather than the 0-events nothing NASCAR and PRES "
           "returned, and that is exactly why it must be read rather than "
           "assumed -- all SEVEN of its markets are GAME-LEVEL (spreads 148 "
           "snapshots, totals 74, moneyline 30, alternate_spreads 28, "
           "team_totals 24, alternate_totals 14, futures_futures 8, the last "
           "being the 2026 Grey Cup winner) and NOT ONE is a player prop of "
           "any shape, so there is no player to join a board row to; the "
           "books are pinnacle on six of the seven and pinnacle plus prophetx "
           "on the moneyline, 0 of 11 consensus books, and pinnacle alone is "
           "the thin case rule 5 names; the verdict is books-and-absence "
           "rather than namespace -- player_reception_yds, player_pass_yds, "
           "player_rush_yds and player_pass_tds are all canonical and all "
           "already mapped elsewhere, so the moment americanfootball_cfl "
           "posts a two-sided player total on two consensus books this league "
           "becomes a LEAGUES entry with no alias work at all, which is not "
           "true of any other entry in this dict",
    "F1": "first probed on its own account 2026-10-03, at 30 board rows "
          "across two stats (1st Pit Stop Time (sec) 16, Starting Position "
          "14), in neither pile below the packet's 8-league cap; the verdict "
          "is NASCAR's and rests on the same date-independent fact rather "
          "than on today's quoting -- PARLAY_TO_ODDS_MARKET has NO KEY FOR "
          "ANY MOTORSPORT STAT, so no value written in league_markets.py "
          "could reach these rows on any morning; the only motorsport market "
          "in the whole feed is motorsports' player_finishing_position (144 "
          "snapshots, UNDERDOG ONLY, non-normalising), and it would be wrong "
          "even with ten books behind it, because a finishing position is not "
          "a starting position -- the board's stat is the GRID SLOT SET "
          "BEFORE THE RACE and the market is where the car ends up, which is "
          "rule 1 in its purest form, two placements that share a scale and "
          "not an event; 1st Pit Stop Time has no candidate market of any "
          "shape anywhere in the feed; motorsports_nascar and horse_racing "
          "both return 0 markets, which is NOT part of the finding because a "
          "0-market listing is weak evidence on its own; 0 of 11 consensus "
          "books quote a motorsport player prop",
    "SPECIALS": "first probed on its own account 2026-10-03, at 4 board rows "
                "behind a SINGLE stat, Anytime TDs (Combo), in neither pile "
                "below the packet's 8-league cap; recorded at 4 rows on the "
                "same reasoning as the NBA's 4-row Double-Double "
                "(2026-09-23) and BOXING's 1 row (2026-09-28); it needs no "
                "market probe and gets none, because the stat is rejected "
                "TWICE on shape before any book is counted -- an anytime "
                "touchdown is a YES/NO scorer market, one-sided and with "
                "nothing to devig, which is rule 2 and the same verdict "
                "'anytime tds' already carries in NFL_MAP and CFB_MAP; and "
                "(Combo) means two or more players added together, while "
                "match_board() joins one board row to one player, which is "
                "rule 1 and the verdict 'anytime tds (combo)' already carries "
                "in NFL_MAP; the league name is also not a sport -- its "
                "candidate list is six soccer and basketball keys scored on "
                "name similarity alone (basketball_serbia_2_mls at 0.60 is "
                "the top match), which is the candidate-scorer hole FIBA's "
                "and R6's entries describe; 0 of 11 consensus books, and no "
                "book count could matter for a one-sided composite",
    # Added 2026-10-12, the NHLP shape in basketball. Full evidence in the
    # dated block above this dict. Unlike NHLP, the market question here was
    # answered row by row rather than from a listing.
    "NBAP": "first probed 2026-10-12, 220 board rows (Points 73, "
            "Pts+Rebs+Asts 57, 3-PT Made 36, Assists 27, Rebounds 27) across "
            "the 2026-10-10/11 preseason slates; the league is NBA PRESEASON, "
            "full-game props and not a period slice, so rule 7 does not "
            "decide it; the only possible sport key is basketball_nba, whose "
            "/scores carries the same four 2026-10-11 games, so the event "
            "exists in the feed; the MARKET does not: per-row /props on the "
            "two consensus books listed for these stats returned fanduel's 18 "
            "rows all one-sided (line 0.0, no under price -- 'to record N+' "
            "milestones, rule 2) and bovada's 212 player_points rows all "
            "game-level (point ranges, odd/even, and two-sided totals whose "
            "player field is the matchup string), and every row from both "
            "books is for 2026-10-20 or later, so 0 of 11 consensus books "
            "quote a two-sided player line on any preseason game; "
            "Pts+Rebs+Asts and 3-PT Made are worse still, novig, pinnacle and "
            "prizepicks only, 0 of 11 consensus even in the listing; the "
            "preseason ends before 2026-10-20, so this is a closed verdict "
            "for the year rather than a wait",
    # Added 2026-10-13. The packet's only candidate for UCL was mma_ufc, a
    # name-scorer miss; the real key was found by listing every sport.
    "UCL": "first probed 2026-10-13, 5,661 board rows (Shots 1,820, Shots "
           "On Target 1,347, Goals 754, Fouls 503, Assists 484, Goal + Assist "
           "375, Tackles 348, Goalie Saves 30); the packet's candidate scorer "
           "offered only mma_ufc, so the full /sports list was re-fetched and "
           "the league is soccer_uefa_champs_league (247 markets); its only "
           "normalising player markets are player_shots (395 snapshots) and "
           "player_shots_on_target (175), both sleeper alone; every other "
           "player market is tenbet's one-sided specials (to score anytime, "
           "2+ goals, hat-trick, to win/commit X+ fouls, cards) or sleeper's "
           "goals_against and goalie fantasy points, and pinnacle's one "
           "player_player_props entry is a single 'to score' yes/no; 0 of 11 "
           "consensus books on any player market, the same picture as "
           "SOCCER, EPL and LA LIGA; the _bookings and _corners sibling keys "
           "carry 3 and 2 team-level markets; soccer_uefa_europa_league and "
           "soccer_uefa_conference_league are tenbet one-sided only",
    # Added 2026-10-30, CBB's first appearance in the packet. This is a
    # PRESEASON verdict and is expected to be overturned: the stats and keys
    # are already right, only the books are missing. When a re-probe finds
    # consensus books, the fix is a LEAGUES entry (sport_key basketball_ncaab,
    # stat_map WNBA_MAP -- the seven board stats are the same full-game
    # basketball props under the same canonical keys), plus the
    # set(LEAGUES) == {...} tests, a CHEAP_MARKETS entry and the Docs tab --
    # which is why this unattended audit records it here instead of
    # switching on a new priced league itself.
    "CBB": "first probed 2026-10-30, 509 board rows (Points 115, Rebounds "
           "103, Pts+Rebs+Asts 65, Assists 55, Pts+Rebs 54, Pts+Asts 52, 3-PT "
           "Made 42), all full-game props, so rule 7 does not decide it; "
           "basketball_ncaab lists 16 markets, all of them in the packet, and "
           "every board stat has a two-sided market whose key normalises "
           "(player_points, player_rebounds, player_points_rebounds_assists, "
           "player_assists, player_points_rebounds, player_points_assists, "
           "player_threes); but the only books on any of the 16 are "
           "prizepicks, underdog, prophetx and pinnacle (one futures market), "
           "0 of 11 consensus books, so there is nothing to devig against; "
           "the men's regular season opens in the first week of November, so "
           "re-probe then -- this is a wait, not a closed verdict",
}


def map_stat_for(league: str, pp_stat: str | None) -> str | None:
    cfg = LEAGUES.get(league)
    if not cfg or not pp_stat:
        return None
    return cfg["stat_map"].get(pp_stat.strip().lower())


def stat_map_rows() -> list[tuple[str, str, str]]:
    """(league, PrizePicks stat lowercased, canonical market) for every
    league's stat_map -- the one place this iteration happens, so a SQL
    lookup built from it (run.query's DuckDB attach, shared.views'
    stat_map) reads the exact table map_stat_for() reads, not a hand-copied
    approximation of it.
    """
    return [(league, pp_stat, canonical)
            for league, cfg in LEAGUES.items()
            for pp_stat, canonical in cfg.get("stat_map", {}).items()
            if canonical]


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
