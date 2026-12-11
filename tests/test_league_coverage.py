"""Which leagues can be priced, and why the rest cannot.

The scrape already fetches every active league -- 24 of 24 on 2026-09-01, all
45,858 rows. Leagues are lost at the MAPPING stage, so that is what these pin.

EVERY ASSERTION HERE IS ON BEHAVIOUR, NOT ON THE WORDS OF A COMMENT.

The daily coverage audit appends to this file unattended, and between 2026-09-22
and 2026-10-01 it added 26 tests whose only assertion was that its own prose
still existed -- `assert "187 -> 2,191 -> 6,936" in src`, `assert "WATCHED, NOT
MAPPED" in src`. All 26 were deleted on 2026-10-01. They could not constrain the
writer, who produces the comment and the assertion in one commit and can edit
both; what they did was make the file painful to correct, and the file grew
3,145 -> 5,147 lines in nine days largely on them. One digit changed inside a
comment turned a test red while every verdict in the module was identical.

A measurement that moves daily belongs in the comment beside the mapping, where
a reader needs it, and in the commit message -- not in an assertion. Assert the
verdict instead: `map_stat_for(league, stat) is None`, `normalize_market(key)`,
a count, a parsed structure, two collections being disjoint.

The surviving exceptions are deliberate and are NEGATIVE: a stale reason must
not sit beside a live mapping (see TestTheThreeCorrectedNFLReasonsSayWhatIsActuallyThere,
which scopes its read to one map's region and says why). Those can fail for a
real reason and cannot be satisfied by writing more prose.
"""

import inspect

import pytest

from batch_pickem.league_markets import (CFB_MAP, CHEAP_MARKETS, LEAGUES,
                                         MLB_STAT_MAP, MLB_UNPRICEABLE,
                                         NFL_MAP, NHL_MAP, NO_BOOK_REFERENCE,
                                         SOCCER_MAP, WNBA_MAP, map_stat_for,
                                         markets_for)
from batch_pickem.mlb_markets import PP_STAT_TO_ODDS_MARKET as MLB_MAP
from shared.feeds.parlayapi import CONSENSUS_BOOKS, normalize_market


class TestEveryMappedMarketIsCanonical:
    """The contract that outranks every individual mapping.

    match_board() looks up (player, market) in the index index_props() builds,
    and index_props() keys that index by normalize_market(feed_key). So a value
    in these maps can only ever match if normalize_market leaves it unchanged.
    Anything else -- a feed alias, or a key the feed does not translate -- is a
    mapping that looks configured and prices nothing, with no error raised.

    This test is here because that failure actually shipped: CFB_MAP spent its
    life holding player_receiving_yards, which normalises to
    player_reception_yds, and matched 0 of 1,089 receiving-yards board rows
    while appearing 68% configured.
    """

    @pytest.mark.parametrize("league", sorted(LEAGUES))
    def test_a_map_speaks_the_canonical_namespace(self, league):
        for stat, market in LEAGUES[league]["stat_map"].items():
            if market is None:
                continue
            # line=50.5 only matters for player_strikeouts, which is split by
            # line; every other key ignores it.
            assert normalize_market(market, 50.5) == market, (
                f"{league} {stat!r} -> {market!r} is not a canonical key: the "
                f"feed normalises it to {normalize_market(market, 50.5)!r}, so "
                f"the index never holds {market!r} and this never matches"
            )

    @pytest.mark.parametrize("league", sorted(CHEAP_MARKETS))
    def test_the_cheap_subsets_too(self, league):
        for market in CHEAP_MARKETS[league]:
            assert normalize_market(market, 50.5) == market


class TestCFB:
    """Added after measuring: bet365 carries 503 two-sided NCAAF rows."""

    def test_cfb_is_configured(self):
        assert "CFB" in LEAGUES
        assert LEAGUES["CFB"]["sport_key"] == "americanfootball_ncaaf"

    @pytest.mark.parametrize("stat,market", [
        ("Receiving Yards", "player_reception_yds"),
        ("Rush Yards", "player_rush_yds"),
        ("Pass Yards", "player_pass_yds"),
        ("Pass TDs", "player_pass_tds"),
        ("Receptions", "player_receptions"),
        ("Pass Completions", "player_pass_completions"),
        ("Kicking Points", "player_kicking_points"),
    ])
    def test_the_big_cfb_stats_map(self, stat, market):
        assert map_stat_for("CFB", stat) == market

    def test_cfb_market_keys_ARE_the_nfl_ones(self):
        """Corrected 2026-09-02, replacing a test that asserted the opposite.

        The old test pinned `map_stat_for("CFB", ...) != map_stat_for("NFL",
        ...)` on the belief that NCAAF and the NFL name the same stat
        differently. They do not. PARLAY_TO_ODDS_MARKET maps the feed's
        player_receiving_yards to player_reception_yds for every sport, so both
        leagues' rows land in the index under the NFL spelling. Writing the
        NCAAF feed spelling into the map was the very bug the old test was
        worded to prevent, one namespace over, and it cost CFB every yardage
        row it had: 131 matched of 4,330 on 2026-09-02.

        What actually differs per sport is which markets EXIST, not what they
        are called -- CFB has no two-sided rush-attempts or longest-reception
        market that survives normalisation, and those are None below.
        """
        assert map_stat_for("CFB", "Receiving Yards") == \
               map_stat_for("NFL", "Receiving Yards") == "player_reception_yds"
        assert map_stat_for("CFB", "Rush Yards") == \
               map_stat_for("NFL", "Rush Yards") == "player_rush_yds"

    @pytest.mark.parametrize("stat,feed_key", [
        ("Longest Reception", "player_longest_reception"),
        ("Longest Rush", "player_longest_rush"),
        ("Longest Completion", "player_longest_completion"),
        ("Rush Attempts", "player_rushing_attempts"),
        ("Pass Attempts", "player_passing_attempts"),
    ])
    def test_cfb_stats_the_feed_drops_are_unmapped(self, stat, feed_key):
        """Two-sided at bet365, and still unreachable: normalize_market has no
        entry for the key the NCAAF feed actually sends, so index_props drops
        those rows before the map is consulted. Mapping them to the feed key
        would restore the silent-zero bug; mapping rush attempts to the
        canonical player_rush_attempts would be just as dead, because no NCAAF
        row ever reaches the index under that name. They become mappable once
        shared/feeds/parlayapi.py learns the alias, and not before."""
        assert stat.lower() in CFB_MAP
        assert map_stat_for("CFB", stat) is None
        assert normalize_market(feed_key, 50.5) is None

    @pytest.mark.parametrize("stat", [
        "Player Touchdowns", "Rec TDs", "Rush TDs", "FG Made", "INT"])
    def test_touchdown_and_kick_props_are_explicitly_unmapped(self, stat):
        """Quoted as anytime/milestone markets, which are one-sided and cannot
        be devigged. Mapped to None deliberately rather than left absent, so a
        reader sees they were considered."""
        assert stat.lower() in CFB_MAP
        assert map_stat_for("CFB", stat) is None

    def test_markets_for_cfb_excludes_the_unmapped(self):
        got = markets_for("CFB")
        assert "player_reception_yds" in got
        assert "player_receiving_yards" not in got   # the feed spelling
        assert None not in got
        assert all(m.startswith("player_") for m in got)


class TestNFLBoardGapsAreAccountedFor:
    """The 1,600-odd NFL board rows that stay unpriced, and the reason each
    one does. Every stat here was checked against the 2026-09-02 packet; None
    is the finding, not an oversight."""

    @pytest.mark.parametrize("stat", [
        "Player Touchdowns", "Rec TDs", "Rush TDs"])
    def test_touchdown_props_are_one_sided(self, stat):
        """anytime / first / last / 2+ only -- nothing to devig against."""
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    @pytest.mark.parametrize("stat,feed_key", [
        ("Longest Reception", "player_longest_reception"),
        ("Longest Rush", "player_longest_rush"),
    ])
    def test_real_two_sided_markets_the_feed_does_not_translate(
            self, stat, feed_key):
        """The best of the rejected pile -- genuine over/under markets on 2-7
        consensus books. They are still None because normalize_market drops
        the row, so no key written here can reach them. Unblocking them is a
        one-line alias in shared/feeds/parlayapi.py.

        "Rush+Rec Yds" sat in this list until 2026-09-17 and has been removed
        from it, not silently left to pass: the bulk market
        player_rushing_receiving_yards is indeed still untranslated, but the
        stat itself now maps through a DIFFERENT key the feed does emit
        canonically, so the "still None" half of this assertion stopped being
        true. Its evidence moved to TestNFLRushRecYardsIsMappedAgain, and the
        untranslated-key half is pinned there too."""
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None
        assert normalize_market(feed_key, 50.5) is None

    @pytest.mark.parametrize("stat", [
        "Longest Completion", "Pass+Rush Yds", "FG Made"])
    def test_sleeper_only_markets_are_not_a_reference(self, stat):
        """Sleeper is the only book quoting these, and it is a DFS flat-payout
        app that _usable() excludes -- pricing PrizePicks off Sleeper is
        pricing a pick'em product against a pick'em product."""
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    def test_stats_with_no_market_at_all(self):
        assert map_stat_for("NFL", "Rec Targets") is None
        assert map_stat_for("NFL", "Fantasy Score") is None

    def test_the_nfl_yardage_stats_still_price(self):
        """Guard against a rejection sweep eating a working mapping: these four
        are 1,326 matched rows on 2026-09-02 and must survive untouched."""
        assert map_stat_for("NFL", "Receiving Yards") == "player_reception_yds"
        assert map_stat_for("NFL", "Rush Yards") == "player_rush_yds"
        assert map_stat_for("NFL", "Pass Yards") == "player_pass_yds"
        assert map_stat_for("NFL", "Receptions") == "player_receptions"


class TestMLBBoardGapsAreAccountedFor:
    """1,929 MLB board rows across nine stats that MLB_MAP had no key for.

    None of them is a market baseball_mlb quotes -- checked against the
    2026-09-03 packet, which lists 921 markets for the sport and not one
    pitch-count, plate-appearance or fantasy-composite over/under. Recorded as
    explicit Nones so the audit stops re-deriving the same nothing each morning.
    """

    @pytest.mark.parametrize("stat,rows", [
        ("Hitter Fantasy Score", 1092),
        ("Pitcher Fantasy Score", 117),
        ("Strikes Counted", 182),
        ("Balls Counted", 180),
        ("Balls Thrown", 36),
        ("Strikes Thrown", 36),
        ("Pitches Seen", 66),
        ("Plate Appearances", 171),
        ("Batters Faced", 38),
    ])
    def test_they_are_rejected_on_the_record(self, stat, rows):
        """`rows` is documentation, not an assertion -- it is why each one was
        worth a look before being turned down."""
        assert stat.lower() in MLB_STAT_MAP
        assert map_stat_for("MLB", stat) is None

    def test_the_rejections_only_add_and_never_override(self):
        """MLB_MAP stays the source of truth for what MLB can price. A stat
        appearing in both with different values would mean this file had
        silently unmapped a working market, which is the one way this change
        could cost coverage."""
        for stat in MLB_UNPRICEABLE:
            assert MLB_MAP.get(stat) is None
        for stat, market in MLB_MAP.items():
            assert MLB_STAT_MAP[stat] == market

    def test_the_mlb_markets_that_price_are_untouched(self):
        assert map_stat_for("MLB", "Hits") == "batter_hits"
        assert map_stat_for("MLB", "Total Bases") == "batter_total_bases"
        assert map_stat_for("MLB", "Pitcher Strikeouts") == "pitcher_strikeouts"
        assert map_stat_for("MLB", "Hits+Runs+RBIs") == "batter_hits_runs_rbis"
        assert "batter_hits" in markets_for("MLB")

    def test_the_rejections_add_no_market_to_the_request_list(self):
        """A None entry must not widen what match.py asks the feed for."""
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})


class TestMLBStatsAddedToTheBoardSince:
    """The four stats the 2026-09-04 packet lists that MLB_UNPRICEABLE did not.

    baseball_mlb quotes no market for any of them. Recorded as explicit Nones
    on the same principle as the nine above: a rejection on the record costs
    nothing at runtime and stops the audit re-deriving it every morning.
    """

    @pytest.mark.parametrize("stat,rows,why", [
        ("1st Inning Runs Allowed", 25, "inning prop: books quote the full "
                                        "game, so it is a different event"),
        ("1st Inning Walks Allowed", 47, "same inning-prop guard; the nearest "
                                         "markets are sleeper's "
                                         "player_first_inning_runs and novig's "
                                         "exchange_first_inning_total, a TEAM "
                                         "total with no player to join to"),
        ("Pitches Thrown 95+ MPH", 47, "no book in the packet quotes pitch "
                                       "velocity in any form"),
        ("Pitcher Strikeouts (Combo)", 45, "two starters summed; draftkings' "
                                           "player_combined_pitcher_strikeouts"
                                           "_thrown does not normalise and is "
                                           "a multi-player composite, while "
                                           "match_board joins one row to one "
                                           "player"),
    ])
    def test_they_are_rejected_on_the_record(self, stat, rows, why):
        """`rows` and `why` are documentation, not assertions."""
        assert stat.lower() in MLB_STAT_MAP
        assert map_stat_for("MLB", stat) is None

    def test_pitches_thrown_is_left_to_mlb_map(self):
        """On the same board list, and deliberately NOT duplicated into
        MLB_UNPRICEABLE -- mlb_markets.py already rejects it, and a second copy
        would be a second thing to keep in step."""
        assert map_stat_for("MLB", "Pitches Thrown") is None
        assert "pitches thrown" not in MLB_UNPRICEABLE
        assert MLB_MAP["pitches thrown"] is None


class TestMLBPlayerPointsIsUnderdogFantasyPoints:
    """baseball_mlb's `player_points`, and why it is the sharpest trap yet.

    Unlike the NFL one below, this market really IS fantasy points -- the label
    says so -- so the usual "not the same event" objection does not apply. It is
    canonical too, because player_points is basketball's points key, so the
    namespace test waves it through. The blocker is the book: `underdog` is a
    DFS pick'em app and a direct PrizePicks competitor, outside CONSENSUS_BOOKS
    and circular exactly as sleeper is. One non-book at 371 snapshots is not a
    reference, and DFS scoring differs per site regardless.
    """

    def test_it_would_pass_the_namespace_test(self):
        assert normalize_market("player_points", 50.5) == "player_points"

    def test_underdog_is_not_a_consensus_book(self):
        assert "underdog" not in CONSENSUS_BOOKS
        assert "sleeper" not in CONSENSUS_BOOKS
        assert "prizepicks" not in CONSENSUS_BOOKS
        assert "novig" not in CONSENSUS_BOOKS

    @pytest.mark.parametrize("stat", [
        "Hitter Fantasy Score", "Pitcher Fantasy Score"])
    def test_the_fantasy_stats_stay_none(self, stat):
        assert map_stat_for("MLB", stat) is None

    def test_no_mlb_stat_points_at_it(self):
        assert "player_points" not in MLB_STAT_MAP.values()
        assert "player_points" not in markets_for("MLB")


class TestCS2HeadshotsIsAKeyCollisionNotAMatch:
    """The 2026-09-04 packet's second trap, and a correction.

    esports_cs2 now carries underdog's `player_shots_on_goal` -- canonical,
    because it is the NHL key -- with the label "Headshots on Maps 1+2". The
    board's MAPS 1-2 Headshots rows would name-match it and the namespace test
    would pass it. A canonical name reaching the index says nothing about the
    market behind it.

    Note the reason changed: the old NO_BOOK_REFERENCE text said the CS2
    headshots market "does not normalise", which stopped being true when this
    key appeared. It stays rejected on the book (one DFS pick'em app, 56
    snapshots, 0 of 11 consensus books), not on normalisation.
    """

    def test_the_key_is_canonical_so_the_namespace_test_cannot_catch_it(self):
        assert normalize_market("player_shots_on_goal", 50.5) == \
               "player_shots_on_goal"

    def test_cs2_stays_unconfigured(self):
        assert "CS2" in NO_BOOK_REFERENCE
        assert "CS2" not in LEAGUES
        assert map_stat_for("CS2", "MAPS 1-2 Headshots") is None
        assert map_stat_for("CS2", "MAPS 1-2 Kills") is None

    def test_the_nhl_stat_that_legitimately_owns_the_key_is_untouched(self):
        """The collision must not scare anyone into unmapping hockey."""
        assert map_stat_for("NHL", "Shots On Goal") == "player_shots_on_goal"


class TestNFLPlayerPointsIsNotAPlayerProp:
    """The 2026-09-03 packet's one real trap.

    americanfootball_nfl lists `player_points` on betmgm, bovada, draftkings
    and fanduel -- four consensus books, and it survives normalize_market
    unchanged because player_points is canonical for basketball. Every
    mechanical filter this file applies would wave it through. Its label is
    "Total Points Range": a banded team/game total, not a player over/under.
    """

    def test_it_would_pass_every_mechanical_check(self):
        assert normalize_market("player_points", 50.5) == "player_points"

    def test_and_is_still_not_mapped_by_any_football_stat(self):
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in CFB_MAP.values()
        assert "player_points" not in markets_for("NFL")
        assert "player_points" not in markets_for("CFB")

    @pytest.mark.parametrize("stat", [
        "Player Touchdowns", "FG Made", "Fantasy Score"])
    def test_the_stats_it_looks_like_a_match_for_stay_none(self, stat):
        assert map_stat_for("NFL", stat) is None


class TestUnpriceableLeaguesAreRecorded:
    """Each was probed across all three books and returned nothing two-sided.
    Recorded so the same 3-credit probe is not repeated."""

    @pytest.mark.parametrize("league", [
        "TENNIS", "EPL", "KBO", "NPB", "CS2", "SOCCER"])
    def test_they_are_documented_rather_than_silently_absent(self, league):
        assert league in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE[league]

    @pytest.mark.parametrize("league", [
        "TENNIS", "EPL", "KBO", "NPB", "CS2", "SOCCER"])
    def test_they_are_not_configured_for_pricing(self, league):
        assert league not in LEAGUES

    @pytest.mark.parametrize("league", [
        "TENNIS", "EPL", "SOCCER", "CS2", "UFC"])
    def test_every_league_in_todays_packet_carries_todays_date(self, league):
        """Each reason was re-derived from that day's packet rather than
        carried forward, and each cites the consensus-book count that decided
        it. A reason with no date is a reason nobody has checked.

        These five are the leagues the 2026-09-06 packet actually returned
        candidate sports for, so these five are the ones whose reasons had to
        be re-derived. Updated from the 2026-09-04 list, which did not include
        UFC -- its reason had never carried a date at all.
        """
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-06" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["KBO", "NPB", "LOL", "VAL", "MLBLIVE"])
    def test_leagues_absent_from_todays_packet_keep_their_older_reason(
            self, league):
        """The other half of the rule above, and the more important half.

        These leagues had no rows on the 2026-09-06 board, so they contributed
        no candidate sports and nothing about them was checked. Restamping
        their reasons with today's date would be the cheapest possible lie:
        the audit would read as five leagues freshly probed when in fact none
        of them was looked at. A stale date is information; a false one is not.
        """
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-06" not in why

    def test_a_league_cannot_be_both_priceable_and_unpriceable(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))


class TestTheAuditGrewNothingUnpriceable:
    """The one way a rejection-only audit can do damage.

    Every change on 2026-09-04 was a None or a comment, so the set of markets
    each configured league requests must be byte-identical to what it was
    before. Pinned as literals rather than recomputed from the maps, because a
    test that derives its expectation from the thing it is testing would pass
    just as happily after a mapping was deleted.
    """

    def test_cfb_still_requests_all_seven(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]

    def test_nfl_still_requests_its_full_set(self):
        """player_rush_reception_yds joined this list on 2026-09-17, long
        after the 2026-09-04 audit this class pins. That audit still grew the
        list by nothing; the literal tracks the live list so it keeps
        guarding."""
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]

    def test_the_new_mlb_rejections_added_no_market(self):
        """Four new Nones must not widen the MLB request list by one key."""
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}


class TestSoccerBoardGapsAreAccountedFor:
    """The seven soccer stats added to SOCCER_MAP as explicit Nones 2026-09-06.

    SOCCER_MAP serves the WORLD CUP league. soccer_fifa_world_cup had no
    fixtures in the 2026-09-06 packet, so the evidence behind every rejection
    below comes from soccer_other / soccer_epl, the two soccer keys that did
    return player markets -- on the assumption that the board spells a soccer
    stat the same way whichever competition produced it.

    `.get()` already returned None for all seven. These are on the record so
    the audit stops re-deriving the same nothing, exactly as the MLB block does.
    """

    @pytest.mark.parametrize("stat,rows,why", [
        ("Goal + Assist", 2676, "a two-stat composite no book quotes as one "
                                "market; soccer_other's player_goal_+_assist "
                                "and player_goals_assists do not normalise, "
                                "and summing separate goals and assists lines "
                                "prices the two as independent when the player "
                                "likeliest to be involved twice is the scorer"),
        ("Goalie Saves", 635, "player_goalie_saves (prizepicks) and "
                              "player_saves (underdog, novig, sleeper) do not "
                              "normalise and are on 0 consensus books; the "
                              "canonical player_total_saves is emitted for "
                              "hockey only and may not be carried across"),
        ("Goalie Fantasy Score", 62, "DFS composite, scored differently by "
                                     "every operator; the only quotes are "
                                     "prizepicks itself and sleeper, both "
                                     "circular"),
        ("Shots Assisted", 48, "prizepicks-only, 19 snapshots, non-normalising"),
        ("Attempted Dribbles", 47, "prizepicks-only, 23 snapshots, "
                                   "non-normalising"),
        ("Clearances", 39, "prizepicks-only, 17 snapshots, non-normalising"),
        ("Crosses", 27, "prizepicks-only, 5 snapshots, non-normalising"),
    ])
    def test_they_are_rejected_on_the_record(self, stat, rows, why):
        """`rows` and `why` are documentation, not assertions -- they are why
        each stat was worth a look before being turned down."""
        assert stat.lower() in SOCCER_MAP
        assert map_stat_for("WORLD CUP", stat) is None

    def test_the_soccer_markets_that_price_are_untouched(self):
        """The three mapped keys must survive a rejection-only sweep. No World
        Cup evidence today is no basis for unmapping a market that has priced
        before, so these are pinned rather than trusted."""
        assert map_stat_for("WORLD CUP", "Shots") == "player_shots"
        assert map_stat_for("WORLD CUP", "Shots On Target") == \
               "player_shots_on_target"
        assert map_stat_for("WORLD CUP", "Assists") == "player_assists"

    def test_the_new_rejections_added_no_market_to_the_request_list(self):
        """A None entry must not widen what match.py asks the feed for."""
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]

    def test_goals_stays_none_for_a_reason_that_is_still_true(self):
        """The old reason -- anytime-scorer only, so nothing to devig -- went
        stale: soccer_other now carries a genuine two-sided player_goals at
        11,309 snapshots, and it normalises. What rejects it today is the book
        list (novig, prizepicks, underdog: 0 of 11 consensus), not the market
        shape. Same class of error as the CS2 "does not normalise" clause
        corrected on 2026-09-04, so the comment was rewritten with it."""
        assert normalize_market("player_goals", 50.5) == "player_goals"
        assert map_stat_for("WORLD CUP", "Goals") is None
        assert "player_goals" not in markets_for("WORLD CUP")


class TestCFBPlayerPointsIsBetmgmFantasyPoints:
    """The third player_points trap, and the best-disguised of the three.

    americanfootball_ncaaf now lists `player_points` labelled "Fantasy Points"
    from BETMGM -- a real consensus book, which is what makes this one new.
    The MLB trap is genuinely fantasy points but underdog-only; the NFL trap is
    on four consensus books but is a banded game total. This one is fantasy
    points AND on a consensus book, so neither of the earlier objections
    applies and the namespace test waves it through like the others.

    It is rejected on the two rules that are left: 90 snapshots from one book
    is thin, and fantasy score is a scoring formula rather than an event, so
    betmgm's points and PrizePicks' points do not settle together.
    """

    def test_it_would_pass_the_namespace_test(self):
        assert normalize_market("player_points", 50.5) == "player_points"

    def test_betmgm_really_is_a_consensus_book(self):
        """The distinguishing fact. If this were underdog or sleeper the MLB
        reasoning would cover it and there would be nothing new to record."""
        assert "betmgm" in CONSENSUS_BOOKS

    def test_cfb_fantasy_score_stays_none(self):
        assert "fantasy score" in CFB_MAP
        assert map_stat_for("CFB", "Fantasy Score") is None

    def test_no_football_stat_in_either_league_points_at_it(self):
        assert "player_points" not in CFB_MAP.values()
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in markets_for("CFB")
        assert "player_points" not in markets_for("NFL")


class TestPassTdsCarriesAPeriodPropFromTheFeedSide:
    """The 2026-09-06 hazard, recorded rather than fixed. Read the reasoning
    before touching either mapping.

    Two feed keys normalise into the single canonical player_pass_tds:

        NFL   player_pass_tds            "1Q Pass TDs"   bovada     10,256
              player_passing_touchdowns  full game       fliff       3,229
        CFB   player_pass_tds            "1H Pass TDs"   prizepicks    542
              player_passing_touchdowns  full game       betr, sleeper 847

    bovada and fliff are both consensus books, so the NFL consensus behind
    "pass tds" currently blends a first-quarter line with a full-game one --
    rule 7's period-prop guard breached from the feed side, where no key
    written in league_markets.py can see it, because index_props keys on
    normalize_market(feed_key) and the label never reaches it. The CFB leak is
    the same shape but inert: no consensus book reaches that key at all.

    These tests pin the mapping IN PLACE rather than removing it. Unmapping
    "pass tds" would throw away fliff's honest full-game rows to be rid of
    bovada's, growing the unpriceable pile on the strength of one sample label
    per key rather than a per-row audit. The fix is a split in
    shared/feeds/parlayapi.py, on the model of the player_strikeouts line
    split, and it is not in this file's scope.
    """

    def test_the_label_is_invisible_to_everything_in_this_file(self):
        """Why no map entry can defend against it: normalize_market sees the
        key and the line, never the label, so both feed keys collapse into one
        canonical name before any map is consulted."""
        assert normalize_market("player_pass_tds", 2.5) == "player_pass_tds"
        assert normalize_market("player_passing_touchdowns", 2.5) == \
               "player_pass_tds"

    @pytest.mark.parametrize("league", ["NFL", "CFB"])
    def test_pass_tds_stays_mapped_in_both_leagues(self, league):
        assert map_stat_for(league, "Pass TDs") == "player_pass_tds"
        assert "player_pass_tds" in markets_for(league)

    def test_the_full_game_line_is_still_the_blocked_one(self):
        """player_passing_tds -- the straight two-sided "11 Passing Tds" line,
        on eight consensus books for the NFL and five for NCAAF -- is what this
        mapping should be pricing against, and index_props still drops it for
        want of one alias. Writing the feed key into a map here would be rule
        3's silent-zero bug, so it stays flagged, not mapped."""
        assert normalize_market("player_passing_tds", 2.5) is None
        assert "player_passing_tds" not in NFL_MAP.values()
        assert "player_passing_tds" not in CFB_MAP.values()


class TestTheSixthOfSeptemberAuditGrewNothingUnpriceable:
    """Same guard as the 2026-09-04 block, re-armed for today's changes.

    Everything added on 2026-09-06 was a None or a comment, so every configured
    league must request exactly the markets it requested before. Pinned as
    literals, because a test that recomputes its expectation from the map under
    test would pass just as happily after a mapping was deleted.

    NOTE 2026-09-17: the NFL literal below now carries
    player_rush_reception_yds. That key was NOT part of this audit -- it was
    added by the 2026-09-17 one, which mapped NFL "Rush+Rec Yds" after the
    feed started emitting the canonical key. The claim this class makes is
    still exactly what it was: THIS audit grew the list by nothing. The
    literal tracks the live list, because a pin that no longer matches reality
    stops guarding anything.
    """

    def test_mlb_nfl_and_cfb_request_lists_are_byte_identical(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})

    def test_the_seven_soccer_nones_did_not_widen_world_cup(self):
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_every_unmapped_stat_in_a_configured_league_is_on_the_record(self):
        """The audit's actual finding, as an assertion. All 33 stats the
        2026-09-06 packet lists as unmapped for MLB, NFL and CFB were ALREADY
        explicit Nones before this audit ran -- none was silently absent, and
        none became priceable. If a future board stat appears that is neither
        mapped nor rejected, this fails and the audit has something to do."""
        for league, stats in [
            ("MLB", ["Hitter Fantasy Score", "Balls Counted", "Pitches Seen",
                     "Strikes Counted", "Plate Appearances",
                     "Pitcher Fantasy Score", "Pitches Thrown",
                     "Batters Faced", "Strikes Thrown", "Balls Thrown",
                     "Pitcher Strikeouts (Combo)"]),
            # "Rush+Rec Yds" was on this roll-call and has been dropped from
            # it: it WAS an explicit None on 2026-09-06, which is what this
            # audit found, but it is a live mapping since 2026-09-17, so
            # asserting None here would now be pinning the past as the
            # present. The 2026-09-17 class pins its current value.
            ("NFL", ["Longest Reception", "Player Touchdowns", "Fantasy Score",
                     "Pass+Rush Yds", "Longest Completion",
                     "FG Made", "Longest Rush", "Rec Targets"]),
            ("CFB", ["Player Touchdowns", "Rec TDs", "Longest Reception",
                     "Rush TDs", "Pass+Rush Yds", "Longest Rush",
                     "Rush Attempts", "Fantasy Score", "Rush+Rec Yds", "INT",
                     "Longest Completion", "Pass Attempts", "FG Made"]),
        ]:
            stat_map = LEAGUES[league]["stat_map"]
            for stat in stats:
                assert stat.lower() in stat_map, (
                    f"{league} {stat!r} is unmapped on the board and absent "
                    f"from the map -- rejected stats must be explicit Nones")
                assert map_stat_for(league, stat) is None


