"""The mapping audit's judgement: what it proposes, and what it must not.

This feeds an agent that edits and pushes code, so a false finding does not
just waste a morning -- it produces a committed mapping nobody asked for.
"""

import pytest

from run.map_audit import _instruction, _score, is_period_league


class TestPeriodLeaguesAreNeverProposed:
    """The guard that matters most.

    Books quote the FULL GAME. A 17.0 first-half line against a full-game
    market is a different event worth roughly double the production, so
    mapping it manufactures an edge that does not exist. The audit runs
    unattended against an agent that commits, so proposing one would ship it.
    """

    @pytest.mark.parametrize("league", [
        "NFL1H", "NFL1Q", "NFLSZN", "CFB1H", "CFBSZN", "NBASZN", "NHLSZN",
        "WNBA1H", "MLBLIVE"])
    def test_period_and_season_leagues_are_recognised(self, league):
        assert is_period_league(league)

    @pytest.mark.parametrize("league", ["NFL", "MLB", "CFB", "NBA", "WNBA",
                                        "TENNIS", "EPL"])
    def test_full_game_leagues_are_not(self, league):
        assert not is_period_league(league)

    def test_it_is_case_insensitive(self):
        assert is_period_league("nfl1h")
        assert is_period_league("mlblive")


class TestNameMatching:
    def test_an_exact_stat_matches_its_market(self):
        assert _score("Longest Rush", "player_longest_rush") == 1.0
        assert _score("Receptions", "player_receptions") == 1.0

    def test_a_different_stat_does_not_match(self):
        """The pairing the threshold exists to reject: both mention passing,
        but attempts and yards are different props."""
        assert _score("Pass Yards", "player_pass_attempts") < 1.0

    def test_unrelated_names_score_zero(self):
        assert _score("Goalie Saves", "player_receiving_yards") == 0.0

    def test_noise_words_do_not_create_matches(self):
        """"player" and "total" appear in nearly every market key, so counting
        them would make everything look like a partial match."""
        assert _score("Total Bases", "player_total_touchdowns") < 1.0

    def test_empty_input_is_not_a_match(self):
        assert _score("", "player_points") == 0.0
        assert _score("Points", "") == 0.0


class TestInstruction:
    def test_nothing_mappable_produces_no_instruction(self):
        """A quiet morning must enqueue nothing. An instruction with no
        findings would still wake the agent and spend a Claude run."""
        assert _instruction({"findings": []}) is None
        assert _instruction({"findings": [
            {"kind": "unconfigured", "league": "BAD", "rows": 82,
             "stats": ["Total Points"]}]}) is None

    def test_a_mappable_finding_carries_its_evidence(self):
        text = _instruction({"findings": [
            {"kind": "mappable", "league": "NFL", "stat": "Longest Rush",
             "rows": 37, "market": "player_longest_rush", "market_rows": 77,
             "score": 1.0}]})
        assert "NFL / Longest Rush" in text
        assert "player_longest_rush" in text
        assert "37 board rows" in text
        assert "77 two-sided" in text

    def test_it_warns_that_market_keys_differ_between_sports(self):
        """The trap that cost a whole league: NCAAF uses
        player_receiving_yards where the NFL uses player_reception_yds."""
        text = _instruction({"findings": [
            {"kind": "mappable", "league": "NFL", "stat": "X", "rows": 30,
             "market": "player_x", "market_rows": 10, "score": 1.0}]})
        assert "EXACTLY" in text
        assert "player_receiving_yards" in text and "player_reception_yds" in text

    def test_it_tells_the_agent_a_name_match_is_not_proof(self):
        text = _instruction({"findings": [
            {"kind": "mappable", "league": "NFL", "stat": "X", "rows": 30,
             "market": "player_x", "market_rows": 10, "score": 1.0}]})
        assert "NAME match" in text
        assert "leave it out" in text

    def test_it_forbids_widening_beyond_the_findings(self):
        text = _instruction({"findings": [
            {"kind": "mappable", "league": "NFL", "stat": "X", "rows": 30,
             "market": "player_x", "market_rows": 10, "score": 1.0}]})
        assert "Do not map anything not listed" in text
        assert "do not remove existing" in text.lower()

    def test_findings_are_ordered_by_board_rows(self):
        text = _instruction({"findings": [
            {"kind": "mappable", "league": "NFL", "stat": "Small", "rows": 30,
             "market": "m1", "market_rows": 5, "score": 1.0},
            {"kind": "mappable", "league": "NFL", "stat": "Big", "rows": 300,
             "market": "m2", "market_rows": 5, "score": 1.0}]})
        assert text.index("Big") < text.index("Small")
