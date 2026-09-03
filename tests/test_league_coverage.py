"""Which leagues can be priced, and why the rest cannot.

The scrape already fetches every active league -- 24 of 24 on 2026-09-01, all
45,858 rows. Leagues are lost at the MAPPING stage, so that is what these pin.
"""

import pytest

from batch_pickem.league_markets import (CFB_MAP, CHEAP_MARKETS, LEAGUES,
                                         NFL_MAP, NO_BOOK_REFERENCE,
                                         map_stat_for, markets_for)
from shared.feeds.parlayapi import normalize_market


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


class TestUnpriceableLeaguesAreRecorded:
    """Each was probed across all three books and returned nothing two-sided.
    Recorded so the same 3-credit probe is not repeated."""

    @pytest.mark.parametrize("league", ["TENNIS", "EPL", "KBO", "NPB", "CS2"])
    def test_they_are_documented_rather_than_silently_absent(self, league):
        assert league in NO_BOOK_REFERENCE
        assert NO_BOOK_REFERENCE[league]

    @pytest.mark.parametrize("league", ["TENNIS", "EPL", "KBO", "NPB"])
    def test_they_are_not_configured_for_pricing(self, league):
        assert league not in LEAGUES

    def test_a_league_cannot_be_both_priceable_and_unpriceable(self):
        assert not (set(LEAGUES) & set(NO_BOOK_REFERENCE))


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