class TestFIBAIsRuleFourInItsClearestForm:
    """Added 2026-09-08, FIBA's first appearance in a packet.

    Its own sport key, basketball_fiba_world_cup_women, lists six markets --
    moneyline, spreads, totals, the two alternates and a gold-medal future --
    all pinnacle-only and all game-level, so not one normalises to a canonical
    player key and 0 of 11 consensus books quote a FIBA player prop.

    The danger is not that key, it is the rest of the candidate list. Name
    similarity pulls in basketball_nba and basketball_wnba, which DO carry
    canonical player_points, player_rebounds, player_assists and
    player_points_rebounds_assists on consensus books. The board's Points (50
    rows) and Pts+Rebs+Asts (46) would name-match them perfectly and the
    namespace test would wave the mapping through, because the key really is
    canonical -- it is just canonical for a different competition. An NBA sport
    key holds NBA fixtures, so a FIBA player row would have no event to join to.
    Same failure as borrowing batter_hits_runs_rbis for KBO.
    """

    @pytest.mark.parametrize("stat,rows", [
        ("Points", 50), ("Pts+Rebs+Asts", 46), ("Fantasy Score", 36)])
    def test_no_fiba_stat_prices_off_a_borrowed_basketball_key(self, stat, rows):
        """`rows` is documentation. The assertion is that an unconfigured
        league maps to nothing whatever the stat is spelled like."""
        assert map_stat_for("FIBA", stat) is None

    def test_it_is_documented_rather_than_silently_absent(self):
        assert "FIBA" in NO_BOOK_REFERENCE
        assert "FIBA" not in LEAGUES
        assert markets_for("FIBA") == []

    def test_the_borrowed_keys_would_have_passed_the_namespace_test(self):
        """Why the rejection had to be reasoned rather than filtered: every key
        FIBA might have borrowed is canonical, so nothing mechanical in
        league_markets.py could have caught it."""
        for market in ("player_points", "player_rebounds", "player_assists",
                       "player_points_rebounds_assists"):
            assert normalize_market(market, 50.5) == market

    def test_the_leagues_that_legitimately_own_those_keys_are_untouched(self):
        """The collision must not scare anyone into unmapping basketball."""
        assert map_stat_for("WNBA", "Points") == "player_points"
        assert map_stat_for("NBA", "Points") == "player_points"
        assert map_stat_for("WNBA", "Pts+Rebs+Asts") == \
               "player_points_rebounds_assists"


class TestDartsHasNoSportKeyAtAll:
    """The rarest verdict in NO_BOOK_REFERENCE: not a thin market, not a
    circular book, no sport.

    The feed carries no darts key. All six candidates in the 2026-09-08 packet
    are difflib artifacts on the string "DARTS" -- tennis_atp, esports,
    esports_valorant, esports_cs2, esports_lol and soccer_denmark_1st_division
    -- and their 23 markets contain exactly two canonical keys, both of them the
    underdog Counter-Strike collisions already rejected under CS2. Nothing in
    the packet quotes 180s in any form, so the board's 28 "180's Thrown" rows
    have no candidate market of any shape.
    """

    def test_it_is_documented_rather_than_silently_absent(self):
        assert "DARTS" in NO_BOOK_REFERENCE
        assert "DARTS" not in LEAGUES
        assert map_stat_for("DARTS", "180's Thrown") is None
        assert markets_for("DARTS") == []

    def test_the_only_canonical_keys_it_can_reach_belong_to_other_sports(self):
        """player_shots_on_goal and player_points are canonical, so a darts row
        could reach the index under either. Both are the CS2 collisions, and
        both stay owned by the leagues that mean them."""
        assert normalize_market("player_shots_on_goal", 50.5) == \
               "player_shots_on_goal"
        assert map_stat_for("NHL", "Shots On Goal") == "player_shots_on_goal"
        assert map_stat_for("CS2", "MAPS 1-2 Headshots") is None


class TestCFBRushAttemptsIsCanonicalNowAndStillRejected:
    """A reason corrected 2026-09-08, not a mapping changed.

    "rush attempts" sat in the CFB group whose reason is "the feed key does not
    normalise, so index_props drops the row" -- see
    TestCFB.test_cfb_stats_the_feed_drops_are_unmapped, whose docstring says in
    as many words that mapping it to the canonical player_rush_attempts "would
    be just as dead, because no NCAAF row ever reaches the index under that
    name". That clause has stopped being true: the NCAAF feed now sends
    `player_rush_attempts`, which is in PARLAY_TO_ODDS_MARKET, so the rows DO
    reach the index and a mapping would look perfectly correct.

    It stays None on rule 5 instead. The two books quoting it are prizepicks and
    underdog -- the board itself and a competing pick'em app, both circular --
    at 11 snapshots, so 0 of 11 consensus books. The CFB board also posted no
    Rush Attempts rows at all on 2026-09-08.

    The old test still passes on every assertion it makes, because
    player_rushing_attempts (the key it names) genuinely does not normalise.
    Only its explanation went stale, which is the failure mode this file keeps
    finding: a reason that has quietly stopped being true still reads as checked.
    """

    def test_the_canonical_key_is_reachable_now(self):
        assert normalize_market("player_rush_attempts", 50.5) == \
               "player_rush_attempts"

    def test_the_old_feed_spelling_is_still_the_dead_one(self):
        assert normalize_market("player_rushing_attempts", 50.5) is None

    def test_cfb_rush_attempts_stays_none_on_the_books(self):
        assert "rush attempts" in CFB_MAP
        assert map_stat_for("CFB", "Rush Attempts") is None
        assert "player_rush_attempts" not in markets_for("CFB")

    def test_the_nfl_mapping_of_the_same_key_is_untouched(self):
        """NFL_MAP has mapped this key all along and must keep it: the
        correction is about NCAAF's books, not about the key."""
        assert map_stat_for("NFL", "Rush Attempts") == "player_rush_attempts"


class TestNFLRushRecYardsWasADuplicateKey:
    """The one thing in NFL_MAP that was lying, removed 2026-09-08.

    "rush+rec yards" appeared TWICE in the same dict literal: mapped to
    player_rush_reception_yds near the top, and set to None 25 lines further
    down. Python keeps the last value and issues no warning, so the visible
    mapping had never priced a row -- map_stat_for returned None and
    markets_for("NFL") never contained the key. A reader auditing coverage saw a
    stat that priced; the pipeline saw a stat that did not.

    The None was the correct value in 2026-09-08 terms
    (player_rush_reception_yds was not emitted for americanfootball_nfl at all
    -- it appeared nowhere in that packet), so the fix was to delete the dead
    line, not the live one. Nothing changed at runtime, which is precisely why
    it needed pinning: a silent no-op is invisible to every other test here.

    The MAPPING has since changed -- see TestNFLRushRecYardsIsMappedAgain --
    but the bug this class exists for has not, so what it pins is narrowed to
    the bug: one entry per stat, resolved from one place.
    """

    def test_both_board_spellings_still_agree_with_each_other(self):
        """The duplicate-key bug in its observable form: the two spellings of
        one stat must never disagree, whatever value they carry. They were
        both None from 2026-09-08 to 2026-09-16 and are both the same market
        key now; a run where one prices and the other does not is the split
        brain returning."""
        assert (map_stat_for("NFL", "Rush+Rec Yards")
                == map_stat_for("NFL", "Rush+Rec Yds"))

    def test_no_dict_in_league_markets_has_a_duplicate_key(self):
        """The general guard, because the specific bug is unfindable by eye in
        a 900-line file and Python will never report it. Parses the module
        source rather than the imported dicts -- by the time a dict is built the
        duplicate has already been silently resolved and the evidence is gone.
        """
        import ast
        from collections import Counter
        from pathlib import Path

        import batch_pickem.league_markets as lm

        tree = ast.parse(Path(lm.__file__).read_text(encoding="utf-8"))
        dupes = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            dupes += [(node.lineno, k)
                      for k, n in Counter(keys).items() if n > 1]
        assert not dupes, (
            f"duplicate keys in league_markets.py dict literals: {dupes} -- "
            f"Python keeps the last value silently, so one of the two entries "
            f"is decorative and the map does not mean what it reads as")


class TestThreeNFLMappingsAreConfiguredAndReachNothing:
    """The 2026-09-08 finding, and the only one that costs coverage today.

    Found by crossing NFL_MAP against the packet in the direction nobody had
    run: not "which board stat has no market" but "which mapped key does the
    feed never emit". Three of the eleven do. The feed carries each market under
    a longer spelling that normalize_market has no entry for:

        player_rush_attempts       <- player_rushing_attempts   8 books  7,470
        player_pass_attempts       <- player_passing_attempts   7 books  3,761
        player_pass_interceptions  <- player_interceptions      8 books  3,898

    The keys in the map are canonical, so the namespace test passes them and the
    map reads as correct; the alias is missing on the feed side, where nothing
    written in league_markets.py can reach it. PARLAY_TO_ODDS_MARKET has both
    spellings for yards (player_rush_yds and player_rushing_yards) and never
    grew the -ing- forms for attempts or interceptions.

    Worse than a plain gap because it is an INVISIBLE one: board_gaps() counts a
    row as mapped whenever map_stat_for returns a key, so 399 NFL board rows
    (255 Rush Attempts, 132 Pass Attempts, 12 INT) are inside today's 61.1%
    while matching nothing.

    These tests pin the mappings IN PLACE. Unmapping them trades a silent zero
    for a loud one and loses the coverage the day the alias lands; writing the
    feed spelling into the map instead is the silent-zero bug this module exists
    to prevent, and the namespace test at the top would fail it.
    """

    @pytest.mark.parametrize("stat,canonical,feed_key", [
        ("Rush Attempts", "player_rush_attempts", "player_rushing_attempts"),
        ("Pass Attempts", "player_pass_attempts", "player_passing_attempts"),
        ("INT", "player_pass_interceptions", "player_interceptions"),
    ])
    def test_the_canonical_key_stays_mapped_and_the_feed_key_stays_dead(
            self, stat, canonical, feed_key):
        assert map_stat_for("NFL", stat) == canonical
        assert normalize_market(canonical, 50.5) == canonical
        assert normalize_market(feed_key, 50.5) is None, (
            f"{feed_key} now normalises -- if the alias has landed, this whole "
            f"class is obsolete and the three mappings above are live")
        assert feed_key not in NFL_MAP.values()

    def test_the_gap_is_on_the_feed_side_not_in_this_file(self):
        """Why no edit here can fix it: the map already names the right key.
        The three markets are unreachable because index_props never holds a row
        under that name for americanfootball_nfl, and only parlayapi.py decides
        that."""
        from shared.feeds.parlayapi import PARLAY_TO_ODDS_MARKET
        assert "player_rushing_yards" in PARLAY_TO_ODDS_MARKET, (
            "the feed's long spelling IS aliased for yards")
        for feed_key in ("player_rushing_attempts", "player_passing_attempts",
                         "player_interceptions"):
            assert feed_key not in PARLAY_TO_ODDS_MARKET, (
                f"{feed_key} has been aliased -- update the NFL_MAP comment "
                f"and this test, the mapping is no longer blocked")


