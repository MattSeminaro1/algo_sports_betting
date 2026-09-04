"""Which leagues can be priced, and why the rest cannot.

The scrape already fetches every active league -- 24 of 24 on 2026-09-01, all
45,858 rows. Leagues are lost at the MAPPING stage, so that is what these pin.
"""

import pytest

from batch_pickem.league_markets import (CFB_MAP, CHEAP_MARKETS, LEAGUES,
                                         MLB_STAT_MAP, MLB_UNPRICEABLE,
                                         NFL_MAP, NO_BOOK_REFERENCE,
                                         map_stat_for, markets_for)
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
        ("Rush+Rec Yds", "player_rushing_receiving_yards"),
    ])
    def test_real_two_sided_markets_the_feed_does_not_translate(
            self, stat, feed_key):
        """These three are the best of the rejected pile -- genuine over/under
        markets on 2-7 consensus books. They are still None because
        normalize_market drops the row, so no key written here can reach them.
        Unblocking them is a one-line alias in shared/feeds/parlayapi.py."""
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
        "TENNIS", "EPL", "KBO", "SOCCER", "CS2"])
    def test_every_league_re_probed_on_2026_09_04_carries_its_date(self, league):
        """Each reason was re-derived from that day's packet rather than
        carried forward, and each cites the consensus-book count that decided
        it. A reason with no date is a reason nobody has checked."""
        why = NO_BOOK_REFERENCE[league]
        assert "2026-09-04" in why, f"{league} reason was not re-probed"
        assert "consensus" in why.lower()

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
        assert markets_for("NFL") == [
            "player_kicking_points", "player_pass_attempts",
            "player_pass_completions", "player_pass_interceptions",
            "player_pass_tds", "player_pass_yds", "player_reception_yds",
            "player_receptions", "player_rush_attempts", "player_rush_yds",
            "player_sacks"]

    def test_the_new_mlb_rejections_added_no_market(self):
        """Four new Nones must not widen the MLB request list by one key."""
        assert markets_for("MLB") == sorted({m for m in MLB_MAP.values() if m})

    def test_no_league_moved_between_the_two_piles(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))
        assert set(LEAGUES) == {"MLB", "WNBA", "WORLD CUP", "NFL", "NBA",
                                "NHL", "CFB"}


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
