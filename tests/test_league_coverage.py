"""Which leagues can be priced, and why the rest cannot.

The scrape already fetches every active league -- 24 of 24 on 2026-09-01, all
45,858 rows. Leagues are lost at the MAPPING stage, so that is what these pin.
"""

import pytest

from batch_pickem.league_markets import (CFB_MAP, LEAGUES, NO_BOOK_REFERENCE,
                                         map_stat_for, markets_for)


class TestCFB:
    """Added after measuring: bet365 carries 503 two-sided NCAAF rows."""

    def test_cfb_is_configured(self):
        assert "CFB" in LEAGUES
        assert LEAGUES["CFB"]["sport_key"] == "americanfootball_ncaaf"

    @pytest.mark.parametrize("stat,market", [
        ("Receiving Yards", "player_receiving_yards"),
        ("Rush Yards", "player_rushing_yards"),
        ("Pass Yards", "player_passing_yards"),
        ("Receptions", "player_receptions"),
        ("Longest Reception", "player_longest_reception"),
        ("Kicking Points", "player_kicking_points"),
    ])
    def test_the_big_cfb_stats_map(self, stat, market):
        assert map_stat_for("CFB", stat) == market

    def test_cfb_market_keys_are_NOT_the_nfl_ones(self):
        """The trap this map exists to avoid. The feed names the same stat
        differently per sport -- player_receiving_yards for NCAAF against
        player_reception_yds for the NFL -- so reusing NFL_MAP would have
        mapped every CFB stat to a market that does not exist and silently
        priced nothing while appearing configured."""
        assert map_stat_for("CFB", "Receiving Yards") != \
               map_stat_for("NFL", "Receiving Yards")
        assert map_stat_for("NFL", "Receiving Yards") == "player_reception_yds"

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
        assert "player_receiving_yards" in got
        assert None not in got
        assert all(m.startswith("player_") for m in got)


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
               "player_receiving_yards"

    def test_a_missing_stat_is_none_not_an_error(self):
        assert map_stat_for("CFB", "Quidditch Points") is None
        assert map_stat_for("CFB", None) is None