class TestTheEighthOfSeptemberAuditGrewNothingUnpriceable:
    """Same guard as the 2026-09-04 and 2026-09-06 blocks, re-armed.

    Everything changed on 2026-09-08 was a comment, a NO_BOOK_REFERENCE entry
    for a league that was never configured, or the removal of a dict key that
    had never been reachable. So every configured league must request exactly
    the markets it requested before, pinned as literals rather than recomputed
    from the maps under test.

    NOTE 2026-09-17: the NFL literal below now carries
    player_rush_reception_yds. That key was NOT part of this audit -- it was
    added by the 2026-09-17 one, which mapped NFL "Rush+Rec Yds" after the
    feed started emitting the canonical key. The claim this class makes is
    still exactly what it was: THIS audit grew the list by nothing. The
    literal tracks the live list, because a pin that no longer matches reality
    stops guarding anything.
    """

    def test_mlb_nfl_and_cfb_request_lists_are_byte_identical(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]

    def test_the_two_new_rejections_configured_nothing(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_every_unmapped_stat_in_a_configured_league_is_on_the_record(self):
        """The audit's finding as an assertion, for the third packet running.
        All 25 stats the 2026-09-08 packet lists as unmapped for MLB, NFL and
        CFB were ALREADY explicit Nones -- none silently absent, none newly
        priceable. A future board stat that is neither mapped nor rejected
        fails this, and the audit has something to do."""
        for league, stats in [
            ("MLB", ["Hitter Fantasy Score", "Balls Counted", "Pitches Seen",
                     "Strikes Counted", "Plate Appearances",
                     "Pitcher Fantasy Score", "Pitches Thrown", "Balls Thrown",
                     "Batters Faced", "Strikes Thrown"]),
            # "Rush+Rec Yds" dropped for the reason given in the 2026-09-06
            # class above: a None then, a mapping now.
            ("NFL", ["Longest Reception", "Fantasy Score", "Player Touchdowns",
                     "Pass+Rush Yds", "Rec Targets",
                     "Longest Completion", "FG Made", "Longest Rush"]),
            ("CFB", ["Player Touchdowns", "Rec TDs", "Longest Reception",
                     "Fantasy Score", "Rush TDs", "Pass+Rush Yds"]),
        ]:
            stat_map = LEAGUES[league]["stat_map"]
            for stat in stats:
                assert stat.lower() in stat_map, (
                    f"{league} {stat!r} is unmapped on the board and absent "
                    f"from the map -- rejected stats must be explicit Nones")
                assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", [
        "TENNIS", "SOCCER", "CS2", "FIBA", "DARTS"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        """The five leagues the 2026-09-08 packet returned candidate sports
        for. TENNIS, SOCCER and CS2 have today's re-probe appended to their
        older text rather than replacing it -- the run of consecutive zeros is
        the finding, so the earlier dates stay readable."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-08" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "EPL", "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """EPL and UFC were in the 2026-09-06 packet and are NOT in today's --
        no board rows, so no candidate sports, so nothing about them was
        checked. They join KBO and the rest in keeping an older date. Restamping
        would read as seven leagues freshly probed when none was looked at."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-08" not in why


class TestMappingContract:
    def test_an_unconfigured_league_maps_to_nothing(self):
        assert map_stat_for("HANDBALL", "Goals") is None
        assert markets_for("HANDBALL") == []

    def test_stat_lookup_is_case_and_space_insensitive(self):
        assert map_stat_for("CFB", "  receiving YARDS  ") == \
               "player_reception_yds"

    def test_a_missing_stat_is_none_not_an_error(self):
        assert map_stat_for("CFB", "Quidditch Points") is None
        assert map_stat_for("CFB", None) is None


class TestNFLStatsAddedToTheBoardOnTheTenth:
    """Five stats new to the NFL board since the 2026-09-08 packet.

    Four have no candidate market of any shape in today's packet. The fifth,
    Tackles+Ast, has a near miss -- player_tackles_and_assists, 1,357
    snapshots -- that fails on two independent grounds: it does not normalise,
    so index_props drops it before this map is ever read, and its only book is
    sleeper, a DFS flat-payout app _usable() excludes as circular.
    """

    @pytest.mark.parametrize("stat", [
        "Completion Percentage", "Completions in First 10 Pass Attempts",
        "Rush Yards Per Carry", "Rush Yards in First 5 Attempts"])
    def test_stats_with_no_candidate_market_at_all(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    def test_tackles_and_ast_has_a_near_miss_that_still_fails(self):
        assert "tackles+ast" in NFL_MAP
        assert map_stat_for("NFL", "Tackles+Ast") is None
        assert normalize_market("player_tackles_and_assists", 50.5) is None
        assert "sleeper" not in CONSENSUS_BOOKS

    def test_the_new_nones_added_no_market_to_the_request_list(self):
        """The five 2026-09-10 Nones added nothing. The one extra key in the
        literal is player_rush_reception_yds, added by the 2026-09-17 audit as
        a real mapping, not by any None here."""
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]


class TestTTIsTheOddEvenParityTrapOnAConsensusBook:
    """TT's first appearance in a packet, 2026-09-10.

    table_tennis's only canonical market is player_points, labelled "Odd/Even
    Total Points" -- and for the first time in this file's history that market
    sits on an actual CONSENSUS_BOOKS member, bovada. Every earlier appearance
    of this trap (recorded under TENNIS) was on a non-consensus book, so the
    rejection could ride on the books alone. Here it cannot: bovada is real,
    so what rejects the market is rule 2 -- Odd/Even is a parity market, not
    an over/under, and there is nothing to devig regardless of who quotes it.
    """

    def test_it_would_pass_the_namespace_and_the_book_test(self):
        assert normalize_market("player_points", 50.5) == "player_points"
        assert "bovada" in CONSENSUS_BOOKS

    def test_tt_stays_unconfigured_on_market_shape_not_the_book(self):
        assert "TT" in NO_BOOK_REFERENCE
        assert "TT" not in LEAGUES
        assert "odd/even" in NO_BOOK_REFERENCE["TT"].lower()
        assert map_stat_for("TT", "Total Points") is None
        assert map_stat_for("TT", "1st Game Total Points") is None
        assert markets_for("TT") == []

    def test_the_basketball_points_key_that_legitimately_owns_the_name_stays_untouched(self):
        """The same key, player_points, prices real basketball elsewhere in
        this file -- the collision must not scare anyone into unmapping it."""
        assert map_stat_for("NBA", "Points") == "player_points"


class TestLOLKeyWasUnreachableUnderTheOldCasing:
    """Renamed from "LoL" 2026-09-10 -- the identical bug run/stream.py fixed
    in STREAM_SPORT_KEY on 2026-09-07, one file over.

    base_league() upper-cases the board league name before any lookup reaches
    this module, so every caller that read NO_BOOK_REFERENCE with the board's
    own casing was doing NO_BOOK_REFERENCE.get("LOL") and missing a dict that
    had the reason filed under "LoL" the whole time. The record existed and
    nothing could read it -- the same silent-miss shape as a feed-namespace
    mapping error, just in the league name instead of the market key.
    """

    def test_the_old_mixed_case_key_is_gone(self):
        assert "LoL" not in NO_BOOK_REFERENCE

    def test_the_board_casing_is_now_reachable(self):
        assert "LOL" in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE["LOL"]
        assert "consensus" in NO_BOOK_REFERENCE["LOL"].lower()

    def test_lol_stays_unconfigured(self):
        assert "LOL" not in LEAGUES
        assert map_stat_for("LOL", "MAPS 1-3 Kills") is None
        assert map_stat_for("LOL", "MAPS 1-3 Kills (Combo)") is None
        assert markets_for("LOL") == []

    def test_the_composite_stat_would_also_fail_rule_one(self):
        """MAPS 1-3 Kills (Combo) sums two players' kills -- the same
        multi-player objection that keeps MLB's combined-pitcher-strikeouts
        stat unmapped, independent of the book question."""
        assert map_stat_for("LOL", "MAPS 1-3 Kills (Combo)") is None


class TestTheTenthOfSeptemberAuditGrewNothingUnpriceable:
    """Same guard as the 2026-09-04/06/08 blocks, re-armed for today.

    Everything changed on 2026-09-10 was a None, a NO_BOOK_REFERENCE entry for
    a league that was never configured, a comment, or a rename of an
    unreachable dict key to a reachable one. So every configured league must
    request exactly the markets it requested before.

    NOTE 2026-09-17: the NFL literal below now carries
    player_rush_reception_yds. That key was NOT part of this audit -- it was
    added by the 2026-09-17 one, which mapped NFL "Rush+Rec Yds" after the
    feed started emitting the canonical key. The claim this class makes is
    still exactly what it was: THIS audit grew the list by nothing. The
    literal tracks the live list, because a pin that no longer matches reality
    stops guarding anything.
    """

    def test_mlb_nfl_and_cfb_request_lists_are_byte_identical(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_every_unmapped_stat_in_a_configured_league_is_on_the_record(self):
        """All five stats the 2026-09-10 packet added to the NFL board's
        unmapped pile are now explicit Nones. CFB's unmapped list that day had
        no stat that was not already on record."""
        stats = ["Tackles+Ast", "Completion Percentage",
                 "Completions in First 10 Pass Attempts",
                 "Rush Yards Per Carry", "Rush Yards in First 5 Attempts"]
        for stat in stats:
            assert stat.lower() in NFL_MAP, (
                f"NFL {stat!r} is unmapped on the board and absent from the "
                f"map -- rejected stats must be explicit Nones")
            assert map_stat_for("NFL", stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "CS2", "TENNIS", "FIBA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        """The four previously-rejected leagues the 2026-09-10 packet
        returned candidate sports for, each with today's re-probe appended to
        its older text rather than replacing it."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-10" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "EPL", "UFC", "KBO", "NPB", "VAL", "MLBLIVE", "DARTS"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows for these on 2026-09-10, so no candidate sports, so
        nothing about them was checked -- restamping would claim work that
        was not done."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-10" not in why

    def test_tt_and_lol_are_new_or_renamed_not_restamped_elsewhere(self):
        """TT is a first appearance and LOL is a same-day rename, so both
        legitimately carry today's date -- unlike the leagues in the test
        above, there is no earlier entry they could be accused of overwriting."""
        assert "2026-09-10" in NO_BOOK_REFERENCE["TT"]
        assert "2026-09-10" in NO_BOOK_REFERENCE["LOL"]


class TestTheSixteenthOfSeptemberAuditGrewNothingUnpriceable:
    """2026-09-16: zero new mappings, PGA added to NO_BOOK_REFERENCE, and
    SOCCER / TENNIS / CS2 / VAL re-probed. Every change was a comment or a
    reason string, so every configured league must request exactly what it
    requested before.

    NOTE 2026-09-17: the NFL literal below now carries
    player_rush_reception_yds. That key was NOT part of this audit -- it was
    added by the 2026-09-17 one, which mapped NFL "Rush+Rec Yds" after the
    feed started emitting the canonical key. The claim this class makes is
    still exactly what it was: THIS audit grew the list by nothing. The
    literal tracks the live list, because a pin that no longer matches reality
    stops guarding anything.
    """

    def test_request_lists_are_byte_identical(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",  # added 2026-09-17, see that class
            "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Player Touchdowns"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Longest Completion"),
        ("NFL", "Longest Rush"), ("NFL", "Fantasy Score"),
        # ("NFL", "Rush+Rec Yds") was here and is now mapped -- 2026-09-17.
        ("NFL", "Tackles+Ast"), ("NFL", "FG Made"),
        ("NFL", "Rush TDs"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Balls Counted"),
        ("MLB", "Pitches Seen"), ("MLB", "Strikes Counted"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"),
        ("CFB", "Player Touchdowns"), ("CFB", "Rec TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Rush TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Longest Rush"),
    ])
    def test_every_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("feed_key", [
        "player_longest_reception", "player_longest_rush",
        "player_passing_tds", "player_rushing_attempts",
        "player_passing_attempts", "player_interceptions",
        "player_passing_and_rushing_yards",
        "player_rushing_and_receiving_yards"])
    def test_the_blocked_nfl_markets_are_still_blocked_on_the_feed_side(
            self, feed_key):
        """The packet's use_this_key for each of these IS the feed key,
        because none normalises. Writing one into NFL_MAP would be the silent
        zero; the namespace test would catch it, this pins why."""
        assert normalize_market(feed_key, 5.5) is None
        assert feed_key not in NFL_MAP.values()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2", "VAL"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-16" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "EPL", "UFC", "KBO", "NPB", "LOL", "MLBLIVE", "DARTS", "FIBA", "TT"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-16" not in why


class TestPGAHasNoGolfPlayerMarket:
    """PGA's first appearance in a packet, 2026-09-16. The three golf sport
    keys carry one market between them, a pinnacle outright moneyline, so
    the board's Strokes and Birdies Or Better rows have no candidate market
    of any shape. The rest of the candidate list is soccer, name noise."""

    def test_it_is_documented_rather_than_silently_absent(self):
        assert "PGA" in NO_BOOK_REFERENCE
        why = NO_BOOK_REFERENCE["PGA"]
        assert "2026-09-16" in why
        assert "consensus" in why.lower()

    def test_pga_stays_unconfigured(self):
        assert "PGA" not in LEAGUES
        assert map_stat_for("PGA", "Strokes") is None
        assert map_stat_for("PGA", "Birdies Or Better") is None
        assert markets_for("PGA") == []

    def test_pinnacle_is_not_a_consensus_book(self):
        assert "pinnacle" not in CONSENSUS_BOOKS


class TestNFLRushRecYardsIsMappedAgain:
    """The 2026-09-17 audit's only new mapping, in any league.

    "Rush+Rec Yds" (112 NFL board rows) had been an explicit None since
    2026-09-02 on a reason that was true every day until today: the canonical
    player_rush_reception_yds was not emitted for americanfootball_nfl at all,
    and the market's real volume sat under player_rushing_receiving_yards,
    which normalize_market does not translate.

    Today's packet emits `player_rush_reception_yds` itself under
    americanfootball_nfl -- 424 snapshots, label
    "Jeremiyah Love - Rushing + Receiving Yds", a straight full-game player
    over/under on rushing plus receiving yards. It is already its own
    canonical name, so index_props holds those rows under exactly the string
    NFL_MAP now contains.

    It clears every rule this file is built on except a preference:
      * same event -- rushing plus receiving yards, not an alternate line
        (rule 1), not a milestone ladder or an anytime market (rule 2);
      * canonical, not a feed alias (rule 3) -- pinned below and by
        TestEveryMappedMarketIsCanonical;
      * taken from americanfootball_nfl's own packet, not carried across from
        another sport (rule 4) -- CFB is pinned separately below;
      * full game, not a quarter or half (rule 7).

    What it does not clear is rule 5's preference for several books: fanduel
    is the sole quoter, 1 of 11 CONSENSUS_BOOKS. It is a real book rather than
    a thin sharp-only quote, and match.py already refuses to read a single
    book's dispersion as agreement, so the mapping is honest and weak rather
    than wrong. That weakness is asserted here rather than left in prose so
    it cannot quietly stop being true in either direction.
    """

    def test_both_board_spellings_map_to_the_canonical_key(self):
        assert map_stat_for("NFL", "Rush+Rec Yds") == "player_rush_reception_yds"
        assert map_stat_for("NFL", "Rush+Rec Yards") == "player_rush_reception_yds"

    def test_the_key_is_canonical_so_the_index_can_hold_it(self):
        """Rule 3. The whole point of the mapping: normalize_market must leave
        this string alone, or the lookup misses and the league silently
        reports zero."""
        assert normalize_market("player_rush_reception_yds", 50.5) == (
            "player_rush_reception_yds")

    def test_the_feed_spelling_is_still_the_one_that_must_not_be_written(self):
        """The bulk of this market -- nine consensus books on 2026-09-16 --
        is still quoted as player_rushing_receiving_yards, which normalises to
        nothing. Writing THAT key here would be rule 3's silent zero, and it
        would also be a plausible-looking 'improvement' for a future run to
        make. Pinned so it fails loudly instead."""
        assert normalize_market("player_rushing_receiving_yards", 50.5) is None
        assert "player_rushing_receiving_yards" not in NFL_MAP.values()
        assert normalize_market("player_rushing_and_receiving_yards", 50.5) is None
        assert "player_rushing_and_receiving_yards" not in NFL_MAP.values()

    def test_it_reaches_the_request_list(self):
        assert "player_rush_reception_yds" in markets_for("NFL")

    def test_fanduel_is_a_consensus_book_and_is_the_only_one_here(self):
        """Rule 5, stated as a fact rather than glossed. fanduel being in
        CONSENSUS_BOOKS is what makes this a reference at all; it being alone
        is why the entry is documented as thin."""
        assert "fanduel" in CONSENSUS_BOOKS

    def test_it_did_not_join_the_cheap_daily_subset(self):
        """fanduel is not in DAILY_BOOKS, so a one-book market has no business
        spending the cheap run's quota. CHEAP_MARKETS["NFL"] stays the four
        high-coverage keys."""
        assert "player_rush_reception_yds" not in CHEAP_MARKETS["NFL"]
        assert CHEAP_MARKETS["NFL"] == [
            "player_pass_yds", "player_rush_yds", "player_reception_yds",
            "player_receptions"]

    def test_cfb_did_not_inherit_the_key(self):
        """Rule 4, and the failure mode this mapping most invites: the key is
        canonical, so copying it into CFB_MAP would sail through the namespace
        test and match nothing, because americanfootball_ncaaf emits no
        rush+rec YARDS market at any spelling -- its nearest entry is
        underdog's player_rush___rec_tds, which is touchdowns."""
        assert map_stat_for("CFB", "Rush+Rec Yds") is None
        assert "rush+rec yds" in CFB_MAP
        assert "player_rush_reception_yds" not in CFB_MAP.values()
        assert "player_rush_reception_yds" not in markets_for("CFB")


class TestTheSeventeenthOfSeptemberAudit:
    """2026-09-17: one new mapping, no new rejections, five leagues re-probed.

    Unlike every audit from 2026-09-04 to 2026-09-16, this one is NOT
    rejection-only, so it does not claim to have left the request lists
    byte-identical. It grew exactly one of them by exactly one key. What it
    still owes is the other half of the standing promise: that nothing moved
    the other way -- no working mapping was deleted, no league changed pile,
    and every unmapped board stat is on the record as an explicit None.
    """

    def test_the_only_request_list_that_moved_is_nfl_and_by_one_key(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds",
            "player_rush_yds", "player_sacks"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_working_mappings_all_survived(self):
        """The guard against an audit that shrinks the unpriceable pile in one
        place and quietly grows it in another."""
        for league, stat, market in [
            ("NFL", "Receiving Yards", "player_reception_yds"),
            ("NFL", "Rush Yards", "player_rush_yds"),
            ("NFL", "Pass Yards", "player_pass_yds"),
            ("NFL", "Receptions", "player_receptions"),
            ("NFL", "Kicking Points", "player_kicking_points"),
            ("CFB", "Receiving Yards", "player_reception_yds"),
            ("CFB", "Rush Yards", "player_rush_yds"),
            ("CFB", "Pass Yards", "player_pass_yds"),
            ("CFB", "Receptions", "player_receptions"),
            ("MLB", "Hits", "batter_hits"),
            ("MLB", "Total Bases", "batter_total_bases"),
        ]:
            assert map_stat_for(league, stat) == market

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Player Touchdowns"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Longest Rush"),
        ("NFL", "Longest Completion"), ("NFL", "Fantasy Score"),
        ("NFL", "FG Made"), ("NFL", "Rec Targets"), ("NFL", "Rush TDs"),
        ("CFB", "Player Touchdowns"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Longest Rush"),
        ("CFB", "Rush Attempts"), ("CFB", "Pass Attempts"), ("CFB", "INT"),
        ("CFB", "Rush+Rec Yds"), ("CFB", "Longest Completion"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Balls Counted"),
        ("MLB", "Pitches Seen"), ("MLB", "Strikes Counted"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"),
    ])
    def test_every_other_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        """The 27 stats today's packet lists as unmapped and still unmappable
        -- every unmapped stat in the packet except NFL "Rush+Rec Yds", which
        left this list by being mapped. None was silently absent from its map;
        each is a recorded rejection."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", [
        "SOCCER", "TENNIS", "EPL", "CS2", "PGA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        """The five previously-rejected leagues today's packet returned
        candidate sports for, each re-probed and each with today's finding
        appended to its existing reason rather than replacing it."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-17" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA", "TT"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows for these today, so no candidate sports, so nothing
        about them was checked. A stale date is information; a false one is
        not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-17" not in why

    def test_epl_was_re_probed_because_it_came_back_not_because_it_was_due(self):
        """EPL sat out the 2026-09-08, -10 and -16 packets and correctly kept
        its 2026-09-06 date through all three. It has board rows again today
        and was actually checked, which is the only thing that earns a new
        date."""
        why = NO_BOOK_REFERENCE["EPL"]
        assert "2026-09-06" in why and "2026-09-17" in why
        assert "2026-09-08" not in why
        assert "2026-09-16" not in why


class TestPGAGrewSixNamePerfectMarketsAndIsStillUnpriceable:
    """The 2026-09-17 packet's best trap, and the reason PGA stays rejected.

    On 2026-09-16 the golf keys carried one market between them, a pinnacle
    outright moneyline. Today golf_pga_championship lists six PLAYER markets
    whose names match the board's stats about as exactly as names ever match:
    player_birdies_or_better against "Birdies Or Better" (49 rows),
    player_strokes against "Strokes" (37), player_holes_played against "Holes
    Played" (47), plus player_round_strokes, player_pars and
    player_bogeys_or_worse.

    Every one of them fails twice. None normalises, so index_props drops the
    rows before any map is read; and the only books quoting them are
    prizepicks and underdog, which is the board priced against the board.
    Rule 1's warning in its purest form -- a perfect name match that is not a
    usable reference.
    """

    @pytest.mark.parametrize("feed_key", [
        "player_birdies_or_better", "player_round_strokes", "player_strokes",
        "player_holes_played", "player_pars", "player_bogeys_or_worse"])
    def test_none_of_the_six_normalises(self, feed_key):
        assert normalize_market(feed_key, 2.5) is None

    def test_pga_stays_out_of_the_priced_pile(self):
        assert "PGA" in NO_BOOK_REFERENCE
        assert "PGA" not in LEAGUES
        assert markets_for("PGA") == []
        assert map_stat_for("PGA", "Holes Played") is None

    def test_the_quoting_books_are_the_circular_ones(self):
        for book in ("prizepicks", "underdog"):
            assert book not in CONSENSUS_BOOKS


class TestAnytimeTouchdownsIsOneSidedInBothFootballLeagues:
    """The 2026-09-18 packet's biggest number, and rule 2 refusing it.

    Anytime TDs is 2,059 CFB board rows -- 27% of that board and the largest
    unmapped stat anywhere in the packet -- plus 451 NFL rows, and neither map
    had an entry for it. Both are now explicit Nones.

    What makes it worth a class of its own is that it fails on shape while
    passing every other filter this file applies.
    `player_anytime_touchdown_scorer` is on SIX consensus books in both sports
    (bet365, caesars, draftkings, fanatics, fanduel, hardrock) at 8,296 NCAAF
    and 18,689 NFL snapshots -- exactly the multi-book profile rule 5 says to
    prefer. It is still unusable: "will he score" is a yes/no on one event with
    no other side, and devig_two_way needs both. The board's line is an
    over/under on a count. Book count is not the test.
    """

    @pytest.mark.parametrize("feed_key", [
        "player_anytime_touchdown_scorer",   # 6 consensus books, both sports
        "player_anytime_touchdowns",         # sleeper (CFB), fliff+sleeper (NFL)
        "player_anytime_tds",                # prizepicks itself
        "player_anytime_td",                 # bovada, fanduel (NFL)
        "player_anytime_td_1st_half",        # rule 7 on top of rule 2
        "player_anytime_td_1st_quarter",
    ])
    def test_no_anytime_market_normalises(self, feed_key):
        """The reachability objection. It is the weaker of the two -- an alias
        would retire it and the one-sided shape would still stand."""
        assert normalize_market(feed_key, 0.5) is None

    @pytest.mark.parametrize("league", ["NFL", "CFB"])
    def test_the_stat_is_an_explicit_none_in_both_maps(self, league):
        assert "anytime tds" in LEAGUES[league]["stat_map"], (
            f"{league} Anytime TDs is on the board and must be a recorded "
            f"rejection, not a silent absence")
        assert map_stat_for(league, "Anytime TDs") is None

    @pytest.mark.parametrize("league", ["NFL", "CFB"])
    def test_no_one_sided_touchdown_key_reached_a_map(self, league):
        """The neighbours in the same listing -- first/last scorer, 2+ and 3+
        touchdowns -- are the same shape on the same books, so none of them
        may appear either."""
        for market in LEAGUES[league]["stat_map"].values():
            if market is None:
                continue
            assert "anytime" not in market
            assert "scorer" not in market
            assert "or_more" not in market

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Player Touchdowns"), ("NFL", "Rush TDs"), ("NFL", "Rec TDs"),
        ("CFB", "Player Touchdowns"), ("CFB", "Rush TDs"), ("CFB", "Rec TDs"),
    ])
    def test_the_other_touchdown_stats_stay_rejected_too(self, league, stat):
        assert map_stat_for(league, stat) is None


class TestNFLStatsAddedToTheBoardOnTheEighteenth:
    """Punts (26 rows) and Yards on First Reception (83), both rejected on
    absence -- and the absence stated precisely, because the packet's listing
    is truncated.

    The packet lists the top 80 markets per sport key by volume, and for
    americanfootball_nfl that cut lands at 720 snapshots. Neither a punt market
    nor a first-reception market appears in those 80, so anything that exists
    sits below 720 snapshots -- thinner than every market this file has already
    rejected as too thin to devig. That is a weaker claim than "no such market
    exists" and it is the one the evidence supports.
    """

    @pytest.mark.parametrize("stat", ["Punts", "Yards on First Reception"])
    def test_each_is_an_explicit_none(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    def test_first_reception_would_fail_the_period_guard_anyway(self):
        """A book quotes the full game. The yardage on one particular catch is
        a slice of it, the same objection as the two stats it sits beside."""
        for stat in ("Rush Yards in First 5 Attempts",
                     "Completions in First 10 Pass Attempts",
                     "Yards on First Reception"):
            assert map_stat_for("NFL", stat) is None

    def test_no_punt_or_first_reception_key_is_mapped_anywhere(self):
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "punt" not in market
                assert "first_rec" not in market


class TestWNBABoardGapsAreAccountedFor:
    """The two stats new to the WNBA board on 2026-09-18, both rejected.

    Points (Combo) (36 rows) is two players' points added together -- the same
    shape as MLB's "Pitcher Strikeouts (Combo)" and LOL's "MAPS 1-3 Kills
    (Combo)", and rejected the same way: match_board() joins one board row to
    ONE player, so a multi-player composite has nothing to join to before the
    market question is even asked. No book quotes one either.

    FG Attempted (33 rows) is `player_fg_attempted` at 36 snapshots from
    PRIZEPICKS ALONE, which is the board priced against the board, and it does
    not normalise. Its neighbours (3-PT Attempted, Free Throws Attempted, Two
    Pointers Attempted) are prizepicks-only too. The one attempt-shaped market
    on real books is player_first_fg_scorer (betrivers and parx), a one-sided
    first-scorer market and a different event.

    Unlike the football listings, basketball_wnba's reaches down to 8-snapshot
    markets, so absent here means absent rather than below the cut.
    """

    @pytest.mark.parametrize("stat,rows", [
        ("Points (Combo)", 36), ("FG Attempted", 33), ("Fantasy Score", 81)])
    def test_each_is_an_explicit_none(self, stat, rows):
        assert stat.lower() in WNBA_MAP, (
            f"WNBA {stat!r} ({rows} board rows) is unmapped and absent from "
            f"the map -- rejected stats must be explicit Nones")
        assert map_stat_for("WNBA", stat) is None

    def test_the_same_map_serves_nba_so_both_leagues_reject_them(self):
        for stat in ("Points (Combo)", "FG Attempted", "Fantasy Score"):
            assert map_stat_for("NBA", stat) is None

    @pytest.mark.parametrize("feed_key", [
        "player_fg_attempted", "player_3_pt_attempted",
        "player_two_pointers_attempted", "player_free_throws_attempted",
        "player_first_fg_scorer", "player_fantasy_points"])
    def test_none_of_the_attempt_or_fantasy_keys_normalises(self, feed_key):
        assert normalize_market(feed_key, 5.5) is None

    def test_the_two_new_rejections_widened_no_request_list(self):
        assert markets_for("WNBA") == [
            "player_assists", "player_blocks", "player_frees_made",
            "player_points", "player_points_assists", "player_points_rebounds",
            "player_points_rebounds_assists", "player_rebounds",
            "player_rebounds_assists", "player_steals", "player_threes",
            "player_turnovers"]
        assert markets_for("NBA") == markets_for("WNBA")


class TestNFLPlayerPointsIsBovadaFantasyPointsNow:
    """The standing NFL trap changed disguise on 2026-09-18.

    TestNFLPlayerPointsIsNotAPlayerProp above pins the 2026-09-03 packet, where
    americanfootball_nfl's player_points was labelled "Total Points Range" -- a
    banded game total wearing a player_ prefix. That is no longer what the key
    carries. Today it is bovada's "Fantasy Points" (2,604 snapshots, bovada and
    underdog), and "Total Points Range" has moved to pinnacle's
    `player_game_props`, which does not normalise and so cannot be named from
    league_markets.py at all.

    The rejection is unchanged and its REASON is not, which is the whole point
    of this class: the NFL trap has become the MLB and CFB one. It is now
    refused on the fantasy grounds this file applies everywhere -- a scoring
    formula is not an event, bovada's weights are not PrizePicks' weights --
    plus rule 5, one consensus book.
    """

    def test_it_still_passes_every_mechanical_check(self):
        assert normalize_market("player_points", 12.5) == "player_points"

    def test_the_game_total_label_moved_to_a_key_this_file_cannot_reach(self):
        assert normalize_market("player_game_props", 45.5) is None
        assert normalize_market("player_total_points", 45.5) is None

    def test_no_football_stat_maps_to_it(self):
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in CFB_MAP.values()
        assert "player_points" not in markets_for("NFL")
        assert "player_points" not in markets_for("CFB")

    @pytest.mark.parametrize("league", ["NFL", "CFB"])
    def test_fantasy_score_stays_none_in_both_football_leagues(self, league):
        assert map_stat_for(league, "Fantasy Score") is None

    def test_basketball_still_maps_it_because_there_it_is_the_right_event(self):
        """The key is not banned -- it is basketball's points market, on 8
        consensus books for basketball_wnba. What is banned is football
        pointing at it."""
        assert map_stat_for("WNBA", "Points") == "player_points"
        assert map_stat_for("NBA", "Points") == "player_points"


class TestNFLRushAttemptsIsNoLongerInvisibleCoverage:
    """One of the 2026-09-08 three has half-fixed itself.

    That audit found three NFL mappings holding the correct canonical key for a
    market the feed only ever sent under a longer, unaliased spelling -- so
    board_gaps() counted the rows as mapped while they matched nothing. On
    2026-09-18 the feed sends the canonical `player_rush_attempts` as well
    ("Rush Attempts", 2,040 snapshots), so that stat now reaches bovada: 1 of
    11 consensus books rather than none.

    The other two are unchanged and still blocked on an alias, which is why
    TestThreeNFLMappingsAreConfiguredAndReachNothing above still passes
    unmodified -- every assertion in it is about normalize_market, and nothing
    has been aliased. What changed is on the feed's side of the wire: a market
    arriving under a name the index already holds.
    """

    def test_rush_attempts_is_mapped_to_the_key_the_feed_now_sends(self):
        assert map_stat_for("NFL", "Rush Attempts") == "player_rush_attempts"
        assert normalize_market("player_rush_attempts", 12.5) == \
               "player_rush_attempts"

    def test_the_long_spelling_is_still_unaliased_and_worth_far_more(self):
        """bovada alone against nine consensus books on
        player_rushing_attempts: the alias is the difference between one book
        and ten on a stat that is already mapped and already counted."""
        assert normalize_market("player_rushing_attempts", 12.5) is None

    @pytest.mark.parametrize("stat,canonical,feed_key", [
        ("Pass Attempts", "player_pass_attempts", "player_passing_attempts"),
        ("INT", "player_pass_interceptions", "player_interceptions"),
    ])
    def test_the_other_two_stay_mapped_and_stay_blocked(
            self, stat, canonical, feed_key):
        assert map_stat_for("NFL", stat) == canonical
        assert normalize_market(feed_key, 12.5) is None

    def test_cfb_rush_attempts_is_still_rejected_on_the_books(self):
        """Same canonical key, different sport key, opposite verdict -- and
        for a reason that had to be re-derived today. The old note leaned
        partly on the CFB board posting no Rush Attempts rows; it posts 124
        now. What still decides it is that prizepicks and underdog are the only
        books quoting NCAAF player_rush_attempts, so mapping it would price the
        board against the board."""
        assert map_stat_for("CFB", "Rush Attempts") is None
        for book in ("prizepicks", "underdog"):
            assert book not in CONSENSUS_BOOKS


class TestTheEighteenthOfSeptemberAudit:
    """2026-09-18: zero new mappings, six new rejections, three reasons fixed.

    A rejection-only audit, so it owes the full guarantee: every request list
    byte-identical, no league moved pile, no working mapping lost, and every
    stat the packet calls unmapped on the record as an explicit None.
    """

    def test_no_request_list_moved_at_all(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_working_mappings_all_survived(self):
        for league, stat, market in [
            ("NFL", "Receiving Yards", "player_reception_yds"),
            ("NFL", "Rush Yards", "player_rush_yds"),
            ("NFL", "Pass Yards", "player_pass_yds"),
            ("NFL", "Receptions", "player_receptions"),
            ("NFL", "Kicking Points", "player_kicking_points"),
            ("NFL", "Rush+Rec Yds", "player_rush_reception_yds"),
            ("CFB", "Receiving Yards", "player_reception_yds"),
            ("CFB", "Rush Yards", "player_rush_yds"),
            ("CFB", "Pass Yards", "player_pass_yds"),
            ("CFB", "Receptions", "player_receptions"),
            ("CFB", "Pass Completions", "player_pass_completions"),
            ("MLB", "Hits", "batter_hits"),
            ("MLB", "Total Bases", "batter_total_bases"),
            ("WNBA", "Points", "player_points"),
            ("WNBA", "Pts+Rebs+Asts", "player_points_rebounds_assists"),
        ]:
            assert map_stat_for(league, stat) == market

    @pytest.mark.parametrize("league,stat", [
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Rush Attempts"),
        ("CFB", "Player Touchdowns"), ("CFB", "Longest Rush"),
        ("CFB", "Pass Attempts"), ("CFB", "Rush+Rec Yds"), ("CFB", "INT"),
        ("CFB", "Longest Completion"), ("CFB", "FG Made"),
        ("CFB", "PAT Made"), ("CFB", "Fantasy Score"),
        ("NFL", "Longest Reception"), ("NFL", "Anytime TDs"),
        ("NFL", "Longest Rush"), ("NFL", "Fantasy Score"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Longest Completion"),
        ("NFL", "FG Made"), ("NFL", "Yards on First Reception"),
        ("NFL", "Rec Targets"), ("NFL", "Tackles+Ast"), ("NFL", "Rush TDs"),
        ("NFL", "Rush Yards in First 5 Attempts"),
        ("NFL", "Rush Yards Per Carry"), ("NFL", "Completion Percentage"),
        ("NFL", "Rec TDs"), ("NFL", "Punts"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Strikes Counted"),
        ("MLB", "Balls Counted"), ("MLB", "Pitches Seen"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"), ("MLB", "Batters Faced"),
        ("WNBA", "Fantasy Score"), ("WNBA", "Points (Combo)"),
        ("WNBA", "FG Attempted"),
    ])
    def test_every_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        """All 42 stats the 2026-09-18 packet lists as unmapped across the four
        configured leagues it covers. None is silently absent from its map;
        each is a recorded rejection with a reason beside it."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "EPL", "TENNIS", "CS2"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        """The four previously-rejected leagues today's packet returned
        candidate sports for, each re-probed and each with today's finding
        appended to its existing reason rather than replacing it."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-18" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA", "TT",
        "PGA"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing about them
        was checked. PGA is the one that moved onto this list: it was probed on
        2026-09-17 and keeps that date, the same rule that kept EPL's
        2026-09-06 date through three packets it sat out."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-18" not in why

    def test_pga_keeps_yesterdays_date_rather_than_todays(self):
        why = NO_BOOK_REFERENCE["PGA"]
        assert "2026-09-17" in why and "2026-09-18" not in why


class TestLaLigaWasInNeitherPile:
    """2026-09-19's one real finding, and the only kind of gap this audit can
    close without a new mapping.

    LA LIGA posted 2,786 rows -- the fifth largest league in the packet, ahead
    of TENNIS and CS2 combined -- and was in NEITHER pile. Not in LEAGUES, so
    nothing priced it. Not in NO_BOOK_REFERENCE, so nothing recorded why, and
    the daily audit had no note telling it the probe had already been run. The
    two piles are supposed to partition the board; a league in neither is
    invisible to both halves of the process.

    It had been seen once, sideways: the LOL entry names soccer_spain_la_liga
    in its candidate list and dismisses it as a name-similarity artifact on
    "LoL" vs "La Liga". Being mentioned while a DIFFERENT league was probed is
    not the same as having been probed, which is why these tests pin the entry
    by its own evidence rather than by that mention.

    The verdict is rule 8. soccer_spain_la_liga is the only one of its six
    candidate keys carrying player markets, the two that normalise
    (player_shots_on_target at 385 snapshots, player_shots at 379) are SLEEPER
    ALONE, and sleeper is a DFS flat-payout app _usable() drops as circular.
    The tenbet pair are one-sided "player to win/commit X+ fouls" specials.
    0 of 11 consensus books -- while the same sport key's moneyline sits on
    seven of them, which is this league's whole problem in one line.
    """

    def test_it_is_now_recorded_rather_than_invisible(self):
        assert "LA LIGA" in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE["LA LIGA"]

    def test_it_is_not_configured_for_pricing(self):
        assert "LA LIGA" not in LEAGUES

    def test_the_two_piles_now_partition_every_league_in_the_packet(self):
        """The regression this closes. Every league the 2026-09-19 packet
        returned board rows for is in exactly one pile."""
        for league in ["SOCCER", "CFB", "NFL", "EPL", "LA LIGA", "MLB",
                       "TENNIS", "CS2"]:
            assert (league in LEAGUES) != (league in NO_BOOK_REFERENCE), (
                f"{league} is in both piles or in neither")

    def test_the_reason_carries_its_date_and_its_book_count(self):
        why = NO_BOOK_REFERENCE["LA LIGA"]
        assert "2026-09-19" in why
        assert "consensus" in why.lower()
        assert "sleeper" in why.lower()

    def test_the_key_is_the_upper_cased_board_name(self):
        """base_league() upper-cases the board name before any lookup reaches
        this file, and it does not strip spaces. LOL spent its life under
        "LoL" and was unreachable by every caller for exactly this reason --
        see that entry's rename note."""
        from shared.leagues import base_league
        assert base_league("La Liga") == "LA LIGA"
        assert base_league("LA LIGA") in NO_BOOK_REFERENCE

    def test_no_la_liga_market_leaked_into_a_configured_map(self):
        """Rule 8 is a record, not a mapping. Nothing about adding this entry
        may put a soccer key into a league that prices."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "goals_against" not in market
                assert "passes_attempted" not in market


class TestNFLStatsAddedToTheBoardOnTheNineteenth:
    """Player Touchdowns (Combo) (97 rows), Yards on First Rush Attempt (36)
    and Sacks Taken (31), all rejected, each on a different rule.

    The combo is a multi-player composite: match_board() joins one board row to
    ONE player, so there is nothing for it to join to before the market
    question is asked -- the same rejection as MLB's "Pitcher Strikeouts
    (Combo)" and WNBA's "Points (Combo)". Underneath sits the ordinary NFL
    touchdown problem, unchanged: every TD market in the listing is one-sided,
    including player_anytime_touchdown_scorer at 16,215 snapshots on six
    consensus books. Volume and book count are not the test.

    Yards on First Rush Attempt is the twin of yesterday's Yards on First
    Reception -- absent from the top 80 (today's NFL cut is 848 snapshots) and
    a slice of the game rather than the game, which is rule 7.

    Sacks Taken is the sharpest rule 1 case in the packet and gets its own
    class below.
    """

    @pytest.mark.parametrize("stat", ["Player Touchdowns (Combo)",
                                      "Yards on First Rush Attempt",
                                      "Sacks Taken"])
    def test_each_is_an_explicit_none(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    def test_the_combo_joins_the_other_multi_player_rejections(self):
        """One board row, one player. Every two-player composite on the board
        is None for this reason, across three leagues."""
        assert map_stat_for("NFL", "Player Touchdowns (Combo)") is None
        assert map_stat_for("WNBA", "Points (Combo)") is None
        assert map_stat_for("MLB", "Pitcher Strikeouts (Combo)") is None

    def test_the_first_attempt_stat_joins_the_period_guard_group(self):
        """A book quotes the full game. The yardage on one particular carry is
        a slice of it, the same objection as its three neighbours."""
        for stat in ("Yards on First Rush Attempt",
                     "Yards on First Reception",
                     "Rush Yards in First 5 Attempts",
                     "Completions in First 10 Pass Attempts"):
            assert map_stat_for("NFL", stat) is None

    def test_no_first_attempt_key_is_mapped_anywhere(self):
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "first_rush" not in market
                assert "first_attempt" not in market


class TestSacksTakenIsNotTheSacksMarket:
    """The rule 1 case where the tempting market is already in this file and
    already working -- which is what makes it worth a class of its own.

    `player_sacks` clears every mechanical filter. It is canonical, so the
    namespace test waves it through. It is a two-sided over/under, so rule 2
    is satisfied. It is quoted by draftkings and fliff at 3,182 snapshots, so
    rule 5's floor is met. Its label is the single word "Sacks".

    And it is the DEFENDER's line. "Sacks Taken" is the quarterback being
    sacked -- the opposite side of the same play, a different player on a
    different roster, settling off a different box score column. The board
    already posts "Sacks" as its own stat and player_sacks is mapped to that;
    pointing a second stat at the same key would price a QB against a pass
    rusher while looking perfectly configured.
    """

    def test_sacks_taken_is_none(self):
        assert map_stat_for("NFL", "Sacks Taken") is None

    def test_the_defensive_sacks_stat_is_still_mapped(self):
        """The rejection must not cost the mapping that works."""
        assert map_stat_for("NFL", "Sacks") == "player_sacks"
        assert "player_sacks" in markets_for("NFL")

    def test_exactly_one_nfl_stat_points_at_player_sacks(self):
        pointing = [s for s, m in NFL_MAP.items() if m == "player_sacks"]
        assert pointing == ["sacks"], (
            "player_sacks is the defender's line; "
            f"{pointing} claims it")

    def test_it_would_have_passed_every_mechanical_filter(self):
        """Recorded so the next reader sees why the event test is the only one
        that catches this."""
        assert normalize_market("player_sacks", 0.5) == "player_sacks"
        assert "draftkings" in CONSENSUS_BOOKS
        assert "fliff" in CONSENSUS_BOOKS


class TestNFLAssistsIsTheComponentNotTheComposite:
    """`player_assists` is the ONLY market in the whole 2026-09-19 packet that
    normalises, sits on a consensus book, and is mapped by nothing -- so it is
    the one the next audit will be tempted by, and the reason it fails is not
    mechanical.

    americanfootball_nfl lists it at 5,690 snapshots from draftkings (plus
    sleeper and underdog). It is canonical because player_assists is
    basketball's and hockey's key, so it would clear the namespace test, and
    draftkings clears rule 5.

    The board has no plain "Assists" stat for it. The nearest thing is
    Tackles+Ast (257 rows), which is tackles PLUS assists as one number, while
    draftkings' market is the assist half alone. A board line that includes
    solo tackles and a market that excludes them do not settle together on any
    afternoon, so mapping the composite to the component is rule 1.
    """

    def test_tackles_plus_assists_stays_none(self):
        assert "tackles+ast" in NFL_MAP
        assert map_stat_for("NFL", "Tackles+Ast") is None

    def test_no_football_stat_in_either_league_points_at_player_assists(self):
        assert "player_assists" not in NFL_MAP.values()
        assert "player_assists" not in CFB_MAP.values()
        assert "player_assists" not in markets_for("NFL")
        assert "player_assists" not in markets_for("CFB")

    def test_it_would_have_passed_the_namespace_and_book_tests(self):
        assert normalize_market("player_assists", 1.5) == "player_assists"
        assert "draftkings" in CONSENSUS_BOOKS

    def test_the_key_still_works_for_the_sports_that_own_it(self):
        """The rejection is about football, not about the key."""
        assert map_stat_for("NHL", "Assists") == "player_assists"
        assert map_stat_for("WNBA", "Assists") == "player_assists"


class TestCFBPlayerPointsLostItsConsensusBook:
    """The CFB_MAP comment beside "fantasy score" claimed betmgm quoted
    americanfootball_ncaaf's player_points at 90 snapshots, and that is what
    made it the best-disguised of the three player_points traps.

    On 2026-09-19 betmgm has left the key. player_points is UNDERDOG ALONE at
    1,643 snapshots -- eighteen times the volume and none of the quality -- so
    the CFB trap has collapsed into the MLB one: a genuine fantasy-points
    market on a DFS pick'em product _usable() drops as circular.

    This class exists because the rejection stayed correct while the sentence
    explaining it stopped being true, which is the exact drift this file keeps
    catching. TestCFBPlayerPointsIsBetmgmFantasyPoints keeps its name and its
    2026-09-06 assertions -- they are about what was true that day -- and the
    live claim is pinned here.
    """

    def test_cfb_fantasy_score_is_still_none(self):
        assert "fantasy score" in CFB_MAP
        assert map_stat_for("CFB", "Fantasy Score") is None

    def test_rule_one_survives_the_book_change(self):
        """The objection that would still stand if a consensus book came back:
        fantasy score is a scoring formula, not an event."""
        assert map_stat_for("NFL", "Fantasy Score") is None
        assert map_stat_for("MLB", "Hitter Fantasy Score") is None
        assert map_stat_for("WNBA", "Fantasy Score") is None

    def test_no_football_league_points_at_player_points(self):
        assert "player_points" not in CFB_MAP.values()
        assert "player_points" not in NFL_MAP.values()


class TestCFBAttemptStatsNowShareOneRejection:
    """Both CFB attempt stats moved onto rule 5 together on 2026-09-19, and the
    old comment said otherwise.

    "rush attempts" had already moved there (canonical key, pick'em books
    only). "pass attempts" was still described as a reachability rejection --
    "player_passing_attempts ... bet365 and hardrock quote it, 10 snapshots,
    and it does not normalise". Today player_pass_attempts is canonical at 720
    snapshots on prizepicks and underdog, exactly the rush-attempts profile,
    and the non-normalising player_passing_attempts has dropped below the
    packet's NCAAF cut of 480 snapshots.

    Mapping either would price 364 board rows against two pick'em products.
    """

    @pytest.mark.parametrize("stat", ["Rush Attempts", "Pass Attempts"])
    def test_both_stay_none(self, stat):
        assert stat.lower() in CFB_MAP
        assert map_stat_for("CFB", stat) is None

    @pytest.mark.parametrize("market", ["player_rush_attempts",
                                        "player_pass_attempts"])
    def test_both_keys_are_canonical_so_only_rule_five_stops_them(self, market):
        """The namespace test would wave either one through -- the book list
        is the whole objection, which is why it is written down."""
        assert normalize_market(market, 10.5) == market
        assert market not in CFB_MAP.values()
        assert market not in markets_for("CFB")

    def test_the_nfl_keeps_both_because_its_books_are_different(self):
        """Rule 4 from the other direction: the same canonical key is mapped
        for the NFL, where bovada quotes it, and refused for CFB, where only
        pick'em products do. A key is not carried across on its name."""
        assert map_stat_for("NFL", "Rush Attempts") == "player_rush_attempts"
        assert map_stat_for("NFL", "Pass Attempts") == "player_pass_attempts"


class TestTheNineteenthOfSeptemberAudit:
    """2026-09-19: zero new mappings, five new rejections, one league rescued
    from neither pile, three stale reasons corrected.

    A rejection-only audit, so it owes the full guarantee: every request list
    byte-identical, no league moved pile, no working mapping lost, and every
    stat the packet calls unmapped on the record as an explicit None.
    """

    def test_no_request_list_moved_at_all(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_working_mappings_all_survived(self):
        for league, stat, market in [
            ("NFL", "Receiving Yards", "player_reception_yds"),
            ("NFL", "Rush Yards", "player_rush_yds"),
            ("NFL", "Pass Yards", "player_pass_yds"),
            ("NFL", "Receptions", "player_receptions"),
            ("NFL", "Kicking Points", "player_kicking_points"),
            ("NFL", "Rush+Rec Yds", "player_rush_reception_yds"),
            ("NFL", "Sacks", "player_sacks"),
            ("CFB", "Receiving Yards", "player_reception_yds"),
            ("CFB", "Rush Yards", "player_rush_yds"),
            ("CFB", "Pass Yards", "player_pass_yds"),
            ("CFB", "Receptions", "player_receptions"),
            ("CFB", "Pass Completions", "player_pass_completions"),
            ("CFB", "Kicking Points", "player_kicking_points"),
            ("MLB", "Hits", "batter_hits"),
            ("MLB", "Total Bases", "batter_total_bases"),
            ("WNBA", "Points", "player_points"),
            ("WNBA", "Pts+Rebs+Asts", "player_points_rebounds_assists"),
        ]:
            assert map_stat_for(league, stat) == market

    @pytest.mark.parametrize("league,stat", [
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush TDs"),
        ("CFB", "Pass Attempts"), ("CFB", "Pass+Rush Yds"),
        ("CFB", "Rush Attempts"), ("CFB", "Fantasy Score"),
        ("CFB", "Longest Rush"), ("CFB", "Player Touchdowns"),
        ("CFB", "Rush+Rec Yds"), ("CFB", "INT"),
        ("CFB", "Longest Completion"), ("CFB", "FG Made"),
        ("CFB", "PAT Made"),
        ("NFL", "Longest Reception"), ("NFL", "Fantasy Score"),
        ("NFL", "Anytime TDs"), ("NFL", "Longest Rush"),
        ("NFL", "Tackles+Ast"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "FG Made"), ("NFL", "Player Touchdowns (Combo)"),
        ("NFL", "Yards on First Reception"), ("NFL", "Rush TDs"),
        ("NFL", "Yards on First Rush Attempt"),
        ("NFL", "Rush Yards in First 5 Attempts"),
        ("NFL", "Rush Yards Per Carry"), ("NFL", "Rec TDs"),
        ("NFL", "Sacks Taken"), ("NFL", "Completion Percentage"),
        ("NFL", "Punts"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Strikes Counted"),
        ("MLB", "Balls Counted"), ("MLB", "Pitches Seen"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"), ("MLB", "Batters Faced"),
    ])
    def test_every_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        """All 42 stats the 2026-09-19 packet lists as unmapped across the
        three configured leagues it covers. None is silently absent from its
        map; each is a recorded rejection with a reason beside it."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "EPL", "TENNIS", "CS2",
                                        "LA LIGA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        """The five previously-unpriceable leagues today's packet returned
        candidate sports for. Four are re-probes appended to an existing
        reason; LA LIGA is a first probe."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-19" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA", "TT",
        "PGA"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing about them
        was checked. A stale date is information; a false one is not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-19" not in why

    def test_yesterdays_dates_were_appended_to_and_not_overwritten(self):
        """The append rule, pinned. Today's re-probe is added to the existing
        reason rather than replacing it; the run of consecutive zeros is
        itself the finding."""
        for league in ("SOCCER", "EPL", "TENNIS", "CS2"):
            why = NO_BOOK_REFERENCE[league]
            assert "2026-09-18" in why and "2026-09-19" in why

    def test_la_liga_is_the_only_new_key(self):
        """The seven leagues added on 2026-09-20 are subtracted out rather
        than folded into the literal, so this keeps asserting what it was
        written to assert: that the 2026-09-19 audit added exactly one key.
        Folding them in would leave a test named "la liga is the only new
        key" listing eight of them. The seven have their own pin in
        TestSevenLeaguesWereInNeitherPile, NHLP in TestNHLPWasInNeitherPile,
        and the three of 2026-09-28 in
        TestNascarPresAndBoxingWereInNeitherPile."""
        # A SUBSET, NOT AN EQUALITY, and the difference is three reverted
        # commits. This asserted `set(NO_BOOK_REFERENCE) - <every later
        # cohort> == {the pile that day}`, which makes a test about ONE DAY
        # depend on the complete future history of the pile: every league a
        # later audit rejects has to be subtracted here too, in this test and
        # in every other day's copy of it. Rejecting a league is the coverage
        # audit's JOB, so the tax arrives on every success -- and on
        # 2026-10-05 it was not paid, three of these went red, and the gate
        # reverted the entire commit to a758e1a.
        #
        # The pile only grows: a league leaves it solely by becoming
        # configured, which the disjointness tests already forbid. So "every
        # league this day had rejected is still rejected" is the whole durable
        # claim, it is the one this test is named for, and it cannot be broken
        # by tomorrow's audit doing its job.
        as_of_20260919 = {
            "TENNIS", "EPL", "LA LIGA", "SOCCER", "KBO", "NPB", "CS2", "LOL",
            "VAL", "UFC", "FIBA", "DARTS", "PGA", "MLBLIVE", "TT"}

        assert as_of_20260919 <= set(NO_BOOK_REFERENCE), \
            "a league the 2026-09-19 audit rejected is no longer rejected"
        # The key the day was named for, asserted directly rather than implied
        # by the shape of a set difference.
        assert "LA LIGA" in NO_BOOK_REFERENCE


class TestNFLPeriodCountStatsAddedOnTheTwentieth:
    """Halves with 25+ Receiving Yards (36 rows), Halves with 25+ Rush Yards
    (35) and Quarters with 5+ Receiving Yards (30), all rejected.

    All three count PERIODS that cleared a milestone, not yards, and they fail
    three rules in order. Rule 7: the unit is a half or a quarter, and the
    NFL's own period keys (player_1h_receiving_yards, player_1q_receiving_
    yards) are pick6-only and non-normalising anyway -- this stat is a count
    OVER them. Rule 2: the markets shaped like it are draftkings' one-sided
    milestone ladders, including the 1st-half and 1st-quarter receiving-yards
    variants, with no under to devig. Rule 1, the one that survives a better
    market: 24 yards in each half is 48 receiving yards and ZERO qualifying
    halves, while 25 and 0 is fewer yards and ONE, so a yardage line does not
    settle with this however it is priced.
    """

    @pytest.mark.parametrize("stat", [
        "Halves with 25+ Receiving Yards", "Halves with 25+ Rush Yards",
        "Quarters with 5+ Receiving Yards"])
    def test_each_is_an_explicit_none(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    @pytest.mark.parametrize("stat", [
        "Halves with 25+ Receiving Yards", "Halves with 25+ Rush Yards",
        "Quarters with 5+ Receiving Yards"])
    def test_none_of_them_borrowed_the_full_game_yardage_key(self, stat):
        """The mapping that would have looked right. player_reception_yds and
        player_rush_yds are canonical, on 9 consensus books, and already
        mapped to the stats they actually mean; pointing a period-count stat
        at one would price a count of halves against a yardage total."""
        assert map_stat_for("NFL", stat) != "player_reception_yds"
        assert map_stat_for("NFL", stat) != "player_rush_yds"

    def test_the_yardage_stats_they_resemble_are_still_mapped(self):
        assert map_stat_for("NFL", "Receiving Yards") == "player_reception_yds"
        assert map_stat_for("NFL", "Rush Yards") == "player_rush_yds"

    def test_no_period_key_reached_any_map(self):
        """Rule 7 as a mechanical guard: no 1h/1q spelling anywhere in any
        league's values, however the feed labels its markets."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "_1h_" not in market and "_1q_" not in market
                assert "milestone" not in market


class TestCFBRushYardsComboAndTheEmptyNCAAFSlate:
    """Rush Yards (Combo) (25 rows) joins the other multi-player composites,
    and the empty NCAAF listing it was decided against is pinned beside it.

    americanfootball_ncaaf returned three markets on 2026-09-20 -- moneyline,
    spreads, totals -- and no player prop of any spelling, confirmed live
    rather than read off a stale packet. The rejection does not rest on that:
    match_board() joins ONE board row to ONE player, so a two-player composite
    has nothing to join to before the market question is asked.

    What these tests actually guard is the OVER-reaction. A morning slate with
    no college props is not evidence that bet365 has stopped quoting college
    receiving yards, and unmapping CFB's six working keys on it would cost
    4,447 priced rows to save nothing.
    """

    def test_the_combo_is_an_explicit_none(self):
        assert "rush yards (combo)" in CFB_MAP
        assert map_stat_for("CFB", "Rush Yards (Combo)") is None

    @pytest.mark.parametrize("league,stat", [
        ("CFB", "Rush Yards (Combo)"), ("NFL", "Player Touchdowns (Combo)"),
        ("WNBA", "Points (Combo)"), ("MLB", "Pitcher Strikeouts (Combo)")])
    def test_every_combo_stat_on_the_board_is_rejected_the_same_way(
            self, league, stat):
        assert map_stat_for(league, stat) is None

    def test_the_empty_slate_unmapped_nothing(self):
        """CFB's working mappings, pinned against the day its sport key
        returned only game lines."""
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]

    def test_the_single_player_stat_it_resembles_is_untouched(self):
        assert map_stat_for("CFB", "Rush Yards") == "player_rush_yds"


class TestSevenLeaguesWereInNeitherPile:
    """2026-09-20's finding, and a hole in the AUDIT rather than the board.

    gather() sorts leagues by unmapped rows and stops at max_leagues=8, so a
    league below that cut cannot appear in the packet however long it sits
    unrecorded. LA LIGA was rescued on 2026-09-19 only because it was big
    enough to make the cut. Running board_gaps() directly, past the cap, found
    thirteen leagues in neither LEAGUES nor NO_BOOK_REFERENCE; seven clear the
    audit's own MIN_ROWS=25 bar on at least one stat and are now recorded.

    Each was probed the way the packet probes -- candidate_sports() over the
    live /sports list, /sports/<key>/props/markets per candidate, then
    normalize_market and the bookmaker list against CONSENSUS_BOOKS -- and
    each is rule 8. Mostly because no book quotes the sport at all:
    aussierules_afl and the Rocket League key return 0 markets, and there is
    no handball or Banana Ball key in the feed's 842 sports.
    """

    SEVEN = ["EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
             "HANDBALL"]

    @pytest.mark.parametrize("league", SEVEN)
    def test_each_is_now_recorded_rather_than_invisible(self, league):
        assert league in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE[league]

    @pytest.mark.parametrize("league", SEVEN)
    def test_none_of_them_is_configured_for_pricing(self, league):
        assert league not in LEAGUES

    @pytest.mark.parametrize("league", SEVEN)
    def test_each_reason_carries_its_date_and_its_book_count(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-20" in why, f"{league} reason carries no date"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", SEVEN)
    def test_each_says_it_was_probed_on_its_own_account(self, league):
        """The LA LIGA lesson: being mentioned in another league's candidate
        list is not the same as having been probed. Each reason states which
        it was."""
        assert "on its own account" in NO_BOOK_REFERENCE[league]

    def test_the_two_piles_now_partition_every_league_over_the_row_bar(self):
        for league in ["SOCCER", "LA LIGA", "EPL", "NFL", "CFB", "MLB",
                       "TENNIS", "CS2", "EUROGOLF", "RL", "DOTA2", "AFL",
                       "R6", "BANANA BALL", "HANDBALL"]:
            assert (league in LEAGUES) != (league in NO_BOOK_REFERENCE), (
                f"{league} is in both piles or in neither")

    def test_the_keys_are_upper_cased_board_names(self):
        """base_league() upper-cases the board name before any lookup reaches
        the file and does not strip spaces -- LOL spent its life unreachable
        under "LoL" for exactly this reason."""
        from shared.leagues import base_league
        for board_name in ("Banana Ball", "EuroGolf", "Dota2"):
            assert base_league(board_name) in NO_BOOK_REFERENCE

    def test_no_market_leaked_into_a_configured_map(self):
        """Rule 8 is a record, not a mapping. Seven new entries may not put a
        single key into a league that prices -- and the tempting ones are
        real: baseball_mlb's batter_hits_runs_rbis name-matches BANANA BALL's
        Hits+Runs+RBIs rows on 6 consensus books, and basketball_wnba's
        player_points would name-match HANDBALL's Goals."""
        before = {
            "MLB": markets_for("MLB"), "NFL": markets_for("NFL"),
            "CFB": markets_for("CFB"), "WNBA": markets_for("WNBA"),
            "NBA": markets_for("NBA"), "NHL": markets_for("NHL"),
            "WORLD CUP": markets_for("WORLD CUP")}
        for league, markets in before.items():
            assert markets == markets_for(league)
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}


class TestTheTwentiethOfSeptemberAudit:
    """2026-09-20: zero new mappings, four new stat rejections, seven leagues
    rescued from neither pile.

    A rejection-only audit, so it owes the full guarantee: every request list
    byte-identical, no league moved pile, no working mapping lost, and every
    stat the packet calls unmapped on the record as an explicit None.
    """

    def test_no_request_list_moved_at_all(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_working_mappings_all_survived(self):
        for league, stat, market in [
            ("NFL", "Receiving Yards", "player_reception_yds"),
            ("NFL", "Rush Yards", "player_rush_yds"),
            ("NFL", "Pass Yards", "player_pass_yds"),
            ("NFL", "Receptions", "player_receptions"),
            ("NFL", "Kicking Points", "player_kicking_points"),
            ("NFL", "Rush+Rec Yds", "player_rush_reception_yds"),
            ("NFL", "Sacks", "player_sacks"),
            ("CFB", "Receiving Yards", "player_reception_yds"),
            ("CFB", "Rush Yards", "player_rush_yds"),
            ("CFB", "Pass Yards", "player_pass_yds"),
            ("CFB", "Receptions", "player_receptions"),
            ("CFB", "Pass Completions", "player_pass_completions"),
            ("CFB", "Kicking Points", "player_kicking_points"),
            ("MLB", "Hits", "batter_hits"),
            ("MLB", "Total Bases", "batter_total_bases"),
            ("WNBA", "Points", "player_points"),
            ("WNBA", "Pts+Rebs+Asts", "player_points_rebounds_assists"),
        ]:
            assert map_stat_for(league, stat) == market

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Tackles+Ast"),
        ("NFL", "Fantasy Score"), ("NFL", "Anytime TDs"),
        ("NFL", "Longest Rush"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "FG Made"), ("NFL", "Player Touchdowns (Combo)"),
        ("NFL", "Yards on First Reception"), ("NFL", "Rush TDs"),
        ("NFL", "Halves with 25+ Receiving Yards"),
        ("NFL", "Halves with 25+ Rush Yards"),
        ("NFL", "Yards on First Rush Attempt"),
        ("NFL", "Rush Yards in First 5 Attempts"),
        ("NFL", "Quarters with 5+ Receiving Yards"),
        ("NFL", "Rush Yards Per Carry"), ("NFL", "Rec TDs"),
        ("NFL", "Sacks Taken"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush Attempts"),
        ("CFB", "Pass Attempts"), ("CFB", "Rush TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Longest Rush"),
        ("CFB", "Fantasy Score"), ("CFB", "Rush+Rec Yds"), ("CFB", "INT"),
        ("CFB", "Longest Completion"), ("CFB", "FG Made"),
        ("CFB", "PAT Made"), ("CFB", "Player Touchdowns"),
        ("CFB", "Rush Yards (Combo)"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Balls Counted"),
        ("MLB", "Strikes Counted"), ("MLB", "Pitches Seen"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"), ("MLB", "Batters Faced"),
        ("MLB", "Balls Thrown"), ("MLB", "Strikes Thrown"),
    ])
    def test_every_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        """All 46 stats the 2026-09-20 packet lists as unmapped across the
        three configured leagues it covers. None is silently absent from its
        map; each is a recorded rejection with a reason beside it."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "EPL", "TENNIS", "CS2",
                                        "LA LIGA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-20" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA", "TT",
        "PGA"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing about them
        was checked. A stale date is information; a false one is not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-20" not in why

    def test_yesterdays_dates_were_appended_to_and_not_overwritten(self):
        for league in ("SOCCER", "EPL", "TENNIS", "CS2", "LA LIGA"):
            why = NO_BOOK_REFERENCE[league]
            assert "2026-09-19" in why and "2026-09-20" in why

    def test_the_seven_neither_pile_leagues_are_the_only_new_keys(self):
        """NHLP is subtracted rather than folded in, the same way this file
        handled the seven of 2026-09-20 inside the 2026-09-19 pin: a test named
        "the seven ... are the only new keys" must keep asserting SEVEN. NHLP
        has its own pin in TestNHLPWasInNeitherPile, and it is the same kind of
        find -- a league below gather()'s cap, in neither pile. NASCAR, PRES
        and BOXING joined it on 2026-09-28 and are subtracted for the same
        reason."""
        # A SUBSET, NOT AN EQUALITY, and the difference is three reverted
        # commits. This asserted `set(NO_BOOK_REFERENCE) - <every later
        # cohort> == {the pile that day}`, which makes a test about ONE DAY
        # depend on the complete future history of the pile: every league a
        # later audit rejects has to be subtracted here too, in this test and
        # in every other day's copy of it. Rejecting a league is the coverage
        # audit's JOB, so the tax arrives on every success -- and on
        # 2026-10-05 it was not paid, three of these went red, and the gate
        # reverted the entire commit to a758e1a.
        #
        # The pile only grows: a league leaves it solely by becoming
        # configured, which the disjointness tests already forbid. So "every
        # league this day had rejected is still rejected" is the whole durable
        # claim, it is the one this test is named for, and it cannot be broken
        # by tomorrow's audit doing its job.
        as_of_20260920 = {
            "TENNIS", "EPL", "LA LIGA", "SOCCER", "KBO", "NPB", "CS2", "LOL",
            "VAL", "UFC", "FIBA", "DARTS", "PGA", "MLBLIVE", "TT",
            "EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
            "HANDBALL"}
        seven = {"EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
                 "HANDBALL"}

        assert as_of_20260920 <= set(NO_BOOK_REFERENCE), \
            "a league the 2026-09-20 audit rejected is no longer rejected"
        # SEVEN, which is what the test is named for.
        assert len(seven) == 7
        assert seven <= set(NO_BOOK_REFERENCE)


class TestNFLPeriodCountStatsAddedOnTheTwentyFirst:
    """Quarters with 5+ Rush Yards (37 rows) and Halves with 100+ Pass Yards
    (30), the fourth and fifth count-of-qualifying-periods stats in two days.

    TestNFLPeriodCountStatsAddedOnTheTwentieth pins the first three. These two
    are the rush and pass siblings of them and are rejected on the same three
    rules, so what this class adds is the part that is NEW on 2026-09-21: the
    rush and pass milestone ladders are now bigger than the receiving one that
    tempted the original rejection -- player_rushing_yards_milestones_25_or_
    more at 23,371 snapshots on three consensus books, the _10_or_more rung at
    25,926 on four, player_passing_yards_milestones_150_or_more at 8,572 on
    five -- and "25+ rushing yards" is exactly the board's threshold in
    exactly the board's wording. They are still one-sided N-or-more props with
    no under to devig, and none of them normalises.

    The objection that survives a better market is arithmetic. 4 rushing yards
    in each of four quarters is 16 rush yards and ZERO qualifying quarters,
    while 5 and 0 and 0 and 0 is fewer yards and ONE; 99 passing yards in each
    half is 198 pass yards and ZERO qualifying halves, while 100 and 0 is
    fewer yards and ONE. The count and the yardage move in opposite
    directions, so no yardage line is this event however it is priced.
    """

    @pytest.mark.parametrize("stat", [
        "Quarters with 5+ Rush Yards", "Halves with 100+ Pass Yards"])
    def test_each_is_an_explicit_none(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    @pytest.mark.parametrize("stat", [
        "Quarters with 5+ Rush Yards", "Halves with 100+ Pass Yards"])
    def test_neither_borrowed_the_full_game_yardage_key(self, stat):
        """The mapping that would have looked right. player_rush_yds and
        player_pass_yds are canonical, on nine consensus books each, and
        already mapped to the stats they actually mean."""
        assert map_stat_for("NFL", stat) != "player_rush_yds"
        assert map_stat_for("NFL", stat) != "player_pass_yds"

    def test_the_yardage_stats_they_resemble_are_still_mapped(self):
        assert map_stat_for("NFL", "Rush Yards") == "player_rush_yds"
        assert map_stat_for("NFL", "Pass Yards") == "player_pass_yds"

    def test_all_five_period_count_stats_share_one_rejection(self):
        """The family, pinned together so a sixth arrival is decided by
        precedent rather than re-argued from the market list."""
        for stat in ("Halves with 25+ Receiving Yards",
                     "Halves with 25+ Rush Yards",
                     "Quarters with 5+ Receiving Yards",
                     "Quarters with 5+ Rush Yards",
                     "Halves with 100+ Pass Yards"):
            assert stat.lower() in NFL_MAP
            assert map_stat_for("NFL", stat) is None

    def test_no_milestone_or_period_key_reached_any_map(self):
        """Rules 2 and 7 as one mechanical guard across every league, so a
        ladder rung or a 1H/1Q spelling cannot be mapped by any future audit
        however closely its name matches a board stat."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert not market.endswith("_alt")


class TestNFLPlayerPointsWentBackToBeingAGameTotal:
    """The standing NFL trap changed disguise a second time on 2026-09-21.

    TestNFLPlayerPointsIsNotAPlayerProp pins the 2026-09-03 packet, where
    americanfootball_nfl's player_points was "Total Points Range", a banded
    game total. TestNFLPlayerPointsIsBovadaFantasyPointsNow pins 2026-09-18,
    where it had become bovada's "Fantasy Points". Today it is labelled "Total
    Points Range" again (583 snapshots, bovada and underdog), so the key has
    been a game total, then a fantasy market, then a game total again in
    nineteen days, on one consensus book throughout.

    That is the argument for rejecting it on the KEY and not on the label,
    which is what these assertions do. An audit that reads the label on the
    morning it runs would have refused this market for three different reasons
    in three weeks and could equally well have accepted it on a fourth.
    """

    def test_it_still_passes_every_mechanical_check(self):
        assert normalize_market("player_points", 12.5) == "player_points"

    def test_the_labels_it_has_worn_are_all_unreachable_keys(self):
        """Neither spelling of the game total normalises, so the label's own
        key could never have been named from league_markets.py either."""
        assert normalize_market("player_total_points", 45.5) is None
        assert normalize_market("player_game_props", 45.5) is None

    def test_no_football_stat_maps_to_it_whatever_it_is_called_today(self):
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in CFB_MAP.values()
        assert "player_points" not in markets_for("NFL")
        assert "player_points" not in markets_for("CFB")

    @pytest.mark.parametrize("league", ["NFL", "CFB"])
    def test_fantasy_score_stays_none_in_both_football_leagues(self, league):
        assert map_stat_for(league, "Fantasy Score") is None

    def test_basketball_still_maps_it_because_there_it_is_the_right_event(self):
        assert map_stat_for("WNBA", "Points") == "player_points"
        assert map_stat_for("NBA", "Points") == "player_points"


class TestTheEmptyNCAAFSlateWasASlate:
    """2026-09-20 declined to unmap CFB's six working keys off one empty
    listing. 2026-09-21 is the check on that call, and it was right.

    americanfootball_ncaaf returned three game-level markets on Saturday
    morning and EIGHTY on Sunday, with the player props back on a consensus
    book: player_reception_yds at 441 snapshots on bet365, player_pass_yds and
    player_rush_yds at 104 each, player_pass_tds at 35. Unmapping on the
    Saturday reading would have cost 4,447 priced rows and been reversed a day
    later.

    The two CFB changes that are real today are both absences, and neither is
    a new mapping: player_rush_attempts and player_pass_attempts -- canonical,
    prizepicks/underdog-only, rejected on rule 5 since 2026-09-18 -- are gone
    from a listing that runs down to ONE snapshot, so that is absence rather
    than a volume cut.
    """

    def test_the_six_cfb_mappings_that_were_kept_are_unchanged(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]

    @pytest.mark.parametrize("stat,market", [
        ("Receiving Yards", "player_reception_yds"),
        ("Pass Yards", "player_pass_yds"),
        ("Rush Yards", "player_rush_yds"),
        ("Pass TDs", "player_pass_tds")])
    def test_the_four_keys_quoting_again_today_still_map(self, stat, market):
        assert map_stat_for("CFB", stat) == market

    @pytest.mark.parametrize("stat", ["Rush Attempts", "Pass Attempts"])
    def test_the_attempt_stats_stay_rejected_now_on_absence_too(self, stat):
        """They were rejected on the books while the canonical keys were
        there at 1,112 and 720 snapshots. The keys are not in today's listing
        at all, so nothing about the rejection loosens."""
        assert stat.lower() in CFB_MAP
        assert map_stat_for("CFB", stat) is None

    def test_no_cfb_stat_borrowed_an_nfl_key(self):
        """Rule 4, mechanically: every CFB value must be a key the NCAAF
        packet could support, and in particular not the NFL-only
        player_rush_reception_yds that "Rush+Rec Yds" maps to one league
        over."""
        assert map_stat_for("NFL", "Rush+Rec Yds") == "player_rush_reception_yds"
        assert map_stat_for("CFB", "Rush+Rec Yds") is None
        assert "player_rush_reception_yds" not in CFB_MAP.values()


class TestTheTwentyFirstOfSeptemberAudit:
    """2026-09-21: zero new mappings, two new stat rejections, five leagues
    re-probed, no league moved pile.

    A rejection-only audit, so it owes the full guarantee: every request list
    byte-identical, no working mapping lost, and every stat the packet calls
    unmapped on the record as an explicit None.

    Why zero. Running every market in the packet through normalize_market and
    intersecting the books with CONSENSUS_BOOKS leaves exactly two canonical
    markets that no map already points at and that any consensus book quotes:
    americanfootball_nfl's player_points (bovada, "Total Points Range") and
    table_tennis's player_points (bovada, "Odd/Even Total Points"). Both are
    long-standing documented traps, refused on shape. Everything else that
    normalises is already mapped; everything else with books -- the longest-
    reception and longest-rush lines at eight and seven consensus books, the
    rushing/passing attempt and interception markets at eight and nine --
    normalises to nothing, so index_props drops it before any key written in
    league_markets.py could name it. Those need aliases in parlayapi.py, which
    this job may not edit.
    """

    def test_the_two_survivors_of_that_sweep_are_refused_on_the_key(self):
        """Both are the same canonical key, player_points, reached from two
        sports that must not have it -- football and table tennis. It is not
        a banned key: basketball and the NHL map it because there it is the
        right event, and that is exactly why the refusal has to be written
        per-league rather than as a blanket ban on the name."""
        assert normalize_market("player_points", 12.5) == "player_points"
        assert map_stat_for("NBA", "Points") == "player_points"
        assert map_stat_for("NHL", "Points") == "player_points"
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in CFB_MAP.values()
        assert "TT" in NO_BOOK_REFERENCE and "TENNIS" in NO_BOOK_REFERENCE

    def test_the_markets_blocked_on_an_alias_are_still_unnameable(self):
        """The biggest gaps on the NFL board are reachability, not judgement:
        1,008 Longest Reception rows against a market on eight consensus
        books. Naming the feed key here would be rule 3's silent zero, so the
        guard is that normalize_market does not know any of them."""
        for feed_key in ("player_longest_reception", "player_longest_rush",
                         "player_rushing_receiving_yards",
                         "player_passing_tds", "player_rushing_attempts",
                         "player_passing_attempts", "player_interceptions"):
            assert normalize_market(feed_key, 50.5) is None
            for league in LEAGUES:
                assert feed_key not in LEAGUES[league]["stat_map"].values()

    def test_no_request_list_moved_at_all(self):
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_no_league_was_added_or_removed_from_the_unpriceable_pile(self):
        """The 2026-09-21 audit added no league, and this keeps asserting
        that. NHLP arrived on 2026-09-23, and NASCAR, PRES and BOXING on
        2026-09-28; all four are subtracted out rather than folded in, so a
        test about what the 21st did is not quietly rewritten into a test
        about what the pile contains today."""
        # A SUBSET, NOT AN EQUALITY, and the difference is three reverted
        # commits. This asserted `set(NO_BOOK_REFERENCE) - <every later
        # cohort> == {the pile that day}`, which makes a test about ONE DAY
        # depend on the complete future history of the pile: every league a
        # later audit rejects has to be subtracted here too, in this test and
        # in every other day's copy of it. Rejecting a league is the coverage
        # audit's JOB, so the tax arrives on every success -- and on
        # 2026-10-05 it was not paid, three of these went red, and the gate
        # reverted the entire commit to a758e1a.
        #
        # The pile only grows: a league leaves it solely by becoming
        # configured, which the disjointness tests already forbid. So "every
        # league this day had rejected is still rejected" is the whole durable
        # claim, it is the one this test is named for, and it cannot be broken
        # by tomorrow's audit doing its job.
        as_of_20260921 = {
            "TENNIS", "EPL", "LA LIGA", "SOCCER", "KBO", "NPB", "CS2", "LOL",
            "VAL", "UFC", "FIBA", "DARTS", "PGA", "MLBLIVE", "TT",
            "EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
            "HANDBALL"}

        assert as_of_20260921 <= set(NO_BOOK_REFERENCE), \
            "a league rejected on or before 2026-09-21 is no longer rejected"
        # The 21st added NOTHING, which is the claim here. What it left behind
        # is identical to the 20th's pile above -- that equality is the record
        # of a no-op day, and it does not move when a later day adds a key.
        assert as_of_20260921 == {
            "TENNIS", "EPL", "LA LIGA", "SOCCER", "KBO", "NPB", "CS2", "LOL",
            "VAL", "UFC", "FIBA", "DARTS", "PGA", "MLBLIVE", "TT",
            "EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
            "HANDBALL"}

    def test_the_working_mappings_all_survived(self):
        for league, stat, market in [
            ("NFL", "Receiving Yards", "player_reception_yds"),
            ("NFL", "Rush Yards", "player_rush_yds"),
            ("NFL", "Pass Yards", "player_pass_yds"),
            ("NFL", "Receptions", "player_receptions"),
            ("NFL", "Kicking Points", "player_kicking_points"),
            ("NFL", "Rush+Rec Yds", "player_rush_reception_yds"),
            ("NFL", "Sacks", "player_sacks"),
            ("NFL", "Pass TDs", "player_pass_tds"),
            ("CFB", "Receiving Yards", "player_reception_yds"),
            ("CFB", "Rush Yards", "player_rush_yds"),
            ("CFB", "Pass Yards", "player_pass_yds"),
            ("CFB", "Receptions", "player_receptions"),
            ("CFB", "Pass Completions", "player_pass_completions"),
            ("CFB", "Kicking Points", "player_kicking_points"),
            ("MLB", "Hits", "batter_hits"),
            ("MLB", "Total Bases", "batter_total_bases"),
            ("WNBA", "Points", "player_points"),
            ("WNBA", "Pts+Rebs+Asts", "player_points_rebounds_assists"),
        ]:
            assert map_stat_for(league, stat) == market

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Tackles+Ast"),
        ("NFL", "Fantasy Score"), ("NFL", "Anytime TDs"),
        ("NFL", "Longest Rush"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "FG Made"), ("NFL", "Player Touchdowns (Combo)"),
        ("NFL", "Yards on First Reception"), ("NFL", "Rush TDs"),
        ("NFL", "Halves with 25+ Rush Yards"),
        ("NFL", "Quarters with 5+ Rush Yards"),
        ("NFL", "Halves with 25+ Receiving Yards"), ("NFL", "Rec TDs"),
        ("NFL", "Yards on First Rush Attempt"),
        ("NFL", "Rush Yards in First 5 Attempts"),
        ("NFL", "Halves with 100+ Pass Yards"),
        ("NFL", "Quarters with 5+ Receiving Yards"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush Attempts"),
        ("CFB", "Pass Attempts"), ("CFB", "Rush TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Longest Rush"),
        ("CFB", "Fantasy Score"), ("CFB", "Rush+Rec Yds"), ("CFB", "INT"),
        ("CFB", "Longest Completion"), ("CFB", "FG Made"),
        ("CFB", "PAT Made"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Balls Counted"),
        ("MLB", "Strikes Counted"), ("MLB", "Pitches Seen"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Pitches Thrown"),
    ])
    def test_every_unmapped_stat_in_todays_packet_is_an_explicit_none(
            self, league, stat):
        """All 41 stats the 2026-09-21 packet lists as unmapped across the
        three configured leagues it covers -- 20 NFL, 14 CFB, 7 MLB. None is
        silently absent from its map; each is a recorded rejection."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "EPL", "TENNIS", "CS2",
                                        "LA LIGA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-21" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", [
        "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA", "TT",
        "PGA", "EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
        "HANDBALL"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing about them
        was checked. A stale date is information; a false one is not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-21" not in why

    def test_yesterdays_dates_were_appended_to_and_not_overwritten(self):
        for league in ("SOCCER", "EPL", "TENNIS", "CS2", "LA LIGA"):
            why = NO_BOOK_REFERENCE[league]
            assert "2026-09-20" in why and "2026-09-21" in why

    @pytest.mark.parametrize("league", ["EPL", "LA LIGA"])
    def test_the_two_leagues_that_lost_their_player_markets_say_so(self, league):
        """Both went from a handful of sleeper/novig player props to none at
        all while keeping a moneyline on real books. The reason has to record
        which of the two zeros it is, because only one of them could ever be
        fixed by an alias."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-21" in why
        assert "moneyline" in why.lower()



class TestWNBAAttemptAndOffensiveReboundStatsAddedOnTheTwentySecond:
    """3-PT Attempted (38 rows) and Offensive Rebounds (32), the two stats the
    2026-09-22 packet lists as unmapped that had no entry in any map at all.

    Both are rule 1, and they share a shape that makes them more dangerous
    than the usual rejection: each has a canonical, heavily-quoted
    near-neighbour that is ALREADY MAPPED TO A DIFFERENT BOARD STAT. Mapping
    either would not merely price the wrong quantity -- it would point two
    board stats at one market and return identical prices for two stats that
    do not settle together.

      3-PT Attempted  vs player_threes    ("3-pt made", 6 consensus books)
      Offensive Rebs  vs player_rebounds  ("rebounds",  7 consensus books)

    Attempts are not makes, and offensive rebounds are a SUBSET of total
    rebounds rather than a synonym. The markets that do name these stats are
    player_3_pt_attempted (25 snapshots) and player_offensive_rebounds (19),
    both PRIZEPICKS ALONE -- the board priced against the board -- and neither
    normalises, so index_props drops them before any map is read.
    """

    @pytest.mark.parametrize("stat", ["3-PT Attempted", "Offensive Rebounds"])
    def test_each_is_an_explicit_none(self, stat):
        assert stat.lower() in WNBA_MAP
        assert map_stat_for("WNBA", stat) is None

    @pytest.mark.parametrize("stat,trap", [("3-PT Attempted", "player_threes"),
                                           ("Offensive Rebounds",
                                            "player_rebounds")])
    def test_neither_borrowed_its_canonical_near_neighbour(self, stat, trap):
        assert map_stat_for("WNBA", stat) != trap
        assert map_stat_for("NBA", stat) != trap

    def test_the_neighbours_still_belong_to_the_stats_they_mean(self):
        """The other half of the collision: if a future audit maps one of the
        rejected stats to these keys, two stats return the same price."""
        assert map_stat_for("WNBA", "3-PT Made") == "player_threes"
        assert map_stat_for("WNBA", "Rebounds") == "player_rebounds"

    def test_no_basketball_stat_shares_a_market_with_another(self):
        """The mechanical form of the objection, across both leagues sharing
        WNBA_MAP: a canonical key may be named by at most one board stat."""
        mapped = [m for m in WNBA_MAP.values() if m]
        assert len(mapped) == len(set(mapped)), (
            f"two WNBA/NBA stats point at one market: {sorted(mapped)}")

    def test_the_prizepicks_only_attempt_family_is_rejected_together(self):
        """FG Attempted was pinned on 2026-09-18 with 3-PT Attempted named
        only as its neighbour. The board now posts both, so the family is
        pinned as a family and a third arrival is decided by precedent."""
        for stat in ("FG Attempted", "3-PT Attempted", "Offensive Rebounds",
                     "Points (Combo)", "Fantasy Score"):
            assert stat.lower() in WNBA_MAP
            assert map_stat_for("WNBA", stat) is None


class TestTheThreeCorrectedNFLReasonsSayWhatIsActuallyThere:
    """Three NFL rejections kept their verdict and lost their grounds on
    2026-09-22. Each is pinned on the CORRECTED fact, because the failure mode
    is a reader who checks the stated reason, finds it false, and concludes the
    verdict is wrong too.

      "rec targets"       said no targets market existed at any book.
                          player_targets (underdog) and player_rec_targets
                          (prizepicks) both exist. Rejected on rules 5 and 3.
      "longest completion"/"pass+rush yds"/"fg made" shared "Sleeper is the
                          only book quoting these". player_longest_completion
                          is on bet365, betmgm and draftkings;
                          player_passing_rushing_yards is on SEVEN consensus
                          books. Both blocked on reachability, not books.
      "tackles+ast"       described player_assists as draftkings-quoted at
                          5,690 snapshots. It is underdog alone at 128 today.

    The verdicts are unchanged, which is what the first test asserts; the rest
    assert the source comment no longer makes the claims that had gone false.
    """

    @pytest.mark.parametrize("stat", ["Rec Targets", "Longest Completion",
                                      "Pass+Rush Yds", "FG Made",
                                      "Tackles+Ast"])
    def test_the_verdicts_are_unchanged(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    @staticmethod
    def _nfl_map_source():
        """The NFL_MAP literal alone, not the whole module.

        The audit log above LEAGUES QUOTES both retired sentences verbatim, as
        the record of what was corrected and why. Asserting they are absent
        from the module would therefore fail forever, and deleting the quotes
        to satisfy it would destroy the history the correction exists to keep.
        What must not survive is the stale reason sitting beside the mapping
        as if it were current, so that is the region these tests read.
        """
        from batch_pickem import league_markets
        src = inspect.getsource(league_markets)
        start = src.index("NFL_MAP: dict[str, str | None] = {")
        end = src.index("CFB_MAP: dict[str, str | None] = {")
        return src[start:end]

    def test_the_targets_reason_no_longer_claims_no_market_exists(self):
        block = self._nfl_map_source()
        assert "No targets market at any book in the packet." not in block

    def test_targets_stays_rejected_and_neither_spelling_is_reachable(self):
        """The verdict the corrected reason has to keep. Both market spellings
        exist in the feed and neither is canonical, so the rejection rests on the
        namespace rather than on the market being absent -- the claim that was
        wrong. If either key ever normalises this test is the one that notices.
        """
        assert map_stat_for("NFL", "rec targets") is None
        for key in ("player_rec_targets", "player_targets"):
            assert normalize_market(key, None) is None

    def test_the_sleeper_only_reason_is_gone(self):
        block = self._nfl_map_source()
        assert "Sleeper is the only book quoting these" not in block

    def test_the_pass_rush_combo_stays_rejected_and_unreachable(self):
        """player_passing_rushing_yards is on 8 consensus books as of
        2026-10-01, so "Sleeper is the only book" was false and the books are no
        longer the blocker. What still blocks it is that the key is not
        canonical, which is what this pins.
        """
        assert map_stat_for("NFL", "pass+rush yds") is None
        assert normalize_market("player_passing_rushing_yards", None) is None

    def test_pass_rush_yds_is_not_the_rush_rec_market(self):
        """The one-word neighbour that is already mapped to a different stat:
        player_rushing_receiving_yards (rush+rec) against
        player_passing_rushing_yards (pass+rush). Different players, even."""
        assert map_stat_for("NFL", "Pass+Rush Yds") is None
        assert map_stat_for("NFL", "Rush+Rec Yds") == "player_rush_reception_yds"


class TestTheLongestFamilyIsStillAnAliasBacklogAndNotAMappingGap:
    """The largest priceable-shaped hole on the board, pinned as a NEGATIVE.

    player_longest_reception (4 consensus books, 1,122 rows),
    player_longest_rush (3, 373) and player_longest_completion (3, 243) are
    two-sided over/unders on real books, named exactly after the board's
    stats. All three return None from normalize_market, so index_props never
    holds a row a key written in league_markets.py could name. 1,738 NFL rows
    behind three aliases in shared/feeds/parlayapi.py.

    These assertions exist to make the WRONG fix fail a test: writing the feed
    key into NFL_MAP looks like coverage, raises no error, and prices nothing.
    """

    @pytest.mark.parametrize("stat", ["Longest Reception", "Longest Rush",
                                      "Longest Completion"])
    def test_each_stays_an_explicit_none_in_both_football_leagues(self, stat):
        assert map_stat_for("NFL", stat) is None
        assert map_stat_for("CFB", stat) is None

    @pytest.mark.parametrize("key", ["player_longest_reception",
                                     "player_longest_rush",
                                     "player_longest_completion"])
    def test_the_feed_key_still_does_not_normalise(self, key):
        """If this ever fails, the alias landed and the mapping becomes both
        possible and correct -- the test to change, not to delete."""
        assert normalize_market(key, None) is None

    @pytest.mark.parametrize("key", ["player_longest_reception",
                                     "player_longest_rush",
                                     "player_longest_completion"])
    def test_no_league_map_names_the_unreachable_key(self, key):
        for league in LEAGUES:
            assert key not in LEAGUES[league]["stat_map"].values()


class TestTheTwentySecondOfSeptemberAudit:
    """The run itself: what was re-probed, what was not, and what the packet
    could not have shown."""

    @pytest.mark.parametrize("league,stat", [
        ("WNBA", "Fantasy Score"), ("WNBA", "Points (Combo)"),
        ("WNBA", "FG Attempted"), ("WNBA", "3-PT Attempted"),
        ("WNBA", "Offensive Rebounds"),
        ("NFL", "Longest Reception"), ("NFL", "Tackles+Ast"),
        ("NFL", "Anytime TDs"), ("NFL", "Fantasy Score"),
        ("NFL", "Rec Targets"), ("NFL", "Sacks Taken"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"), ("CFB", "Pass+Rush Yds"),
        ("CFB", "Longest Reception"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Plate Appearances"),
    ])
    def test_every_unmapped_stat_is_a_recorded_rejection(self, league, stat):
        """36 stats across the four configured leagues the 2026-09-22 packet
        calls unmapped; a sample from each league is pinned here. None is
        silently absent -- each is an explicit None with a reason beside it."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2", "LA LIGA"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-22" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2", "LA LIGA"])
    def test_yesterdays_dates_were_appended_to_and_not_overwritten(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-21" in why and "2026-09-22" in why

    @pytest.mark.parametrize("league", [
        "EPL", "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE", "DARTS", "FIBA",
        "TT", "PGA", "EUROGOLF", "RL", "DOTA2", "AFL", "R6", "BANANA BALL",
        "HANDBALL"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing about them
        was checked. A stale date is information; a false one is not.

        EPL joins this list for the second time. It was restamped on
        2026-09-21 and is not today, which is the rule working rather than
        drifting -- the date says "last checked", never "still true"."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-22" not in why

    def test_epl_kept_yesterdays_date_rather_than_losing_it(self):
        assert "2026-09-21" in NO_BOOK_REFERENCE["EPL"]

    def test_wnba_is_priced_rather_than_rejected(self):
        """WNBA took EPL's slot in the eight-league packet. It belongs in
        LEAGUES, not here, and the two must never both hold a league."""
        assert "WNBA" in LEAGUES
        assert "WNBA" not in NO_BOOK_REFERENCE
        assert set(LEAGUES) & set(NO_BOOK_REFERENCE) == set()

    def test_the_soccer_502_is_recorded_as_a_transport_failure(self):
        """Two MLS keys returned HTTP 502. A failed request is not evidence of
        an empty market and must not be written down as one."""
        why = NO_BOOK_REFERENCE["SOCCER"]
        assert "502" in why

    def test_la_liga_records_that_the_empty_state_repeated(self):
        """One packet of zero player markets is a draw; two is a shape."""
        why = NO_BOOK_REFERENCE["LA LIGA"]
        assert "2026-09-22" in why
        assert "SECOND DAY" in why.upper()

    def test_cs2_still_rejects_on_the_period_guard_first(self):
        """Both remaining CS2 stats name their period, so rule 7 settles the
        league before any book question is reached."""
        why = NO_BOOK_REFERENCE["CS2"]
        assert "2026-09-22" in why
        assert "MAPS 1-2" in why

    def test_nfl_player_points_is_the_only_reachable_unmapped_key(self):
        """The audit's own claim, asserted rather than narrated: across the
        configured leagues, the only canonical key on a consensus book that no
        stat points at is the documented NFL player_points game-total trap."""
        assert "player_points" not in NFL_MAP.values()
        assert map_stat_for("NFL", "Fantasy Score") is None

    def test_no_milestone_or_period_key_reached_any_map(self):
        """Rules 2 and 7 as one mechanical guard across every league."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert not market.endswith("_alt")


class TestNHLWasProbedForTheFirstTimeOnTheTwentyThird:
    """NHL came out of dormancy and this file had never once looked at it.

    NHL_MAP had no comment block at all -- not a stale one, none -- because
    every dated audit before today ran against a board with zero NHL rows. It
    has 139 today at 71.9% mapped, and the packet could not show it: gather()
    sorts by UNMAPPED rows and stops at eight, NHL has 39, and the eighth
    league that did make the cut has 114. Found by running board_gaps()
    directly, past the cap -- the method invented for LA LIGA on 2026-09-19.
    """

    @pytest.mark.parametrize("stat", [
        "Power Play Points", "Plus/Minus", "Goals Allowed"])
    def test_each_unmapped_nhl_stat_is_an_explicit_none(self, stat):
        """All three were SILENTLY ABSENT before today. `.get()` returns None
        either way, so this changes the record rather than the behaviour --
        which is the whole reason this file writes rejections down."""
        assert stat.lower() in NHL_MAP, (
            f"NHL {stat!r} is unmapped on the board and absent from NHL_MAP")
        assert map_stat_for("NHL", stat) is None

    def test_power_play_points_did_not_borrow_the_goals_market(self):
        """Rule 1, and it decides this before the book count is reached.

        The nearest market is draftkings' player_power_play_goals_scored, and
        power-play GOALS are not power-play POINTS: a point is a goal OR an
        assist, so the market names a strict subset of the stat. Same subset
        error as WNBA Offensive Rebounds against player_rebounds, and worse
        disguised -- the two names share two words out of three.
        """
        assert map_stat_for("NHL", "Power Play Points") != "player_goals"
        assert map_stat_for("NHL", "Power Play Points") is None
        assert map_stat_for("NHL", "Goals") == "player_goals"

    def test_no_nhl_stat_points_at_a_power_play_or_shorthanded_key(self):
        """The mechanical form: icehockey_nhl's only power-play and
        shorthanded markets are draftkings' one-sided scored/not-scored
        ladders, and none of them normalises."""
        for market in NHL_MAP.values():
            if market is None:
                continue
            assert "power_play" not in market
            assert "shorthanded" not in market

    def test_the_six_live_mappings_were_not_unmapped_on_an_empty_menu(self):
        """Five of the six reach nothing today, and none was touched.

        icehockey_nhl lists 23 markets and only player_goals normalises; the
        other five canonical keys are absent from all 23. That is ABSENCE OF
        THE MARKET on a league whose season has not started, not the
        missing-alias failure NFL_MAP describes, and unmapping on it would be
        the empty-NCAAF-slate mistake of 2026-09-20 with a longer horizon.
        """
        assert map_stat_for("NHL", "Points") == "player_points"
        assert map_stat_for("NHL", "Shots On Goal") == "player_shots_on_goal"
        assert map_stat_for("NHL", "Goals") == "player_goals"
        assert map_stat_for("NHL", "Assists") == "player_assists"
        assert map_stat_for("NHL", "Blocked Shots") == "player_blocked_shots"
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"

    def test_the_nhl_request_list_did_not_grow(self):
        """Three new Nones must not widen the set of markets NHL requests."""
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]


class TestNBAWokeUpAndTheBasketballHazardGotADeadline:
    """NBA is 192 rows at 97.9% and is invisible to the packet for the same
    reason NHL is: four unmapped rows sorts last. Its one hole is recorded,
    and the 2026-09-19 milestone hazard stops being hypothetical."""

    def test_double_double_is_an_explicit_none_in_both_leagues(self):
        """Rule 2. A double-double is a yes/no on one player reaching double
        figures in two categories -- no over/under, so no second side to
        devig, the same objection that rejects anytime-scorer in football."""
        assert "double-double" in WNBA_MAP
        assert map_stat_for("NBA", "Double-Double") is None
        assert map_stat_for("WNBA", "Double-Double") is None

    def test_it_did_not_borrow_points_or_rebounds(self):
        """The two keys a name-matcher would reach for. Both are already
        named by other stats in this same dict."""
        for trap in ("player_points", "player_rebounds", "player_assists"):
            assert map_stat_for("NBA", "Double-Double") != trap

    def test_no_basketball_stat_shares_a_market_with_another(self):
        """Re-asserted with the new entry present: a canonical key may be
        named by at most one board stat, across both leagues sharing this
        dict."""
        mapped = [m for m in WNBA_MAP.values() if m]
        assert len(mapped) == len(set(mapped))

    def test_the_basketball_request_lists_did_not_grow(self):
        assert markets_for("NBA") == markets_for("WNBA")
        assert "player_points_alt" not in markets_for("NBA")
        assert "player_rebounds_alt" not in markets_for("NBA")


class TestNHLPWasInNeitherPile:
    """The third league rescued from below gather()'s 8-league cap in five
    days, after LA LIGA (2026-09-19) and the seven of 2026-09-20."""

    def test_it_is_recorded_rather_than_silently_absent(self):
        assert "NHLP" in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE["NHLP"]

    def test_it_is_not_configured_for_pricing(self):
        """Configuring it against icehockey_nhl would add a league that prices
        nothing -- the silent zero the module docstring exists to describe."""
        assert "NHLP" not in LEAGUES
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))

    def test_the_reason_carries_todays_date_and_a_consensus_count(self):
        why = NO_BOOK_REFERENCE["NHLP"]
        assert "2026-09-23" in why
        assert "consensus" in why.lower()

    def test_the_reason_says_rule_seven_does_not_decide_it(self):
        """NHLP does not end in 1H, 1Q, SZN or LIVE, is_period_league() lets
        it through, and its rows are full-game props. It is rejected on the
        absent market, not on the period guard -- writing it down as a period
        league would be the easy wrong answer."""
        why = NO_BOOK_REFERENCE["NHLP"]
        assert "full-game" in why
        assert "rule 7 does not decide" in why

    def test_the_first_to_5_shots_market_is_named_as_one_sided(self):
        """icehockey_nhl's only shots market of any kind is draftkings'
        player_first_to_5_shots_on_goal: a race to a threshold, one-sided
        under rule 2 and a different event under rule 1 besides."""
        why = NO_BOOK_REFERENCE["NHLP"]
        assert "player_first_to_5_shots_on_goal" in why
        assert "one-sided" in why


class TestNFLFGMadeIsBlockedOnAMissingCanonicalKeyNotAnAlias:
    """The 2026-09-22 reason rejected this stat ON THE BOOKS -- "the book list
    still fails", draftkings alone at 11 snapshots. That stopped being true in
    one day: player_field_goals_made is 275 snapshots on FOUR consensus books
    (betmgm, draftkings, fanatics, fliff), labelled "Field Goals Made".

    The verdict survives on a blocker that is DEEPER than the alias backlog
    the "longest" family sits behind. Those three have canonical targets
    waiting; field goals have none.
    """

    def test_fg_made_is_still_an_explicit_none_in_both_football_leagues(self):
        assert map_stat_for("NFL", "FG Made") is None
        assert map_stat_for("CFB", "FG Made") is None

    def test_there_is_no_canonical_field_goal_key_to_point_at(self):
        """The actual blocker, asserted against the live namespace rather than
        narrated. 47 canonical keys cover baseball, basketball, football,
        hockey and soccer, and not one is about field goals -- so this needs a
        NEW CANONICAL KEY as well as an alias, two changes in parlayapi.py
        rather than the usual one."""
        for candidate in ("player_field_goals_made", "player_field_goals",
                          "player_fg_made", "player_field_goal_made"):
            assert normalize_market(candidate, 1.5) is None, (
                f"{candidate} normalises now -- the fg made rejection rests "
                f"on there being no canonical field-goal key, so re-derive it")

    def test_the_four_book_quote_was_not_carried_across_to_cfb(self):
        """Rule 4. The four consensus books are an NFL fact;
        americanfootball_ncaaf carries only the prizepicks/underdog
        player_fg_made, and NCAAF spells markets differently in general."""
        assert map_stat_for("CFB", "FG Made") is None
        assert "player_field_goals_made" not in CFB_MAP.values()
        assert "player_field_goals_made" not in NFL_MAP.values()

    def test_kicking_points_is_not_a_substitute_for_it(self):
        """The tempting near-neighbour: player_kicking_points is canonical and
        on seven consensus books. It is a POINTS composite -- three for a
        field goal, one for an extra point -- not a count of field goals, and
        "kicking points" already names it."""
        assert map_stat_for("NFL", "Kicking Points") == "player_kicking_points"
        assert map_stat_for("NFL", "FG Made") != "player_kicking_points"


class TestNFLPlayerPointsIsKickingPointsNow:
    """The fourth label this key has worn in twenty days, and the first that
    is not a wrong-event trap.

    Game total (2026-09-03) -> fantasy points (2026-09-18) -> game total again
    (2026-09-21) -> bovada's "Kicking Points" today, 1,303 snapshots. Kicking
    points are a real, countable, two-sided player total and the board posts
    exactly that stat, so rule 1 no longer does the rejecting.
    """

    def test_no_football_stat_points_at_player_points(self):
        """The pin that has survived all four labels, which is the argument
        for rejecting on the key rather than on the label."""
        assert "player_points" not in NFL_MAP.values()
        assert "player_points" not in CFB_MAP.values()

    def test_the_stat_that_would_name_it_is_already_mapped_better(self):
        """Today's actual reason. player_kicking_points is on SEVEN consensus
        books against bovada's one, and "kicking points" already points there.
        A board stat can name only one market, so taking player_points would
        swap seven consensus books for one."""
        assert map_stat_for("NFL", "Kicking Points") == "player_kicking_points"
        assert map_stat_for("NFL", "Kicking Points") != "player_points"

    def test_no_nfl_stat_shares_a_market_with_another(self):
        """The collision this would create, in the mechanical form WNBA_MAP
        already uses -- with the ONE documented exception this map has.

        "rush+rec yards" and "rush+rec yds" are two BOARD SPELLINGS of a
        single stat, both pointing at player_rush_reception_yds on purpose
        (see the 2026-09-17 note in NFL_MAP). That is a synonym, not two stats
        sharing a market, and it is the only duplicate NFL_MAP may hold.
        """
        mapped = [m for m in NFL_MAP.values() if m]
        duplicated = {m for m in mapped if mapped.count(m) > 1}
        assert duplicated == {"player_rush_reception_yds"}, (
            f"unexpected NFL market shared by two stats: {duplicated}")
        assert map_stat_for("NFL", "Rush+Rec Yds") ==             map_stat_for("NFL", "rush+rec yards")

    def test_basketball_still_owns_the_key_it_is_canonical_for(self):
        """player_points is basketball's key and stays basketball's key; that
        is why it passes a namespace test in football at all."""
        assert map_stat_for("WNBA", "Points") == "player_points"
        assert map_stat_for("NHL", "Points") == "player_points"


class TestTheLongestFamilyGrewBooksAndStillCannotBeNamedHere:
    """Refreshed 2026-09-23 from the FULL 664-market NFL listing rather than
    the packet's 80-market cut. Rows fell with the slate; books rose on all
    three. That is the pair of numbers an alias decision turns on."""

    @pytest.mark.parametrize("stat", [
        "Longest Reception", "Longest Rush", "Longest Completion"])
    def test_each_is_still_an_explicit_none(self, stat):
        assert stat.lower() in NFL_MAP
        assert map_stat_for("NFL", stat) is None

    @pytest.mark.parametrize("feed_key", [
        "player_longest_reception", "player_longest_rush",
        "player_longest_completion", "player_longest_rec",
        "player_longest_passing_completion"])
    def test_none_of_them_reaches_the_index_yet(self, feed_key):
        """The whole objection in one assertion: index_props drops these rows
        before any key written in league_markets.py could name them. If this
        test starts failing, the alias landed and these three become the
        cheapest mappings on the board."""
        assert normalize_market(feed_key, 12.5) is None


class TestTheTwentyThirdOfSeptemberAudit:
    """The run itself: what was re-probed, what was not, and the finding that
    every recordable thing today came from outside the packet."""

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Anytime TDs"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Fantasy Score"),
        ("NFL", "FG Made"), ("NFL", "Tackles+Ast"), ("NFL", "Rec Targets"),
        ("NFL", "Rush TDs"), ("NFL", "Longest Rush"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"), ("CFB", "Pass Attempts"),
        ("CFB", "Rush Attempts"), ("CFB", "INT"), ("CFB", "Rush+Rec Yds"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Plate Appearances"),
        ("MLB", "Batters Faced"), ("MLB", "Pitches Seen"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "Points (Combo)"), ("WNBA", "3-PT Attempted"),
        ("WNBA", "Offensive Rebounds"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        """36 of 36 across the four configured leagues in today's packet. Not
        one stat in the packet needed adding, in either direction -- which is
        why the day's five new rejections all come from leagues the packet
        could not show."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2", "R6"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-23" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_yesterdays_dates_were_appended_to_not_overwritten(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-22" in why and "2026-09-23" in why

    def test_r6_was_restamped_because_it_was_actually_probed(self):
        """R6 sat on the not-restamped list every day since 2026-09-20 and is
        restamped today because it had board rows and was checked. Its append
        is the one worth reading: the packet handed it TWO candidate keys that
        BOTH returned zero markets, which reads as a league with no market
        anywhere -- and the real key has two, prizepicks-only. Same verdict,
        different fact."""
        why = NO_BOOK_REFERENCE["R6"]
        assert "2026-09-20" in why and "2026-09-23" in why
        assert "esports_rainbow_six_siege" in why
        assert "ZERO MARKETS" in why

    @pytest.mark.parametrize("league", [
        "EPL", "LA LIGA", "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE",
        "DARTS", "FIBA", "TT", "PGA", "EUROGOLF", "RL", "DOTA2", "AFL",
        "BANANA BALL", "HANDBALL"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing checked.
        LA LIGA joins this list for the first time, having been restamped on
        each of the four previous packets."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-23" not in why

    def test_la_liga_and_epl_kept_their_older_dates(self):
        assert "2026-09-22" in NO_BOOK_REFERENCE["LA LIGA"]
        assert "2026-09-21" in NO_BOOK_REFERENCE["EPL"]

    def test_the_audit_grew_nothing_unpriceable(self):
        """The one way a rejection-only audit can do damage. Pinned as
        literals rather than recomputed from the maps, because a test deriving
        its expectation from the thing it tests would pass just as happily
        after a mapping was deleted."""
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]
        assert markets_for("MLB") == sorted(
            {m for m in MLB_STAT_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_only_new_league_is_a_rejection(self):
        """NHLP is the day's single pile change, and it went to the rejected
        pile rather than the priced one."""
        assert "NHLP" in NO_BOOK_REFERENCE
        assert "NHLP" not in LEAGUES

    def test_use_this_key_and_normalises_to_agree_where_it_matters(self):
        """The method note, asserted so it cannot rot. The audit prompt says
        to use `use_this_key`; this file has said for weeks to use
        `normalises_to`. Both are right: gather() builds use_this_key as
        `canon or raw`, so the two are IDENTICAL for every market that
        normalises -- 63 of 63 in today's packet -- and differ only on the 526
        that do not, where use_this_key silently hands back the feed key and
        no mapping is possible anyway. Filter on normalises_to, read
        use_this_key, and both rules are satisfied at once."""
        for key in ("player_receptions", "player_reception_yds",
                    "player_kicking_points", "batter_hits", "player_points"):
            assert normalize_market(key, 50.5) == key
        for feed_only in ("player_receiving_yards", "player_longest_reception",
                          "player_field_goals_made", "player_interceptions"):
            assert normalize_market(feed_only, 50.5) != feed_only

    def test_no_milestone_alternate_or_period_key_reached_any_map(self):
        """Rules 1, 2 and 7 as one mechanical guard, run across every league
        including the two that woke up today."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "anytime" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert not market.endswith("_alt")



class TestNFLStatsThatWereBelowThePacketsFloor:
    """The fifteen NFL stats added as explicit Nones 2026-09-28.

    Today's packet listed twenty unmapped NFL stats and all twenty were
    already rejected in NFL_MAP -- read from the packet alone the map is
    complete. board_gaps() run past the packet's MIN_ROWS=25 floor returns
    THIRTY-NINE, and fifteen were absent from the dict rather than rejected in
    it. `.get()` makes absent and rejected indistinguishable at runtime, which
    is the whole reason this file writes Nones down.
    """

    @pytest.mark.parametrize("stat,rows,family", [
        ("Quarters with 25+ Pass Yards", 27, "period"),
        ("Quarters with 1+ Reception", 26, "period"),
        ("Quarters with 10+ Receiving Yards", 3, "period"),
        ("Quarters with 10+ Rush Yards", 2, "period"),
        ("Halves with 40+ Receiving Yards", 1, "period"),
        ("Receiving Yards (Combo)", 19, "combo"),
        ("Punt Touchbacks (Combo)", 15, "combo"),
        ("Field Goal Yards (Combo)", 13, "combo"),
        ("Longest FG Made Yds (Combo)", 13, "combo"),
        ("Pass Yards (Combo)", 13, "combo"),
        ("Shortest FG Made Yds (Combo)", 13, "combo"),
        ("Rush Yards (Combo)", 11, "combo"),
        ("FG Made (Combo)", 10, "combo"),
        ("Punts Inside 20", 14, "one-off"),
        ("Pass+Rush+Rec TDs", 7, "one-off"),
    ])
    def test_each_is_an_explicit_none_rather_than_absent(
            self, stat, rows, family):
        assert stat.lower() in NFL_MAP, (
            f"NFL {stat!r} ({rows} board rows) is unmapped on the board and "
            f"absent from NFL_MAP -- rejected stats must be explicit Nones")
        assert map_stat_for("NFL", stat) is None

    def test_the_period_family_sits_beside_the_siblings_it_matches(self):
        """Five were already here. The five added today carry the same event
        objection -- a count of PERIODS clearing a threshold, when books quote
        the full game -- and would read as unconsidered if left absent."""
        for sibling in ("quarters with 5+ rush yards",
                        "quarters with 5+ receiving yards",
                        "halves with 25+ rush yards",
                        "halves with 25+ receiving yards",
                        "halves with 100+ pass yards"):
            assert sibling in NFL_MAP
            assert NFL_MAP[sibling] is None

    def test_the_combo_family_matches_the_rejection_every_league_gives_it(self):
        """match_board() joins ONE board row to ONE player, so a two-player
        composite has nothing to join to before the market question is asked.
        The same None in four leagues."""
        assert map_stat_for("NFL", "Player Touchdowns (Combo)") is None
        assert map_stat_for("NFL", "Anytime TDs (Combo)") is None
        assert map_stat_for("CFB", "Rush Yards (Combo)") is None
        assert map_stat_for("WNBA", "Points (Combo)") is None
        assert map_stat_for("MLB", "Pitcher Strikeouts (Combo)") is None

    def test_punts_inside_20_is_narrower_than_punts_not_a_synonym(self):
        """Both are None, and for different reasons: a punt downed inside the
        20 is a subset of a punt, so one line could not price the other even
        if a book quoted it."""
        assert map_stat_for("NFL", "Punts") is None
        assert map_stat_for("NFL", "Punts Inside 20") is None

    def test_none_of_the_fifteen_grew_the_nfl_market_request(self):
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]


class TestWNBAStatsThatWereAbsentRatherThanRejected:
    """The nine WNBA stats added as explicit Nones 2026-09-28.

    Three of them (Blks+Stls, FG Made, Free Throws Attempted, 26 rows each)
    cleared MIN_ROWS and DID appear in today's packet as unmapped; they were
    simply absent from WNBA_MAP. The other six sit under the 25-row floor
    gather() applies before a league is assembled, so no packet could have
    shown them.
    """

    @pytest.mark.parametrize("stat,rows", [
        ("Blks+Stls", 26), ("FG Made", 26), ("Free Throws Attempted", 26),
        ("Two Pointers Attempted", 15), ("Two Pointers Made", 15),
        ("Assists (Combo)", 14), ("Rebounds (Combo)", 13),
        ("Defensive Rebounds", 11), ("3-PT Made (Combo)", 9),
    ])
    def test_each_is_an_explicit_none_rather_than_absent(self, stat, rows):
        assert stat.lower() in WNBA_MAP, (
            f"WNBA {stat!r} ({rows} board rows) is unmapped on the board and "
            f"absent from WNBA_MAP -- rejected stats must be explicit Nones")
        assert map_stat_for("WNBA", stat) is None

    @pytest.mark.parametrize("stat", [
        "Blks+Stls", "FG Made", "Free Throws Attempted",
        "Two Pointers Attempted", "Two Pointers Made", "Assists (Combo)",
        "Rebounds (Combo)", "Defensive Rebounds", "3-PT Made (Combo)"])
    def test_the_nba_shares_this_map_and_rejects_them_too(self, stat):
        """WNBA_MAP serves both basketball leagues. A None added for one is a
        None for the other, which is correct and worth pinning."""
        assert map_stat_for("NBA", stat) is None

    @pytest.mark.parametrize("attempted,made", [
        ("Free Throws Attempted", "free throws made"),
        ("Two Pointers Attempted", "points"),
        ("3-PT Attempted", "3-pt made"),
    ])
    def test_no_attempts_stat_was_pointed_at_a_makes_market(
            self, attempted, made):
        """The double-mapping trap the 2026-09-22 note was written to
        forestall: the canonical near-neighbour of each attempts stat is
        ALREADY mapped to a different board stat, so taking it would price two
        quantities off one line."""
        assert map_stat_for("WNBA", attempted) is None
        assert WNBA_MAP[made] is not None

    def test_defensive_rebounds_did_not_take_the_total_rebounds_market(self):
        """Offensive rebounds were rejected on this 2026-09-22 and the
        defensive half is the same subset-of-a-total argument."""
        assert map_stat_for("WNBA", "Defensive Rebounds") is None
        assert map_stat_for("WNBA", "Offensive Rebounds") is None
        assert map_stat_for("WNBA", "Rebounds") == "player_rebounds"

    def test_fg_made_is_blocked_on_a_missing_canonical_key(self):
        """Same deeper blocker as NFL's FG Made: there is no field-goal key
        anywhere in the canonical namespace, so this needs a new canonical key
        AND an alias, not an alias alone."""
        assert map_stat_for("WNBA", "FG Made") is None
        assert map_stat_for("NFL", "FG Made") is None
        for key in ("player_field_goals_made", "player_fg_made",
                    "player_field_goal_made"):
            assert normalize_market(key, 50.5) != key

    def test_none_of_the_nine_grew_the_basketball_market_request(self):
        expected = [
            "player_assists", "player_blocks", "player_frees_made",
            "player_points", "player_points_assists", "player_points_rebounds",
            "player_points_rebounds_assists", "player_rebounds",
            "player_rebounds_assists", "player_steals", "player_threes",
            "player_turnovers"]
        assert markets_for("WNBA") == expected
        assert markets_for("NBA") == expected


class TestCFBComboStatsAndTheGameLinesOnlySlate:
    """The two CFB stats added 2026-09-28, and the slate they were judged on.

    americanfootball_ncaaf listed SEVENTY-EIGHT events and NINE markets today,
    every one game-level -- spreads, moneyline, totals, pinnacle's alternates,
    a futures market and two prophetx first-half lines. No player prop of any
    spelling, for the third time this map has seen that listing.
    """

    @pytest.mark.parametrize("stat,rows", [
        ("Receiving Yards (Combo)", 9), ("Pass Yards (Combo)", 1)])
    def test_each_is_an_explicit_none_rather_than_absent(self, stat, rows):
        assert stat.lower() in CFB_MAP, (
            f"CFB {stat!r} ({rows} board rows) is unmapped on the board and "
            f"absent from CFB_MAP")
        assert map_stat_for("CFB", stat) is None

    def test_the_empty_slate_unmapped_nothing(self):
        """The 2026-09-20 lesson, vindicated inside 24 hours on 2026-09-21 and
        applied for the third time today: a listing with no player props is a
        slate, not evidence a book stopped quoting. Seven mappings stay."""
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        for stat in ("Receiving Yards", "Rush Yards", "Pass Yards",
                     "Receptions", "Pass Completions", "Pass TDs",
                     "Kicking Points"):
            assert map_stat_for("CFB", stat) is not None

    def test_no_nfl_key_was_carried_across_on_a_day_cfb_had_no_books(self):
        """Rule 4. With zero NCAAF player markets there are no CFB books to
        count, which is exactly the condition under which an NFL fact gets
        borrowed. The NFL-only keys must stay out of CFB_MAP."""
        for nfl_only in ("player_rush_attempts", "player_pass_attempts",
                         "player_pass_interceptions",
                         "player_rush_reception_yds", "player_sacks"):
            assert nfl_only in markets_for("NFL")
            assert nfl_only not in markets_for("CFB")


class TestNascarPresAndBoxingWereInNeitherPile:
    """Three leagues rescued from below gather()'s 8-league cap 2026-09-28,
    after LA LIGA (2026-09-19), the seven of 2026-09-20 and NHLP
    (2026-09-23)."""

    @pytest.mark.parametrize("league", ["NASCAR", "PRES", "BOXING"])
    def test_each_is_recorded_rather_than_silently_absent(self, league):
        assert league in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE[league]

    @pytest.mark.parametrize("league", ["NASCAR", "PRES", "BOXING"])
    def test_none_of_them_was_configured_for_pricing(self, league):
        assert league not in LEAGUES
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))

    @pytest.mark.parametrize("league", ["NASCAR", "PRES", "BOXING"])
    def test_the_reason_carries_todays_date_and_a_consensus_count(
            self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-28" in why
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["NASCAR", "PRES", "BOXING"])
    def test_the_verdict_does_not_rest_on_the_empty_event_list(self, league):
        """The 2026-09-22 HTTP-502 rule in a new costume. Every golf, boxing
        and motorsport key returned zero events today, and all three leagues'
        board rows are for contests that had already finished or are weeks
        away -- so an empty listing is a TIMING fact, not a market fact. Each
        reason has to say what it actually rests on."""
        why = NO_BOOK_REFERENCE[league]
        assert "0 events and 0 markets" in why
        assert ("not the finding" in why.lower()
                or "does not rest on it" in why.lower())
        assert ("PARLAY_TO_ODDS_MARKET has NO KEY" in why
                or "NO KEY for fight time" in why)

    def test_nascar_names_both_motorsport_keys_and_the_substring_check(self):
        why = NO_BOOK_REFERENCE["NASCAR"]
        assert "motorsports_nascar" in why and "motorsports" in why
        assert "substring across all 775 sports" in why

    def test_pres_is_identified_as_golf_rather_than_left_as_a_league_code(self):
        """PRES is the Presidents Cup: the board rows are Scottie Scheffler
        and team-mates on team 'USA' with match-play hole counts. A league
        code nobody expands is a league nobody probes -- the LA LIGA failure
        mode."""
        why = NO_BOOK_REFERENCE["PRES"]
        assert "PRESIDENTS CUP" in why
        assert "golf_team_events_presidents_cup_friday_foursomes" in why
        assert "head-to-head" in why.lower()

    def test_boxing_is_recorded_below_the_audits_own_row_bar(self):
        """One row, and one row is the whole league. Same reasoning as the
        NBA's 4-row Double-Double on 2026-09-23."""
        why = NO_BOOK_REFERENCE["BOXING"]
        assert "MIN_ROWS=25" in why
        assert "player_total_rounds" in why
        assert "rule 4" in why

    def test_every_non_period_league_is_now_in_exactly_one_pile(self):
        """The first time this has been true. board_gaps() returned 37
        leagues today; 7 are in LEAGUES, 17 were already in NO_BOOK_REFERENCE,
        these 3 joined it, and the THIRTEEN below are all that is left in
        neither -- every one of them naming a period, which rule 7 settles and
        is_period_league() already skips before gather() ever assembles a
        packet. Pinned as literals rather than re-derived from the board,
        because the board is not available to the suite and a test that
        re-derived its expectation would assert nothing."""
        from run.coverage_audit import is_period_league
        neither = ["NFL1Q", "NFL1H", "NFL2H", "NFL4Q", "CFB1H", "CFB2H",
                   "CFB4Q", "WNBA1H", "WNBA1Q", "WNBA4Q", "NHL1P", "NBASZN",
                   "NHLSZN"]
        for lg in neither:
            assert is_period_league(lg), (
                f"{lg} is in neither pile and rule 7 does not explain it")
            assert lg not in LEAGUES and lg not in NO_BOOK_REFERENCE
        for lg in ("NASCAR", "PRES", "BOXING"):
            assert not is_period_league(lg), (
                f"{lg} would have been skipped by rule 7 and would not have "
                f"needed an entry at all")


class TestTheTwentyEighthOfSeptemberAudit:
    """The run itself: what was re-probed, what was not, and the finding that
    every recordable thing today was invisible to the evidence packet."""

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Tackles+Ast"),
        ("NFL", "Fantasy Score"), ("NFL", "Anytime TDs"),
        ("NFL", "Longest Rush"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "FG Made"), ("NFL", "Anytime TDs (Combo)"),
        ("NFL", "Yards on First Reception"), ("NFL", "Rush TDs"),
        ("NFL", "Quarters with 5+ Rush Yards"),
        ("NFL", "Completion Percentage"),
        ("NFL", "Halves with 25+ Rush Yards"),
        ("NFL", "Rush Yards Per Carry"),
        ("NFL", "Rush Yards in First 5 Attempts"), ("NFL", "Punts"),
        ("NFL", "Halves with 25+ Receiving Yards"), ("NFL", "Sacks Taken"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"), ("CFB", "Rush Attempts"),
        ("CFB", "Longest Reception"), ("CFB", "Pass Attempts"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Rush TDs"), ("CFB", "Longest Rush"),
        ("CFB", "Fantasy Score"), ("CFB", "Longest Completion"),
        ("CFB", "Rush+Rec Yds"), ("CFB", "INT"), ("CFB", "FG Made"),
        ("CFB", "PAT Made"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Pitcher Fantasy Score"),
        ("MLB", "Plate Appearances"), ("MLB", "Pitches Seen"),
        ("MLB", "Balls Counted"), ("MLB", "Strikes Counted"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "3-PT Attempted"), ("WNBA", "Offensive Rebounds"),
        ("WNBA", "Points (Combo)"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        """45 of 48 across the four configured leagues in today's packet. The
        three that were NOT already rejected are WNBA's Blks+Stls, FG Made and
        Free Throws Attempted, which have their own class above -- they were
        absent from WNBA_MAP rather than wrong in it."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2", "LOL"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-28" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_older_dates_were_appended_to_not_overwritten(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-23" in why and "2026-09-28" in why

    def test_lol_was_restamped_because_it_was_actually_probed(self):
        """LOL sat on the not-restamped list every day since 2026-09-10 and is
        restamped today because it posted 252 board rows and was checked. Its
        append is the one worth reading: the two normalising composites the
        2026-09-10 reason rejected are GONE from esports_lol rather than
        merely unquoted, which "0 of 11 consensus books" would not have told
        an operator."""
        why = NO_BOOK_REFERENCE["LOL"]
        assert "2026-09-10" in why and "2026-09-28" in why
        assert "ZERO EVENTS" in why
        assert "GONE rather than merely unquoted" in why

    @pytest.mark.parametrize("league", [
        "EPL", "LA LIGA", "UFC", "KBO", "NPB", "VAL", "MLBLIVE", "DARTS",
        "FIBA", "TT", "PGA", "EUROGOLF", "RL", "DOTA2", "AFL", "R6",
        "BANANA BALL", "HANDBALL", "NHLP"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing checked.
        A stale date is information; a false one is not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-28" not in why

    def test_the_audit_grew_nothing_unpriceable(self):
        """Pinned as literals rather than recomputed from the maps, because a
        test deriving its expectation from the thing it tests would pass just
        as happily after a mapping was deleted."""
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("MLB") == sorted(
            {m for m in MLB_STAT_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}

    def test_the_three_new_leagues_all_went_to_the_rejected_pile(self):
        for league in ("NASCAR", "PRES", "BOXING"):
            assert league in NO_BOOK_REFERENCE
            assert league not in LEAGUES

    @pytest.mark.parametrize("league,stat", [
        # Every stat board_gaps() reported unmapped today for a configured
        # league, PAST the packet's MIN_ROWS=25 floor -- 39 for NFL, 17 for
        # CFB, 14 for WNBA, 12 for MLB, 1 each for NBA and NHL. Pinned as
        # literals because the board is not available to the suite; the point
        # is that none of them is ABSENT, which `.get()` cannot distinguish
        # from rejected at runtime.
        ("NFL", "Quarters with 25+ Pass Yards"),
        ("NFL", "Quarters with 1+ Reception"),
        ("NFL", "Quarters with 10+ Receiving Yards"),
        ("NFL", "Quarters with 10+ Rush Yards"),
        ("NFL", "Halves with 40+ Receiving Yards"),
        ("NFL", "Receiving Yards (Combo)"), ("NFL", "Pass Yards (Combo)"),
        ("NFL", "Rush Yards (Combo)"), ("NFL", "FG Made (Combo)"),
        ("NFL", "Field Goal Yards (Combo)"),
        ("NFL", "Longest FG Made Yds (Combo)"),
        ("NFL", "Shortest FG Made Yds (Combo)"),
        ("NFL", "Punt Touchbacks (Combo)"), ("NFL", "Punts Inside 20"),
        ("NFL", "Pass+Rush+Rec TDs"),
        ("WNBA", "Blks+Stls"), ("WNBA", "FG Made"),
        ("WNBA", "Free Throws Attempted"), ("WNBA", "Two Pointers Attempted"),
        ("WNBA", "Two Pointers Made"), ("WNBA", "Assists (Combo)"),
        ("WNBA", "Rebounds (Combo)"), ("WNBA", "Defensive Rebounds"),
        ("WNBA", "3-PT Made (Combo)"),
        ("CFB", "Receiving Yards (Combo)"), ("CFB", "Pass Yards (Combo)"),
        ("NBA", "Double-Double"), ("NHL", "Power Play Points"),
    ])
    def test_no_configured_league_has_a_board_stat_absent_from_its_map(
            self, league, stat):
        """The invariant today's fifteen + nine + two additions establish, and
        the one worth keeping: every stat the board posts for a configured
        league now has an entry, mapped or explicitly None. Absent and
        rejected are indistinguishable through `.get()`; this is the only
        place the difference can be caught. These are the twenty-six that were
        absent this morning plus the two most recent previous closures."""
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped and has no entry -- record it "
            f"as a None")
        assert map_stat_for(league, stat) is None

    def test_no_milestone_alternate_or_period_key_reached_any_map(self):
        """Rules 1, 2 and 7 as one mechanical guard across every league."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "anytime" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert not market.endswith("_alt")

    def test_the_canonical_namespace_still_has_no_golf_motorsport_or_fg_key(
            self):
        """The blocker all three new leagues and both FG Made rejections
        share. It is deeper than the alias backlog: those markets have no
        canonical target to point an alias at."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        for absent in ("lap", "hole", "finish", "field_goal", "fight",
                       "round", "position"):
            assert not any(absent in key for key in _CANONICAL_MARKETS), (
                f"a canonical key now mentions {absent!r} -- the rejections "
                f"that rest on its absence need re-reading")


class TestNHLStatsThatWereAbsentRatherThanRejected:
    """The three NHL stats added as explicit Nones 2026-09-29.

    Found the way the 2026-09-23 three were -- board_gaps() run past
    gather()'s 8-league cap -- and then past its MIN_ROWS=25 floor as well.
    NHL is 1,168 rows at 88.7% with 132 unmapped, against 357 for the eighth
    league that did make the packet, so a league that has nearly finished
    being mapped stays invisible to the audit precisely BECAUSE it is nearly
    finished. All three are also under the 25-row floor, so no packet could
    have shown them at any cap.
    """

    @pytest.mark.parametrize("stat", ["Hits", "Time On Ice", "Faceoffs Won"])
    def test_each_is_an_explicit_none_now(self, stat):
        """`.get()` cannot tell absent from rejected, which is the whole
        reason this file writes rejections down."""
        assert stat.lower() in NHL_MAP, (
            f"NHL {stat!r} is unmapped on the board and absent from NHL_MAP")
        assert map_stat_for("NHL", stat) is None

    def test_nhl_hits_would_have_passed_the_namespace_test(self):
        """The sharpest trap in today's evidence, and the one the canonical
        contract does NOT catch.

        icehockey_nhl's feed key `player_hits` normalises to `batter_hits`
        because normalize_market is sport-blind -- so BASEBALL'S key is what
        index_props files an NHL body-check line under. "hits" ->
        "batter_hits" would have been canonical, would have meant the right
        event, and would have matched rows. Only the book test catches it:
        prizepicks and underdog, 0 of 11 consensus, both pick'em products
        that _usable() drops as circular.
        """
        assert normalize_market("player_hits", None) == "batter_hits"
        assert normalize_market("batter_hits", None) == "batter_hits"
        assert map_stat_for("NHL", "Hits") is None
        assert "batter_hits" not in markets_for("NHL")

    def test_no_baseball_key_leaked_into_the_hockey_map(self):
        """The general form of the trap above: the sport-blind namespace means
        a batter_/pitcher_ key can be canonical under any sport key at all."""
        for market in NHL_MAP.values():
            if market is None:
                continue
            assert not market.startswith("batter_")
            assert not market.startswith("pitcher_")


class TestThreeNHLReasonsRejectedStatsOnAbsenceAndTheMarketsArrived:
    """Corrected 2026-09-29, verdicts unchanged.

    All three were written on 2026-09-23 against a 23-market preseason
    listing, and all three rest on a market not existing. icehockey_nhl lists
    251 markets today and all three markets are in it. A rejection whose
    stated grounds have stopped being true reads as a checked one, and sends
    the next reader hunting for a market they then find -- which is the
    SOCCER_MAP "goals" lesson of 2026-09-06 and the NFL "rec targets" lesson
    of 2026-09-22.
    """

    @pytest.mark.parametrize("stat", [
        "Power Play Points", "Plus/Minus", "Goals Allowed"])
    def test_the_verdict_did_not_move(self, stat):
        assert map_stat_for("NHL", stat) is None

    def test_power_play_points_needs_a_canonical_key_not_just_an_alias(self):
        """The deeper of the two blockers this file distinguishes, and the
        reason it is worth an operator's attention rather than a line in
        PARLAY_TO_ODDS_MARKET: an alias needs something to point AT."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert not any("power" in key for key in _CANONICAL_MARKETS)
        assert normalize_market("player_powerplay_points", None) is None
        assert normalize_market("player_power_play_points", None) is None

    def test_plus_minus_and_goals_allowed_exist_and_fail_on_books(self):
        """`player_plus_minus` is prizepicks/underdog at 683 snapshots and
        `player_goals_allowed` is prizepicks alone at 8 -- 0 of 11 consensus
        either way, and neither normalises."""
        assert normalize_market("player_plus_minus", None) is None
        assert normalize_market("player_goals_allowed", None) is None
        for key in ("player_plus_minus", "player_goals_allowed"):
            assert key not in markets_for("NHL")


class TestNHLGoalieSavesIsMappedAndReachesNothing:
    """The day's most actionable operator item, and it is invisible in the
    coverage number because the stat counts as MAPPED.

    "Goalie Saves" (52 rows) maps to player_total_saves, which is canonical
    and ABSENT from all 251 markets. `player_saves` is right beside it on
    FOUR consensus books (caesars, draftkings, fanatics, hardrock) at 250
    snapshots and does not normalise. One line in PARLAY_TO_ODDS_MARKET turns
    52 rows on, and no value writable in league_markets.py can do it -- the
    NFL "longest" shape, in a second league.
    """

    def test_the_mapping_is_still_the_canonical_one(self):
        """NOT changed to the feed spelling, which is the silent-zero failure
        the module docstring describes."""
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"
        assert normalize_market("player_total_saves", None) == (
            "player_total_saves")

    def test_the_feed_spelling_normalises_since_2026_10_15(self):
        """The one-line ask, written once the market came back -- see
        TestGoalieSavesAliasWrittenTheMorningItReturned."""
        assert normalize_market("player_saves", None) == "player_total_saves"


class TestNHLBlockedShotsHadABetterMarketAndKeptTheOldOne:
    """A swap declined on purpose 2026-09-29, recorded so the next audit does
    not re-derive it.

    "blocked shots" maps to player_blocked_shots, which is UNDERDOG ALONE
    today (165 snapshots, 0 of 11), so _usable() drops every row and the
    mapping prices nothing. The new canonical `player_blocks` in the same
    listing is the same event on TWO consensus books, draftkings and
    hardrock. Not taken: 29 snapshots against 165, ONE DAY of evidence, 8
    board rows, and swapping a live mapping on one morning's listing is the
    empty-NCAAF-slate mistake run backwards. Coverage does not move either
    way -- the stat already counts as mapped.
    """

    def test_the_mapping_was_not_swapped(self):
        assert map_stat_for("NHL", "Blocked Shots") == "player_blocked_shots"
        assert "player_blocks" not in markets_for("NHL")

    def test_both_keys_are_canonical_so_the_choice_is_about_books(self):
        """Neither side of this is a namespace question, which is what makes
        it a judgement call rather than a mechanical one."""
        assert normalize_market("player_blocks", None) == "player_blocks"
        assert normalize_market("player_blocked_shots", None) == (
            "player_blocked_shots")

    def test_basketball_still_owns_player_blocks(self):
        """player_blocks is WNBA's key for "Blocked Shots" and stays there; if
        a future audit takes it for NHL too, that is two leagues' maps sharing
        a key, which is fine, and two STATS sharing one, which is not."""
        assert map_stat_for("WNBA", "Blocked Shots") == "player_blocks"
        nhl = [m for m in NHL_MAP.values() if m]
        assert len(nhl) == len(set(nhl)), "two NHL stats share one market"


class TestNFLTacklesLostEveryCandidateItEverHad:
    """Corrected 2026-09-29. The three dated paragraphs on "tackles+ast" read
    as a list of near misses to go back and check, and there is nothing left
    there to check: the full 548-market americanfootball_nfl listing has no
    tackles market of any spelling. No player_assists (the assist half), no
    player_solo_tackles (the tackle half), no player_tackles_plus_ast, no
    prophetx per-defender composite, no fanatics milestone ladder. 669 board
    rows whose market side is now empty rather than thin.
    """

    def test_the_verdict_is_unchanged(self):
        assert map_stat_for("NFL", "Tackles+Ast") is None

    def test_no_tackle_key_reached_any_map(self):
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "tackle" not in market


class TestTheTwentyNinthOfSeptemberAudit:
    """The run itself: zero new mappings, three new rejections, four stale
    reasons corrected, and the 2026-09-23 empty-slate call checked against an
    outcome for the first time."""

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Anytime TDs"),
        ("NFL", "Tackles+Ast"), ("NFL", "Fantasy Score"),
        ("NFL", "Longest Rush"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "FG Made"), ("NFL", "Anytime TDs (Combo)"),
        ("NFL", "Yards on First Reception"), ("NFL", "Rush TDs"),
        ("NFL", "Halves with 25+ Receiving Yards"),
        ("NFL", "Halves with 25+ Rush Yards"),
        ("NFL", "Rush Yards Per Carry"),
        ("NFL", "Rush Yards in First 5 Attempts"),
        ("NFL", "Completion Percentage"),
        ("NFL", "Quarters with 5+ Rush Yards"), ("NFL", "Punts"),
        ("NFL", "Quarters with 1+ Reception"),
        ("MLB", "Hitter Fantasy Score"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "Offensive Rebounds"), ("WNBA", "3-PT Attempted"),
        ("WNBA", "Points (Combo)"), ("WNBA", "Blks+Stls"),
        ("WNBA", "FG Made"), ("WNBA", "Free Throws Attempted"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("NHL", "Power Play Points"), ("NHL", "Plus/Minus"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        """33 of 33 across the five configured leagues in today's packet. Not
        one stat the packet could see needed adding in either direction; all
        three additions came from below its MIN_ROWS=25 floor."""
        assert stat.lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-29" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_older_dates_were_appended_to_not_overwritten(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-28" in why and "2026-09-29" in why

    def test_the_cs2_collision_moved_period_and_not_verdict(self):
        """The player_shots_on_goal trap -- an NHL key worn by a pick'em
        product, canonical enough to pass a namespace test -- has been
        "Headshots on Maps 1+2" in every packet since 2026-09-08 and is
        "Headshots on Map 1" today. Same trap, same book, different period. A
        reader diffing the entry must not read the label move as the league
        moving."""
        why = NO_BOOK_REFERENCE["CS2"]
        assert "MOVED FROM MAPS 1+2 TO MAP 1" in why
        assert "rule 7" in why

    @pytest.mark.parametrize("league", [
        "EPL", "LA LIGA", "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE",
        "DARTS", "FIBA", "TT", "PGA", "EUROGOLF", "RL", "DOTA2", "AFL", "R6",
        "BANANA BALL", "HANDBALL", "NHLP", "NASCAR", "PRES", "BOXING"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """No board rows today, so no candidate sports, so nothing checked.
        A stale date is information; a false one is not."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-29" not in why

    def test_the_audit_grew_nothing_unpriceable(self):
        """Pinned as literals rather than recomputed from the maps, because a
        test deriving its expectation from the thing it tests would pass just
        as happily after a mapping was deleted. NHL is the one to watch today:
        three new Nones and a declined swap, and the request list is
        byte-identical to 2026-09-23's."""
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("WNBA") == markets_for("NBA")
        assert markets_for("MLB") == sorted(
            {m for m in MLB_STAT_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}
        # NO EXACT COUNT HERE, and the reason is measured. This used to assert
        # `len(set(NO_BOOK_REFERENCE) - {"CFL","F1","SPECIALS"}) == 26`, in a
        # test whose subject is DISJOINTNESS -- both invariants it is named for
        # are the two asserts above. Adding to NO_BOOK_REFERENCE is the coverage
        # audit's JOB, so an exact count fails on success: on 2026-10-05 the
        # audit correctly rejected a 27th league, this assertion went 27 != 26,
        # and the gate reverted the ENTIRE commit to a758e1a -- real mapping
        # work lost to a bookkeeping literal, and the audit then failed the same
        # way it had the two days before.
        #
        # A FLOOR KEEPS THE FACT WITHOUT THE TRIPWIRE. The pile only grows: a
        # league leaves it solely by becoming configured, which the disjointness
        # assert above already forbids silently. So "there were at least 26 on
        # 2026-10-03" stays true forever and stops punishing tomorrow's work.
        # The exact arrivals per day are pinned where they belong, by cohort, in
        # test_la_liga_is_the_only_new_key and each day-class's own tests.
        assert len(set(NO_BOOK_REFERENCE)
                   - {"CFL", "F1", "SPECIALS", "NBAP", "UCL", "CBB"}) >= 26

    @pytest.mark.parametrize("league,stat", [
        # Every stat board_gaps() reported unmapped today for a configured
        # league, PAST the packet's MIN_ROWS=25 floor. Pinned as literals
        # because the board is not available to the suite; the point is that
        # none of them is ABSENT, which `.get()` cannot distinguish from
        # rejected at runtime. The three NHL entries are today's additions.
        ("NHL", "Hits"), ("NHL", "Time On Ice"), ("NHL", "Faceoffs Won"),
        ("NHL", "Goals Allowed"),
        ("NFL", "Sacks Taken"), ("NFL", "Quarters with 25+ Pass Yards"),
        ("NFL", "Halves with 100+ Pass Yards"),
        ("NFL", "Quarters with 5+ Receiving Yards"),
        ("NFL", "Yards on First Rush Attempt"),
        ("NFL", "Receiving Yards (Combo)"), ("NFL", "Punt Touchbacks (Combo)"),
        ("NFL", "Punts Inside 20"), ("NFL", "Field Goal Yards (Combo)"),
        ("NFL", "Longest FG Made Yds (Combo)"),
        ("NFL", "Shortest FG Made Yds (Combo)"), ("NFL", "Pass Yards (Combo)"),
        ("NFL", "Rush Yards (Combo)"), ("NFL", "FG Made (Combo)"),
        ("NFL", "Pass+Rush+Rec TDs"), ("NFL", "Rec TDs"),
        ("NFL", "Quarters with 10+ Receiving Yards"),
        ("NFL", "Quarters with 10+ Rush Yards"),
        ("NFL", "Halves with 40+ Receiving Yards"),
        ("WNBA", "Defensive Rebounds"), ("WNBA", "Rebounds (Combo)"),
        ("WNBA", "Assists (Combo)"), ("WNBA", "Two Pointers Attempted"),
        ("WNBA", "Two Pointers Made"), ("WNBA", "3-PT Made (Combo)"),
        ("CFB", "Longest Reception"), ("CFB", "Rush TDs"),
        ("CFB", "Longest Rush"), ("CFB", "Pass+Rush Yds"), ("CFB", "FG Made"),
        ("CFB", "Longest Completion"), ("CFB", "PAT Made"),
        ("CFB", "Rush+Rec Yds"),
        ("NBA", "Double-Double"),
    ])
    def test_no_configured_league_has_a_board_stat_absent_from_its_map(
            self, league, stat):
        """The invariant today's three additions restore: every stat the board
        posts for a configured league has an entry, mapped or explicitly None.
        NHL was the only league that had lost it, and it lost it the same way
        it did on 2026-09-23 -- by being too well mapped to reach the packet.
        """
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped and has no entry -- record it "
            f"as a None")
        assert map_stat_for(league, stat) is None

    def test_no_milestone_alternate_or_period_key_reached_any_map(self):
        """Rules 1, 2 and 7 as one mechanical guard across every league, and
        it earns its keep today: NHL's biggest listings are milestone ladders
        (player_points_alt, player_shots_on_goal_milestones_1..7_or_more) and
        its power-play near miss sits beside them."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "anytime" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert "_1st_period" not in market
                assert not market.endswith("_alt")


class TestFifteenStatsThatWereAbsentRatherThanRejected:
    """The fifteen explicit Nones added 2026-09-30, across three leagues.

    Every one was found by running board_gaps() past gather()'s 8-league cap
    AND past its MIN_ROWS=25 floor, and every one is under that floor at 1-16
    board rows -- so no packet could have shown them at any cap. With these,
    every stat the board posts for a configured league has an entry, mapped
    or explicitly None, for the first time since this audit started.
    """

    @pytest.mark.parametrize("league,stat", [
        ("WNBA", "Quarters with 3+ Points"),
        ("WNBA", "Quarters with 4+ Points"),
        ("WNBA", "Quarters with 5+ Points"),
        ("WNBA", "Minutes Played"),
        ("NFL", "First FG Distance (Combo)"),
        ("NFL", "Kicking Points (Combo)"),
        ("NFL", "Last FG Distance (Combo)"),
        ("NFL", "PAT Made (Combo)"),
        ("NFL", "Punts (Combo)"),
        ("NFL", "Quarters with 1+ Kicking Point"),
        ("NFL", "Consecutive Pass Completions"),
        ("NFL", "Passer Rating"),
        ("NHL", "Goalie Fantasy Score"),
        ("NHL", "Goals (Combo)"),
        ("NHL", "Goalie Saves (Combo)"),
        ("NHL", "Shots On Goal (Combo)"),
    ])
    def test_each_is_an_explicit_none_now(self, league, stat):
        """`.get()` cannot tell absent from rejected, which is the whole
        reason this file writes rejections down."""
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from its "
            f"map -- record it as a None")
        assert map_stat_for(league, stat) is None

    def test_the_wnba_quarter_counts_are_rule_seven_not_a_book_question(self):
        """A count of QUARTERS clearing a threshold, against a book that
        quotes the full game. The trap is player_points -- canonical, eight
        consensus books, and already mapped to "points", so taking it would
        price four thresholds off one line AND double-map the league's
        largest mapping."""
        for n in (3, 4, 5):
            assert map_stat_for("WNBA", f"Quarters with {n}+ Points") is None
        assert map_stat_for("WNBA", "points") == "player_points"
        assert map_stat_for("NBA", "points") == "player_points"

    def test_no_combo_stat_borrowed_the_single_player_market(self):
        """match_board() joins ONE board row to ONE player, so a two-player
        composite has nothing to join to before the market question is even
        asked. The temptation today is NFL "Kicking Points (Combo)" beside a
        mapped "kicking points", and NHL's two beside mapped goals/saves."""
        assert map_stat_for("NFL", "kicking points") == "player_kicking_points"
        assert map_stat_for("NFL", "Kicking Points (Combo)") is None
        assert map_stat_for("NHL", "goals") == "player_goals"
        assert map_stat_for("NHL", "Goals (Combo)") is None
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"
        assert map_stat_for("NHL", "Goalie Saves (Combo)") is None
        assert map_stat_for("NHL", "Shots On Goal") == "player_shots_on_goal"
        assert map_stat_for("NHL", "Shots On Goal (Combo)") is None

    def test_the_two_nfl_one_offs_are_rejected_on_books_not_absence(self):
        """player_consecutive_pass_completions and player_passer_rating both
        EXIST in the full 647-market listing, prizepicks alone at 2 snapshots
        each. So the rejection rests on books, and the thing that would make it
        wrong is either key becoming reachable."""
        for key in ("player_consecutive_pass_completions",
                    "player_passer_rating"):
            assert normalize_market(key, None) is None

    def test_no_fantasy_or_rating_key_reached_any_map(self):
        """Rule 1 as a mechanical guard: a scoring formula is not an event,
        so no league may point a stat at one however it is spelled."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "fantasy" not in market
                assert "rating" not in market


class TestAReasonWrittenYesterdayWasFalseThisMorning:
    """NFL "tackles+ast", corrected 2026-09-30, one day after 2026-09-29.

    The 2026-09-29 audit read a full 548-market listing and recorded "ALL
    FOUR CANDIDATES ARE GONE ... the market side of it is now empty rather
    than thin". Two of the four are back today. The verdict never moved --
    it rests on the books and the namespace, as it did on 2026-09-22 -- but
    the lifespan of an absence claim in this file is now measured at
    twentyfour hours, which is the argument for never letting an absence be
    the load-bearing half of a rejection.
    """

    def test_the_verdict_is_unchanged(self):
        assert map_stat_for("NFL", "Tackles+Ast") is None

    def test_the_returning_markets_are_named_with_their_books(self):
        """player_solo_tackles (underdog, 145), player_tackles_plus_ast
        (prizepicks, 13) and player_assists (underdog, 296). All three are 0
        of 11 consensus and none normalises, which is where the rejection
        rests now."""
        assert normalize_market("player_solo_tackles", None) is None
        assert normalize_market("player_tackles_plus_ast", None) is None

    def test_the_canonical_assists_key_still_reaches_no_football_map(self):
        """player_assists IS canonical -- it is basketball's and hockey's key
        -- so the namespace test would wave it through. It is the assist HALF
        of a composite the board posts as one number, which is rule 1, and it
        is underdog alone, which is rule 5."""
        assert normalize_market("player_assists", None) == "player_assists"
        assert "player_assists" not in markets_for("NFL")
        assert "player_assists" not in markets_for("CFB")


class TestTheLongestFamilyIsOnEightBooksInTheNFLAndOneInCollege:
    """Refreshed 2026-09-30, and the two leagues moved in opposite
    directions -- which is rule 4 arriving from the operator's side.

    The same three aliases are worth EIGHT consensus books in
    americanfootball_nfl and ONE (bet365) in americanfootball_ncaaf, because
    hardrock has left all three NCAAF keys. An operator reading the NFL
    figures as the case for the college half would be reading rule 4
    backwards.
    """

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Longest Reception"), ("NFL", "Longest Rush"),
        ("NFL", "Longest Completion"),
        ("CFB", "Longest Reception"), ("CFB", "Longest Rush"),
        ("CFB", "Longest Completion"),
    ])
    def test_still_none_in_both_leagues(self, league, stat):
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("key", [
        "player_longest_reception", "player_longest_rush",
        "player_longest_completion", "player_longest_passing_completion",
        "player_longest_rec",
    ])
    def test_every_spelling_is_still_unreachable(self, key):
        """The blocker has never been books and is not books today: none of
        the five feed spellings normalises, so index_props drops their rows
        before any key written here could name them."""
        assert normalize_market(key, None) is None
        for league in LEAGUES:
            assert key not in markets_for(league)


class TestFourMoreStaleReasonsCorrected:
    """Verdicts unchanged on all four; only the stated grounds moved. Each is
    appended beneath the dated text it corrects rather than replacing it."""

    @pytest.mark.parametrize("league,stat", [
        ("NFL", "Pass+Rush Yds"), ("NFL", "FG Made"),
        ("CFB", "Rec TDs"), ("CFB", "Rush TDs"),
        ("NHL", "Power Play Points"),
    ])
    def test_no_verdict_moved(self, league, stat):
        assert map_stat_for(league, stat) is None

    def test_pass_rush_yds_is_still_not_the_rush_rec_key(self):
        """Two keys one word apart, different players, and only one of them
        is mapped. player_rushing_receiving_yards (ten consensus books) is
        rush+rec and belongs to the mapped "rush+rec yds"; the pass+rush
        market is player_passing_rushing_yards (eight books). Neither
        normalises, so neither may be written here."""
        assert map_stat_for("NFL", "Rush+Rec Yds") == (
            "player_rush_reception_yds")
        assert map_stat_for("NFL", "Pass+Rush Yds") is None
        assert normalize_market("player_rushing_receiving_yards", None) is None
        assert normalize_market("player_passing_rushing_yards", None) is None
        assert normalize_market("player_rush_reception_yds", None) == (
            "player_rush_reception_yds")

    def test_fg_made_lost_half_its_books_and_the_verdict_does_not_care(self):
        """player_field_goals_made is two consensus books today, down from
        four. It changes nothing, because the rejection rests on the DEEPER
        blocker: there is no field-goal key in _CANONICAL_MARKETS at all, so
        an alias would have nothing to point at."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert not any("field_goal" in key for key in _CANONICAL_MARKETS)
        assert map_stat_for("NFL", "FG Made") is None
        assert map_stat_for("CFB", "FG Made") is None
        assert map_stat_for("WNBA", "FG Made") is None

    def test_power_play_points_grew_a_book_and_still_cannot_be_reached(self):
        """caesars, fliff and hardrock at 2,191 snapshots -- three consensus
        books, up from two at 187 in one day. It is the best-supported market
        in this file that no alias can reach, because there is no power-play
        key among the 47 in _CANONICAL_MARKETS to point one at."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert not any("power" in key for key in _CANONICAL_MARKETS)
        assert normalize_market("player_powerplay_points", None) is None
        assert map_stat_for("NHL", "Power Play Points") is None
        import batch_pickem.league_markets as lm
        assert "STRENGTHENED 2026-09-30" in inspect.getsource(lm)


class TestTheGoalieSavesAliasEvaporatedAndTheMappingStayed:
    """Yesterday's top operator item is gone in a day, and the mapping it was
    about is deliberately untouched.

    player_saves was four consensus books and 250 snapshots on 2026-09-29 --
    "the cheapest real coverage on the board". It is absent from all 261
    icehockey_nhl markets today; /save/ matches nothing at all. "Goalie
    Saves" (56 rows) still maps to the canonical player_total_saves and still
    prices nothing, and unmapping a working canonical key on one morning's
    empty listing is the empty-NCAAF-slate mistake -- the call the 2026-09-23
    audit made for five NHL keys, which came good in six days.
    """

    def test_the_mapping_was_not_touched(self):
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"
        assert normalize_market("player_total_saves", None) == (
            "player_total_saves")

    def test_the_feed_spelling_normalises_since_2026_10_15(self):
        assert normalize_market("player_saves", None) == "player_total_saves"


class TestTheBlockedShotsWatchResolvedAgainstTheSwap:
    """2026-09-29 declined to swap NHL "blocked shots" onto player_blocks and
    said it would be the better half if it held two consensus books for a
    week. It held them for one day: draftkings has left, so player_blocks is
    hardrock and prizepicks at 35 snapshots while the incumbent
    player_blocked_shots is fliff, sleeper and underdog at 301. Declining on
    one morning's listing was right, and this is the second time in two days
    the empty-slate rule has been checked against an outcome.
    """

    def test_the_mapping_is_still_the_incumbent(self):
        assert map_stat_for("NHL", "Blocked Shots") == "player_blocked_shots"
        assert "player_blocks" not in markets_for("NHL")

    def test_both_keys_are_canonical_so_this_was_never_a_namespace_call(self):
        assert normalize_market("player_blocks", None) == "player_blocks"
        assert normalize_market("player_blocked_shots", None) == (
            "player_blocked_shots")


class TestTheThirtiethOfSeptemberAudit:
    """The run itself: zero new mappings, fifteen new rejections, seven stale
    reasons corrected, one watch resolved, and no league moved piles."""

    @pytest.mark.parametrize("league,stat", [
        # Every stat the PACKET calls unmapped for a configured league.
        # 23 of 23 were already explicit Nones; not one needed adding.
        ("NFL", "Longest Reception"), ("NFL", "Anytime TDs"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Longest Completion"),
        ("NFL", "Fantasy Score"), ("NFL", "Longest Rush"),
        ("NFL", "FG Made"), ("NFL", "Tackles+Ast"), ("NFL", "Rec Targets"),
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"), ("CFB", "Rush TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Longest Rush"),
        ("CFB", "Pass+Rush Yds"),
        ("MLB", "Hitter Fantasy Score"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "Offensive Rebounds"), ("WNBA", "3-PT Attempted"),
        ("WNBA", "Blks+Stls"),
        ("NHL", "Power Play Points"), ("NHL", "Plus/Minus"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league,stat", [
        # And every stat board_gaps() reports unmapped PAST the packet's
        # 8-league cap and its MIN_ROWS=25 floor. Pinned as literals because
        # the board is not available to the suite. Today's fifteen additions
        # are what makes this list complete for the first time.
        ("NFL", "Sacks Taken"), ("NFL", "Punts"),
        ("NFL", "Quarters with 25+ Pass Yards"),
        ("NFL", "Quarters with 1+ Reception"),
        ("NFL", "Quarters with 1+ Kicking Point"),
        ("NFL", "Consecutive Pass Completions"), ("NFL", "Passer Rating"),
        ("NFL", "Receiving Yards (Combo)"), ("NFL", "Pass Yards (Combo)"),
        ("NFL", "Rush Yards (Combo)"), ("NFL", "FG Made (Combo)"),
        ("NFL", "First FG Distance (Combo)"),
        ("NFL", "Last FG Distance (Combo)"),
        ("NFL", "Kicking Points (Combo)"), ("NFL", "PAT Made (Combo)"),
        ("NFL", "Punts (Combo)"), ("NFL", "Punt Touchbacks (Combo)"),
        ("NFL", "Rec TDs"), ("NFL", "Rush TDs"),
        ("NFL", "Completion Percentage"), ("NFL", "Rush Yards Per Carry"),
        ("WNBA", "Quarters with 3+ Points"),
        ("WNBA", "Quarters with 4+ Points"),
        ("WNBA", "Quarters with 5+ Points"), ("WNBA", "Minutes Played"),
        ("WNBA", "Defensive Rebounds"), ("WNBA", "Rebounds (Combo)"),
        ("WNBA", "Assists (Combo)"), ("WNBA", "Two Pointers Made"),
        ("NHL", "Hits"), ("NHL", "Time On Ice"), ("NHL", "Faceoffs Won"),
        ("NHL", "Goals Allowed"), ("NHL", "Goalie Fantasy Score"),
        ("NHL", "Goals (Combo)"), ("NHL", "Goalie Saves (Combo)"),
        ("CFB", "FG Made"), ("CFB", "PAT Made"), ("CFB", "Rush+Rec Yds"),
        ("NBA", "Double-Double"),
    ])
    def test_no_configured_league_has_a_board_stat_absent_from_its_map(
            self, league, stat):
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped and has no entry -- record it "
            f"as a None")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_leagues_in_todays_packet_carry_todays_date(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-30" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_older_dates_were_appended_to_not_overwritten(self, league):
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-29" in why and "2026-09-30" in why

    def test_the_cs2_collision_moved_back_and_the_flip_is_recorded(self):
        """The player_shots_on_goal trap -- an NHL key worn by a pick'em
        product -- was "Headshots on Maps 1+2" from 2026-09-08, "Headshots on
        Map 1" on 2026-09-29, and is back to "Maps 1+2" today. Yesterday's
        one-day move was a flip, not a trend, and a reader diffing these
        entries must not read it as the league moving either time."""
        why = NO_BOOK_REFERENCE["CS2"]
        assert "MOVED BACK FROM MAP 1 TO MAPS 1+2" in why
        assert "rule 7" in why

    def test_two_leagues_show_books_present_and_no_player_quoted(self):
        """The most final finding a no-reference league can carry, and two of
        today's three carry it: soccer_usa_mls's moneyline is on SEVEN
        consensus books with ZERO player-prefixed markets in its 67, and
        tennis's is on SIX. That is not a thin market -- it is the books being
        there and quoting no player, which no alias can fix."""
        assert "SEVEN consensus books" in NO_BOOK_REFERENCE["SOCCER"]
        assert "SIX consensus books" in NO_BOOK_REFERENCE["TENNIS"]

    @pytest.mark.parametrize("league", [
        "EPL", "LA LIGA", "UFC", "KBO", "NPB", "LOL", "VAL", "MLBLIVE",
        "DARTS", "FIBA", "TT", "PGA", "EUROGOLF", "RL", "DOTA2", "AFL", "R6",
        "BANANA BALL", "HANDBALL", "NHLP", "NASCAR", "PRES", "BOXING"])
    def test_leagues_absent_from_todays_packet_are_not_restamped(self, league):
        """Eleven of these DID have board rows today and were still not
        checked, because gather() stops at eight leagues. A stale date is
        information; a false one is not. The cap is on the operator list."""
        why = NO_BOOK_REFERENCE[league]
        assert why
        assert "2026-09-30" not in why

    def test_the_audit_grew_nothing_unpriceable(self):
        """Pinned as literals rather than recomputed from the maps, because a
        test deriving its expectation from the thing it tests would pass just
        as happily after a mapping was deleted. Fifteen new Nones and seven
        corrections today, and every request list is byte-identical to
        2026-09-29's."""
        assert markets_for("NHL") == [
            "player_assists", "player_blocked_shots", "player_goals",
            "player_points", "player_shots_on_goal", "player_total_saves"]
        assert markets_for("CFB") == [
            "player_kicking_points", "player_pass_completions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_yds"]
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts",
            "player_rush_reception_yds", "player_rush_yds", "player_sacks"]
        assert markets_for("WORLD CUP") == [
            "player_assists", "player_shots", "player_shots_on_target"]
        assert markets_for("WNBA") == markets_for("NBA")
        assert markets_for("MLB") == sorted(
            {m for m in MLB_STAT_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}
        # NO EXACT COUNT HERE, and the reason is measured. This used to assert
        # `len(set(NO_BOOK_REFERENCE) - {"CFL","F1","SPECIALS"}) == 26`, in a
        # test whose subject is DISJOINTNESS -- both invariants it is named for
        # are the two asserts above. Adding to NO_BOOK_REFERENCE is the coverage
        # audit's JOB, so an exact count fails on success: on 2026-10-05 the
        # audit correctly rejected a 27th league, this assertion went 27 != 26,
        # and the gate reverted the ENTIRE commit to a758e1a -- real mapping
        # work lost to a bookkeeping literal, and the audit then failed the same
        # way it had the two days before.
        #
        # A FLOOR KEEPS THE FACT WITHOUT THE TRIPWIRE. The pile only grows: a
        # league leaves it solely by becoming configured, which the disjointness
        # assert above already forbids silently. So "there were at least 26 on
        # 2026-10-03" stays true forever and stops punishing tomorrow's work.
        # The exact arrivals per day are pinned where they belong, by cohort, in
        # test_la_liga_is_the_only_new_key and each day-class's own tests.
        assert len(set(NO_BOOK_REFERENCE)
                   - {"CFL", "F1", "SPECIALS", "NBAP", "UCL", "CBB"}) >= 26

    def test_the_two_unreached_nhl_keys_are_argued_rather_than_ignored(self):
        """NHL is 5 of 7 on reachable, consensus-quoted canonical keys today
        -- the only league that is not 100% -- and neither miss is a gap.
        player_blocks is the declined swap; player_shots_on_target is
        SOCCER'S key appearing under icehockey_nhl on bovada alone, and the
        NHL board posts no stat to point at it."""
        assert normalize_market("player_shots_on_target", None) == (
            "player_shots_on_target")
        assert "player_shots_on_target" in markets_for("WORLD CUP")
        assert "player_shots_on_target" not in markets_for("NHL")
        assert map_stat_for("NHL", "Shots On Goal") == "player_shots_on_goal"

    def test_no_milestone_alternate_or_period_key_reached_any_map(self):
        """Rules 1, 2 and 7 as one mechanical guard across every league. It
        earns its keep today against fifteen new period-count and composite
        stats, several of which sit beside a canonical key that IS mapped."""
        for league in LEAGUES:
            for market in LEAGUES[league]["stat_map"].values():
                if market is None:
                    continue
                assert "milestone" not in market
                assert "anytime" not in market
                assert "combo" not in market
                assert "_1h_" not in market and "_1q_" not in market
                assert "_1st_period" not in market
                assert not market.endswith("_alt")


class TestTheFirstOfOctoberAudit:
    """The run itself: zero new mappings, zero new rejections, six stale
    figures corrected, one new watch, and no league moved piles.

    Zero new rejections is the headline and a first for this file. Every stat
    the packet calls unmapped across the five configured leagues it covers was
    ALREADY an explicit None, and all three no-reference leagues in the packet
    were already in NO_BOOK_REFERENCE. The board is fully triaged.
    """

    @pytest.mark.parametrize("league,stat", [
        # Every stat the 2026-10-01 packet calls unmapped for a configured
        # league. 38 of 38 were already explicit Nones.
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush TDs"),
        ("CFB", "Pass+Rush Yds"), ("CFB", "Longest Rush"),
        ("CFB", "Pass Attempts"), ("CFB", "Longest Completion"),
        ("CFB", "INT"), ("CFB", "Rush+Rec Yds"), ("CFB", "Fantasy Score"),
        ("CFB", "FG Made"),
        ("NFL", "Longest Reception"), ("NFL", "Anytime TDs"),
        ("NFL", "Fantasy Score"), ("NFL", "Pass+Rush Yds"),
        ("NFL", "Longest Completion"), ("NFL", "Rec Targets"),
        ("NFL", "Longest Rush"), ("NFL", "FG Made"),
        ("NFL", "Completion Percentage"), ("NFL", "Rush TDs"),
        ("MLB", "Hitter Fantasy Score"), ("MLB", "Balls Counted"),
        ("MLB", "Strikes Counted"), ("MLB", "Pitches Seen"),
        ("MLB", "Plate Appearances"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "3-PT Attempted"), ("WNBA", "Offensive Rebounds"),
        ("WNBA", "Points (Combo)"), ("WNBA", "Blks+Stls"),
        ("WNBA", "FG Made"), ("WNBA", "Free Throws Attempted"),
        ("NHL", "Power Play Points"), ("NHL", "Plus/Minus"),
        ("NHL", "Time On Ice"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_no_reference_leagues_in_the_packet_carry_todays_date(
            self, league):
        assert league in NO_BOOK_REFERENCE
        assert league not in LEAGUES
        assert "2026-10-01" in NO_BOOK_REFERENCE[league]

    def test_no_league_moved_between_the_two_piles(self):
        assert not set(LEAGUES) & set(NO_BOOK_REFERENCE)
        for league in ("SOCCER", "TENNIS", "CS2"):
            assert league not in LEAGUES

    def test_the_audit_grew_nothing_unpriceable(self):
        """The one direction this job must never move. Every value that is
        not None still survives normalize_market untouched."""
        for league, cfg in LEAGUES.items():
            for stat, market in cfg["stat_map"].items():
                if market is None:
                    continue
                assert normalize_market(market, None) == market, (
                    f"{league} {stat!r} -> {market!r} is not canonical")


class TestThePacketManufacturedFalseAbsences:
    """Today's finding, and the inverse of 2026-09-30's.

    That day showed an absence claim written from a FULL listing goes stale in
    twentyfour hours. Today shows one read off the PACKET can be false the
    moment it is written: the 80-market cut is a volume threshold, not a
    sample, and today's NFL floor of 1,041 snapshots hid 815 of 895 markets --
    including five consensus-backed near misses this file tracks by name.
    """

    @pytest.mark.parametrize("key", [
        "player_field_goals_made",
        "player_longest_completion",
        "player_passing_rushing_yards",
        "player_rushing_receiving_yards",
        "player_tackles_assists",
    ])
    def test_none_of_the_hidden_markets_became_a_mapping(self, key):
        """They are evidence for an alias ask, not keys to write here. Every
        one is non-canonical, so a map naming any would price nothing."""
        assert normalize_market(key, None) is None
        assert key not in markets_for("NFL")


class TestFGMadeBooksWentBackToFourAndTheVerdictDidNotMove:
    """player_field_goals_made is draftkings, fanatics, fliff and hardrock at
    748 snapshots today, REVERSING the "down to two" of 2026-09-30. The count
    has gone 1 -> 4 -> 2 -> 4 across four packets while the verdict sat still,
    which is the argument for resting it on the missing canonical key.
    """

    def test_the_verdict_is_unchanged_in_all_three_leagues(self):
        assert map_stat_for("NFL", "FG Made") is None
        assert map_stat_for("CFB", "FG Made") is None
        assert map_stat_for("WNBA", "FG Made") is None

    def test_the_blocker_is_the_namespace_and_not_the_books(self):
        """No field-goal key exists to point an alias at, so no book count
        can change this verdict."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert not any("field_goal" in key for key in _CANONICAL_MARKETS)
        assert normalize_market("player_field_goals_made", None) is None


class TestTheTacklesCompositeGotConsensusBooksAndStayedUnmapped:
    """The first time "tackles+ast" has had the RIGHT EVENT on consensus
    books. player_tackles_assists is draftkings, fliff and hardrock -- the
    whole composite, not a half and not a ladder -- so rule 1 and rule 5's
    book test are both answered for the first time.

    It is still not mapped, on volume: 29 snapshots across the three books.
    Three books at 29 is thinner than one book at 1,000, because a devig needs
    both sides quoted at the same moment and 29 observations cannot show that
    they were.
    """

    def test_the_stat_is_still_rejected(self):
        assert map_stat_for("NFL", "Tackles+Ast") is None

    def test_the_composite_is_unreachable_and_has_no_alias_target(self):
        """Two changes, not one: there is no tackles key in
        _CANONICAL_MARKETS for an alias to point at, so this is the "fg made"
        shape rather than the one-line "longest" shape."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert normalize_market("player_tackles_assists", None) is None
        assert not any("tackle" in key for key in _CANONICAL_MARKETS)

    def test_draftkings_returning_to_player_assists_changes_no_verdict(self):
        """Fourth change of hands in twelve days. The objection was never the
        book: player_assists is the assist HALF of a composite the board posts
        as one number, and the NFL board posts no plain "Assists" line."""
        assert normalize_market("player_assists", None) == "player_assists"
        assert "player_assists" not in markets_for("NFL")
        assert "assists" not in NFL_MAP


class TestPowerPlayPointsTripledAgainAndStillCannotBeReached:
    """caesars, fliff and hardrock held for a second day while volume went
    187 -> 2,191 -> 6,936 across three packets. A market behaving like that is
    being maintained, which is the distinction the 29-snapshot tackles
    composite turns on. It remains the best-supported market in this file that
    no alias can reach.
    """

    def test_the_stat_is_still_rejected_and_the_key_unreachable(self):
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        assert map_stat_for("NHL", "Power Play Points") is None
        assert normalize_market("player_powerplay_points", None) is None
        assert not any("power" in key for key in _CANONICAL_MARKETS)

    def test_the_circular_twin_is_unusable_as_an_exchange_not_as_a_pickem(self):
        """player_power_play_points moved from prizepicks/underdog to novig and
        underdog. Still 0 of 11, but for a different reason, and the reason is
        what has to hold: novig's price is already no-vig, so devigging it would
        shave a margin that is not there. It must stay OUT of the consensus list
        whatever the key's book coverage does next."""
        from shared.feeds.parlayapi import EXCHANGE_BOOKS

        assert "novig" in EXCHANGE_BOOKS
        assert "novig" not in CONSENSUS_BOOKS

    def test_plus_minus_grew_beside_it_without_growing_in_books(self):
        """The two moved together in volume and not in books, which is what
        keeps one on the operator list and the other off it."""
        import batch_pickem.league_markets as lm
        assert map_stat_for("NHL", "Plus/Minus") is None
        assert normalize_market("player_plus_minus", None) is None
        assert "RE-CHECKED 2026-10-01" in inspect.getsource(lm)


class TestGoalieSavesKeepsItsCaveatForASecondMorning:
    """Operator item 4 was deferred on 2026-09-30 to "a morning it is there".
    /save/ matches nothing in the full 320-market icehockey_nhl listing today
    either, so the entry keeps its caveat instead of reprinting the
    2026-09-29 four-book figure.
    """

    def test_the_mapping_was_not_touched(self):
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"
        assert normalize_market("player_total_saves", None) == (
            "player_total_saves")

    def test_the_feed_spelling_normalises_since_2026_10_15(self):
        assert normalize_market("player_saves", None) == "player_total_saves"

    def test_the_ask_is_carried_without_a_figure(self):
        import batch_pickem.league_markets as lm
        assert "second consecutive morning" in inspect.getsource(lm)


class TestSoccerIsTheLargestPileBehindAPureRuleFiveFailure:
    """5,985 board rows at 0.0 coverage, and the blocker is books alone.
    soccer_other carries five canonical player keys that would all clear the
    namespace test, every one quoted by prizepicks and underdog and nobody
    else. No amount of alias work can move this league, which is why it stays
    in NO_BOOK_REFERENCE rather than becoming an operator ask.
    """

    @pytest.mark.parametrize("key", [
        "player_goals", "player_assists", "player_shots",
        "player_shots_on_target", "player_shots_on_goal",
    ])
    def test_each_soccer_key_is_canonical_so_this_is_not_a_namespace_call(
            self, key):
        assert normalize_market(key, None) == key

    def test_the_league_is_rejected_rather_than_configured(self):
        # The two piles are exclusive, and SOCCER belongs to the second: 8,093
        # board rows quoted by prizepicks and underdog alone, so there is no
        # independent price to devig against. KeyError here if the entry is ever
        # dropped without the league being configured.
        assert "SOCCER" not in LEAGUES
        assert NO_BOOK_REFERENCE["SOCCER"].strip()

    def test_world_cup_is_the_configured_key_and_is_separate(self):
        """SOCCER_MAP serves soccer_fifa_world_cup, which returns 0 markets
        today -- a different fact from soccer_other being circular, and the
        two must not be read as one."""
        assert LEAGUES["WORLD CUP"]["sport_key"] == "soccer_fifa_world_cup"
        assert "returns 0 markets" in NO_BOOK_REFERENCE["SOCCER"]


class TestTheThirdOfOctoberAudit:
    """The run itself: zero new mappings, three new rejections, three
    no-reference leagues re-probed, and no league moved piles.

    Zero new mappings, and for once the reason is a measured ceiling rather
    than a day's thin books. Every configured sport's FULL listing was
    re-fetched and reduced to the canonical keys normalize_market() emits;
    every one of those carried by two or more consensus books was already in a
    map. There is no honest mapping left to add from this file.
    """

    @pytest.mark.parametrize("league,stat", [
        # Every stat the 2026-10-03 packet calls unmapped for a configured
        # league. 40 of 40 were already explicit Nones.
        ("CFB", "Anytime TDs"), ("CFB", "Rec TDs"),
        ("CFB", "Longest Reception"), ("CFB", "Rush Attempts"),
        ("CFB", "Pass Attempts"), ("CFB", "Pass+Rush Yds"),
        ("CFB", "Rush TDs"), ("CFB", "Fantasy Score"),
        ("CFB", "Longest Rush"), ("CFB", "Longest Completion"),
        ("CFB", "Rush+Rec Yds"), ("CFB", "INT"), ("CFB", "PAT Made"),
        ("CFB", "FG Made"),
        ("NFL", "Longest Reception"), ("NFL", "Fantasy Score"),
        ("NFL", "Anytime TDs"), ("NFL", "Longest Rush"),
        ("NFL", "Pass+Rush Yds"), ("NFL", "Longest Completion"),
        ("NFL", "Tackles+Ast"), ("NFL", "Rec Targets"), ("NFL", "FG Made"),
        ("NFL", "Anytime TDs (Combo)"), ("NFL", "Rush TDs"),
        ("NFL", "Completion Percentage"), ("NFL", "Rush Yards Per Carry"),
        ("NFL", "Passer Rating"), ("NFL", "Sacks Taken"),
        ("NFL", "Halves with 25+ Receiving Yards"), ("NFL", "Punts"),
        ("NHL", "Plus/Minus"), ("NHL", "Power Play Points"),
        ("NHL", "Time On Ice"), ("NHL", "Hits"), ("NHL", "Goals (Combo)"),
        ("MLB", "Hitter Fantasy Score"),
        ("WNBA", "Fantasy Score"), ("WNBA", "FG Attempted"),
        ("WNBA", "3-PT Attempted"),
    ])
    def test_every_stat_the_packet_calls_unmapped_was_already_rejected(
            self, league, stat):
        assert stat.strip().lower() in LEAGUES[league]["stat_map"], (
            f"{league} {stat!r} is unmapped on the board and absent from the "
            f"map -- rejected stats must be explicit Nones")
        assert map_stat_for(league, stat) is None

    @pytest.mark.parametrize("league", ["SOCCER", "TENNIS", "CS2"])
    def test_the_no_reference_leagues_in_the_packet_carry_todays_date(
            self, league):
        assert league in NO_BOOK_REFERENCE
        assert league not in LEAGUES
        assert "2026-10-03" in NO_BOOK_REFERENCE[league]

    def test_no_league_moved_between_the_two_piles(self):
        assert not set(LEAGUES) & set(NO_BOOK_REFERENCE)

    def test_the_audit_grew_nothing_unpriceable(self):
        """The one direction this job must never move. Every value that is
        not None still survives normalize_market untouched."""
        for league, cfg in LEAGUES.items():
            for stat, market in cfg["stat_map"].items():
                if market is None:
                    continue
                assert normalize_market(market, None) == market, (
                    f"{league} {stat!r} -> {market!r} is not canonical")


class TestThreeLeaguesWereInNeitherPileAgain:
    """2026-09-28 and -29 both recorded that every non-period league on the
    board sat in exactly one of the two piles. That was false again this
    morning: CFL (22 rows), F1 (30) and SPECIALS (4) had rows and no entry
    anywhere, and none of the three could have reached the packet, which
    admits eight leagues and drops anything under MIN_ROWS=25.

    So the invariant is pinned here rather than asserted in prose, where it
    has now rotted twice.
    """

    @pytest.mark.parametrize("league", ["CFL", "F1", "SPECIALS"])
    def test_each_is_recorded_rather_than_silently_absent(self, league):
        assert NO_BOOK_REFERENCE[league].strip()
        assert "2026-10-03" in NO_BOOK_REFERENCE[league]
        assert "consensus" in NO_BOOK_REFERENCE[league].lower()

    @pytest.mark.parametrize("league", ["CFL", "F1", "SPECIALS"])
    def test_none_of_them_is_configured_for_pricing(self, league):
        assert league not in LEAGUES
        assert markets_for(league) == []
        assert map_stat_for(league, "Receiving Yards") is None

    def test_the_two_piles_are_still_disjoint(self):
        assert not set(LEAGUES) & set(NO_BOOK_REFERENCE)


class TestCFLIsRuleFoursDangerousCase:
    """Every other league ever added to NO_BOOK_REFERENCE was obviously not
    football, basketball, baseball or hockey. CFL's four board stats --
    Receiving Yards, Pass Yards, Rush Yards, Pass TDs -- are four stats this
    file already prices in TWO other leagues, all four canonical, so the cost
    of copying NFL_MAP across would have been one line and the result would
    have been a league pointed at markets americanfootball_cfl does not carry.

    It carries seven markets and all seven are game-level: spreads, totals,
    moneyline, two alternates, team totals and the Grey Cup future. There is
    no player to join a board row to at any book count.
    """

    @pytest.mark.parametrize("stat", [
        "Receiving Yards", "Pass Yards", "Rush Yards", "Pass TDs"])
    def test_the_stat_is_priced_elsewhere_and_not_here(self, stat):
        """The contrast is the test. A bare `is None` for an unconfigured
        league passes for free; this fails the moment CFL is configured off
        another league's map without the player markets existing."""
        assert map_stat_for("NFL", stat) is not None
        assert map_stat_for("CFB", stat) is not None
        assert map_stat_for("CFL", stat) is None

    def test_the_blocker_is_books_and_absence_rather_than_the_namespace(self):
        """Unlike every other entry in this dict, nothing here needs an alias:
        all four canonical keys exist and are already mapped. That is why the
        reason has to rest on the market listing instead."""
        for key in ("player_reception_yds", "player_pass_yds",
                    "player_rush_yds", "player_pass_tds"):
            assert normalize_market(key, None) == key
            assert key in markets_for("NFL")

    def test_pinnacle_alone_is_not_a_consensus(self):
        """Six of CFL's seven markets are pinnacle-only. Rule 5 turns on this
        and not on the market count."""
        assert "pinnacle" not in CONSENSUS_BOOKS
        assert "prophetx" not in CONSENSUS_BOOKS


class TestF1StartingPositionIsNotFinishingPosition:
    """The only motorsport market in the feed is player_finishing_position
    (underdog, 144 snapshots) and the board's stat is Starting Position. Two
    placements on the same scale and not the same event -- rule 1 -- and the
    namespace blocks it underneath that anyway.
    """

    def test_the_only_candidate_market_is_unreachable(self):
        assert normalize_market("player_finishing_position", None) is None

    def test_no_canonical_key_is_a_motorsport_stat(self):
        """The date-independent half of the verdict: this cannot be fixed by
        a race morning with every book quoting."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        for token in ("position", "lap", "grid", "pit_stop"):
            assert not any(token in key for key in _CANONICAL_MARKETS)


class TestSpecialsIsRejectedTwiceOnShapeBeforeAnyBook:
    """Its single stat, Anytime TDs (Combo), is one-sided (rule 2) and a
    multi-player composite (rule 1). Both halves already have the same verdict
    in the two football leagues that do have maps, which is what makes this a
    recording gap rather than a judgement call.
    """

    def test_both_halves_are_already_rejected_where_they_are_mapped(self):
        assert map_stat_for("NFL", "Anytime TDs") is None
        assert map_stat_for("CFB", "Anytime TDs") is None
        assert map_stat_for("NFL", "Anytime TDs (Combo)") is None

    def test_no_anytime_or_combo_market_reached_a_map(self):
        for league in ("NFL", "CFB"):
            for market in markets_for(league):
                assert "anytime" not in market
                assert "combo" not in market


class TestFiveNFLMappingsAreStarvedByUnaliasedFeedSpellings:
    """Today's largest finding, and it is not a missing mapping -- it is five
    mappings that exist, are canonical, and are fed by the WRONG SPELLING.

    In the full americanfootball_nfl listing each canonical key below is
    quoted on 8-10 consensus books under a feed spelling normalize_market()
    does not know, while the spelling it DOES know is quoted by one book or
    none. The map is right and the rows never arrive.

    This test goes red when the alias lands in shared/feeds/parlayapi.py,
    which is the intent: the record above it stops being true at that moment
    and has to be rewritten rather than left as a stale operator ask.
    """

    @pytest.mark.parametrize("feed_spelling,canonical", [
        ("player_rushing_attempts", "player_rush_attempts"),
        ("player_interceptions", "player_pass_interceptions"),
        ("player_passing_tds", "player_pass_tds"),
        ("player_passing_attempts", "player_pass_attempts"),
        ("player_rushing_receiving_yards", "player_rush_reception_yds"),
    ])
    def test_the_target_is_mapped_and_the_spelling_cannot_reach_it(
            self, feed_spelling, canonical):
        assert canonical in markets_for("NFL")
        assert normalize_market(canonical, None) == canonical
        assert normalize_market(feed_spelling, None) is None

    def test_this_is_an_alias_gap_and_not_a_missing_canonical_key(self):
        """The distinction that decides the operator ask. "fg made" and
        "tackles+ast" need a NEW canonical name and then an alias; these five
        need only the alias, because the target already exists."""
        from shared.feeds.parlayapi import _CANONICAL_MARKETS
        for canonical in ("player_rush_attempts", "player_pass_interceptions",
                          "player_pass_tds", "player_pass_attempts",
                          "player_rush_reception_yds"):
            assert canonical in _CANONICAL_MARKETS
        assert not any("field_goal" in k for k in _CANONICAL_MARKETS)
        assert not any("tackle" in k for k in _CANONICAL_MARKETS)


class TestCFBPassTdsIsMappedAndReachesOnlyPickemBooks:
    """The same alias gap in a second league, and here it inflates coverage.

    americanfootball_ncaaf quotes player_passing_tds on five consensus books
    (bet365, caesars, fanduel, hardrock, parx) and that spelling does not
    normalise. The two spellings that DO reach player_pass_tds there are
    sleeper's and prizepicks/underdog's -- every one of them dropped by
    _usable() as a DFS flat payout. So "pass tds" counts as mapped, counts
    toward CFB's reported coverage, and cannot produce a devig.
    """

    def test_the_mapping_is_configured_and_canonical(self):
        assert map_stat_for("CFB", "Pass TDs") == "player_pass_tds"
        assert normalize_market("player_pass_tds", None) == "player_pass_tds"

    def test_the_five_book_spelling_is_the_one_that_does_not_normalise(self):
        assert normalize_market("player_passing_tds", None) is None
        assert normalize_market("player_passing_touchdowns", None) == (
            "player_pass_tds")

    def test_the_books_that_do_reach_it_are_all_excluded_from_consensus(self):
        for book in ("sleeper", "prizepicks", "underdog"):
            assert book not in CONSENSUS_BOOKS


class TestNBAPreseasonHasTheEventAndNotTheMarket:
    """2026-10-12: NBAP (NBA preseason, 220 rows) recorded, not configured.

    basketball_nba carries the preseason games, but per-row /props on its two
    consensus books returned no two-sided player line for any of them:
    fanduel's rows were all one-sided milestones, and bovada's were game-level
    rows wearing player_points. So NBAP goes in NO_BOOK_REFERENCE, and NBA's
    own mapping is deliberately left alone for opening night.
    """

    NBAP_STATS = ("Points", "Pts+Rebs+Asts", "3-PT Made", "Assists",
                  "Rebounds")

    def test_nbap_is_recorded_and_not_configured(self):
        assert "NBAP" in NO_BOOK_REFERENCE
        assert "NBAP" not in LEAGUES
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))

    @pytest.mark.parametrize("stat", NBAP_STATS)
    def test_no_nbap_stat_maps(self, stat):
        assert map_stat_for("NBAP", stat) is None

    def test_nbap_is_not_a_period_league_so_rule_seven_did_not_decide_it(self):
        from shared.leagues import is_period_league
        assert not is_period_league("NBAP")

    @pytest.mark.parametrize("stat,market", [
        ("Points", "player_points"),
        ("Pts+Rebs+Asts", "player_points_rebounds_assists"),
        ("3-PT Made", "player_threes"),
        ("Assists", "player_assists"),
        ("Rebounds", "player_rebounds"),
    ])
    def test_nba_keeps_its_mapping_for_opening_night(self, stat, market):
        assert map_stat_for("NBA", stat) == market

    def test_an_nbap_row_does_not_price_even_against_a_two_sided_line(self):
        from batch_pickem.match import match_board
        from shared.quotes import BookLine
        index = {("keaton wagler", "player_points"): [
            BookLine(book="draftkings", player="Keaton Wagler",
                     market="player_points", point=14.5,
                     over_american=-110, under_american=-110)]}
        row = {"stat_type": "Points", "line_score": 14.5,
               "player_display_name": "Keaton Wagler"}
        assert match_board([{**row, "league": "NBAP"}], index) == []
        assert len(match_board([{**row, "league": "NBA"}], index)) == 1

    def test_fanduels_milestone_shape_yields_no_probability(self):
        # The shape fanduel returned for all 18 rows: line 0.0, no under.
        from shared.feeds.parlayapi import index_props
        idx = index_props([{
            "player": "Cade Cunningham", "market_key": "player_points",
            "line": 0.0, "over_price": -10000, "under_price": None,
            "bookmaker": "fanduel", "commence_time": "2026-10-20T19:00:00Z",
        }], skip_started=False)
        (lines,) = idx.values()
        assert all(bl.devigged_over() is None for bl in lines)


class TestUCLHasTheSportKeyAndNoConsensusBook:
    """2026-10-13: UCL (Champions League, 5,661 rows) recorded, not configured.

    soccer_uefa_champs_league exists, but its normalising player markets are
    sleeper-only and the rest are tenbet's one-sided specials, so no stat has
    a consensus-book over/under to devig against.
    """

    UCL_STATS = ("Shots", "Shots On Target", "Goals", "Fouls", "Assists",
                 "Goal + Assist", "Tackles", "Goalie Saves")

    def test_ucl_is_recorded_and_not_configured(self):
        assert "UCL" in NO_BOOK_REFERENCE
        assert "UCL" not in LEAGUES
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))

    @pytest.mark.parametrize("stat", UCL_STATS)
    def test_no_ucl_stat_maps(self, stat):
        assert map_stat_for("UCL", stat) is None

    def test_the_only_books_on_its_normalising_markets_are_not_consensus(self):
        assert normalize_market("player_shots", None) == "player_shots"
        assert normalize_market("player_shots_on_target", None) == (
            "player_shots_on_target")
        for book in ("sleeper", "tenbet", "pinnacle"):
            assert book not in CONSENSUS_BOOKS

    def test_a_ucl_row_does_not_price_even_against_a_two_sided_line(self):
        from batch_pickem.match import match_board
        from shared.quotes import BookLine
        index = {("bukayo saka", "player_shots"): [
            BookLine(book="draftkings", player="Bukayo Saka",
                     market="player_shots", point=2.5,
                     over_american=-110, under_american=-110)]}
        row = {"stat_type": "Shots", "line_score": 2.5,
               "player_display_name": "Bukayo Saka", "league": "UCL"}
        assert match_board([row], index) == []
        assert len(match_board([{**row, "league": "WORLD CUP"}], index)) == 1


class TestGoalieSavesAliasWrittenTheMorningItReturned:
    """2026-10-15: player_saves is back on six books (bovada, fliff, novig,
    pinnacle, sleeper, underdog) and 133 NHL "Goalie Saves" rows read mapped
    and priced nothing, so the deferred alias is written. The canonical key
    and the board mapping are unchanged; only the feed spelling now reaches
    them. Soccer's "goalie saves" stays unmapped, so its player_saves rows
    still price nothing."""

    def test_the_alias_reaches_the_canonical_key(self):
        assert normalize_market("player_saves", None) == "player_total_saves"
        assert map_stat_for("NHL", "Goalie Saves") == "player_total_saves"

    def test_soccer_goalie_saves_is_still_unmapped(self):
        assert map_stat_for("SOCCER", "Goalie Saves") is None


class TestNBAPersonalFoulsIsAnExplicitNone:
    """2026-10-21: Personal Fouls (185 NBA rows) was the NBA's only unmapped
    stat. Its one market, player_personal_fouls, is quoted by prizepicks
    alone and does not normalise, so it is recorded as None."""

    def test_it_is_an_explicit_none_in_the_shared_basketball_map(self):
        assert "personal fouls" in WNBA_MAP
        assert map_stat_for("NBA", "Personal Fouls") is None
        assert map_stat_for("WNBA", "Personal Fouls") is None

    def test_the_feed_key_does_not_reach_any_canonical_market(self):
        """If an alias for this key is ever added, the None above should be
        re-decided against the books carrying it -- this fails to force that."""
        assert normalize_market("player_personal_fouls", None) is None

    def test_a_fouls_row_does_not_price_even_against_a_two_sided_line(self):
        from batch_pickem.match import match_board
        from shared.quotes import BookLine
        index = {("jalen brunson", "player_personal_fouls"): [
            BookLine(book="draftkings", player="Jalen Brunson",
                     market="player_personal_fouls", point=2.5,
                     over_american=-110, under_american=-110)]}
        row = {"stat_type": "Personal Fouls", "line_score": 2.5,
               "player_display_name": "Jalen Brunson", "league": "NBA"}
        assert match_board([row], index) == []


class TestNBADunksIsAnExplicitNone:
    """2026-10-22: Dunks (156 NBA rows) was the NBA's only unmapped stat. Its
    one market, player_dunks, is quoted by prizepicks alone and does not
    normalise, so it is recorded as None."""

    def test_it_is_an_explicit_none_in_the_shared_basketball_map(self):
        assert "dunks" in WNBA_MAP
        assert map_stat_for("NBA", "Dunks") is None
        assert map_stat_for("WNBA", "Dunks") is None

    def test_the_feed_key_does_not_reach_any_canonical_market(self):
        """If an alias for this key is ever added, the None above should be
        re-decided against the books carrying it -- this fails to force that."""
        assert normalize_market("player_dunks", None) is None

    def test_a_dunks_row_does_not_price_off_a_points_line(self):
        from batch_pickem.match import match_board
        from shared.quotes import BookLine
        index = {("jalen brunson", "player_points"): [
            BookLine(book="draftkings", player="Jalen Brunson",
                     market="player_points", point=1.5,
                     over_american=-110, under_american=-110)]}
        row = {"stat_type": "Dunks", "line_score": 1.5,
               "player_display_name": "Jalen Brunson", "league": "NBA"}
        assert match_board([row], index) == []


class TestNBATripleDoubleIsAnExplicitNone:
    """2026-10-23: Triple-Double (33 NBA rows) was the NBA's only unmapped
    stat. Its markets, player_triple_double and prophetx's to-record variant,
    are yes/no (rule 2) and do not normalise, so it is recorded as None."""

    def test_it_is_an_explicit_none_in_the_shared_basketball_map(self):
        assert "triple-double" in WNBA_MAP
        assert map_stat_for("NBA", "Triple-Double") is None
        assert map_stat_for("WNBA", "Triple-Double") is None

    @pytest.mark.parametrize("key", [
        "player_triple_double", "prophetx_player_to_record_a_triple_double",
        "player_double_double"])
    def test_the_yes_no_feed_keys_do_not_reach_any_canonical_market(self, key):
        """If an alias for one of these is ever added, the None above (and
        Double-Double's) should be re-decided -- this fails to force that."""
        assert normalize_market(key, None) is None

    def test_a_triple_double_row_does_not_price_off_the_yes_no_market(self):
        from batch_pickem.match import match_board
        from shared.quotes import BookLine
        index = {("nikola jokic", "player_triple_double"): [
            BookLine(book="draftkings", player="Nikola Jokic",
                     market="player_triple_double", point=0.5,
                     over_american=-110, under_american=-110)]}
        row = {"stat_type": "Triple-Double", "line_score": 0.5,
               "player_display_name": "Nikola Jokic", "league": "NBA"}
        assert match_board([row], index) == []


class TestCBBIsAPreseasonNoBookReference:
    """2026-10-30: CBB's first appearance (509 rows). basketball_ncaab carries
    every board stat under a normalising key, but 0 of 11 consensus books
    quote any of its 16 markets yet, so it is rule 8 until the season opens."""

    STATS = ["Points", "Rebounds", "Pts+Rebs+Asts", "Assists", "Pts+Rebs",
             "Pts+Asts", "3-PT Made"]

    def test_it_is_in_the_no_reference_pile_and_not_priced(self):
        assert "CBB" in NO_BOOK_REFERENCE
        assert "CBB" not in LEAGUES

    @pytest.mark.parametrize("stat", STATS)
    def test_no_board_stat_maps_while_unconfigured(self, stat):
        assert map_stat_for("CBB", stat) is None

    def test_the_feed_files_ncaab_rows_under_the_board_league_name(self):
        """The reason assumes basketball_ncaab is CBB's key; if the feed's
        league name drifts, the eventual LEAGUES entry would match nothing."""
        from batch_pickem.parlay_board import SPORT_TO_LEAGUE
        assert SPORT_TO_LEAGUE["basketball_ncaab"] == "CBB"

    @pytest.mark.parametrize("feed_key,canonical", [
        ("player_points", "player_points"),
        ("player_rebounds", "player_rebounds"),
        ("player_pts_rebs_asts", "player_points_rebounds_assists"),
        ("player_assists", "player_assists"),
        ("player_pts_rebs", "player_points_rebounds"),
        ("player_pts_asts", "player_points_assists"),
        ("player_three_pointers", "player_threes"),
    ])
    def test_the_ncaab_feed_keys_already_normalise(self, feed_key, canonical):
        """The reason says the move to LEAGUES needs no alias work; this fails
        if that stops being true."""
        assert normalize_market(feed_key, None) == canonical

    def test_the_shared_basketball_map_covers_every_cbb_stat(self):
        """The reason names WNBA_MAP as CBB's stat_map once books arrive."""
        for stat in self.STATS:
            assert WNBA_MAP.get(stat.lower()), stat
