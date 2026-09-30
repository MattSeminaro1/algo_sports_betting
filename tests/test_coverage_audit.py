"""The daily coverage audit's guards.

This job edits league_markets.py, commits to main and pushes with no human in
the loop, so a wrong judgement here does not waste a morning -- it ships. These
pin the parts that are deterministic; the semantic decision is Claude's, and
the test suite is what gates it.
"""

import pytest

from run.coverage_audit import PROMPT, candidate_sports, is_period_league


class TestPeriodLeaguesAreNeverAudited:
    """Books quote the FULL GAME.

    A 17.0 first-half line priced against a full-game market is a different
    event worth roughly double the production, so mapping one manufactures an
    edge that does not exist. The first version of this job proposed exactly
    that for NFLSZN, NFL1H, NHLSZN, CFB1H and NFL1Q before the guard existed.
    """

    @pytest.mark.parametrize("league", [
        "NFL1H", "NFL1Q", "NFLSZN", "CFB1H", "CFBSZN", "NBASZN", "NHLSZN",
        "WNBA1H", "WNBA1Q", "MLBLIVE"])
    def test_period_season_and_live_leagues_are_excluded(self, league):
        assert is_period_league(league)

    @pytest.mark.parametrize("league", [
        "NFL", "MLB", "CFB", "NBA", "WNBA", "TENNIS", "EPL", "SOCCER"])
    def test_full_game_leagues_are_audited(self, league):
        assert not is_period_league(league)

    def test_the_check_is_case_insensitive(self):
        assert is_period_league("nfl1h")
        assert is_period_league("mlblive")


class TestCandidateSports:
    SPORTS = [
        {"key": "americanfootball_ncaaf", "title": "NCAAF",
         "description": "US College Football"},
        {"key": "americanfootball_nfl", "title": "NFL",
         "description": "US Football"},
        {"key": "tennis_atp", "title": "ATP", "description": "Tennis ATP"},
        {"key": "baseball_mlb", "title": "MLB",
         "description": "US Major League Baseball"},
    ]

    def test_an_obvious_league_finds_its_sport(self):
        got = [c["key"] for c in candidate_sports("NFL", self.SPORTS)]
        assert "americanfootball_nfl" in got

    def test_it_stays_generous_rather_than_precise(self):
        """CFB and americanfootball_ncaaf share no tokens, so a strict filter
        would drop the one league that turned out to be mappable. Narrowing
        here hides the right answer from the step that can judge it."""
        got = [c["key"] for c in candidate_sports("TENNIS", self.SPORTS)]
        assert got, "a generous matcher should still surface something"

    def test_results_are_capped(self):
        many = self.SPORTS * 40
        assert len(candidate_sports("NFL", many, limit=6)) <= 6


class TestThePromptCarriesItsGuards:
    """The prompt is the only thing standing between evidence and a bad
    mapping, so its load-bearing instructions are asserted rather than assumed.
    """

    def test_it_demands_the_same_event_not_a_name_match(self):
        assert "SAME EVENT" in PROMPT
        assert "Name similarity is not" in PROMPT

    def test_it_names_the_one_sided_trap(self):
        for word in ("Anytime", "milestone", "ONE-SIDED"):
            assert word in PROMPT

    def test_it_warns_that_keys_differ_between_sports(self):
        assert "player_receiving_yards" in PROMPT
        assert "player_reception_yds" in PROMPT

    def test_it_forbids_period_league_mappings(self):
        assert "1H" in PROMPT and "SZN" in PROMPT

    def test_it_allows_none_as_an_answer(self):
        """A stat with no honest match must be mappable to None. Without this
        the prompt pressures a mapping where none exists."""
        assert "map it to None" in PROMPT
        assert "not a failure" in PROMPT

    def test_it_confines_edits_to_the_mapping_module(self):
        assert "league_markets.py ONLY" in PROMPT

    def test_it_requires_a_test_per_mapping(self):
        assert "tests/test_league_coverage.py" in PROMPT

    def test_it_requires_a_summary_for_the_operator(self):
        assert "coverage_summary.txt" in PROMPT


class TestACliFailureIsNotASilentSuccess:
    """`ok` from `decide()` was assigned and never read.

    A timeout, a session limit or a missing CLI all leave the working tree
    clean, so the job fell through to the "no change made" branch -- notified
    the operator as though the agent had looked and found nothing to map, and
    recorded `ok` in the run log. v_job_health is the only surface anybody
    reads for this job, and it would have shown a healthy daily audit.

    Same defect, same day, in agents/runner.py::_run_writer; see
    tests/test_agent_runner.py for that half.
    """

    def _args(self):
        return type("A", (), {"dry_run": False, "no_apply": False})()

    def _stub(self, monkeypatch, tmp_path, ok):
        from run import coverage_audit as ca

        # ROOT too: _main prints EVIDENCE.relative_to(ROOT).
        monkeypatch.setattr(ca, "ROOT", tmp_path)
        monkeypatch.setattr(ca, "EVIDENCE", tmp_path / "data" / "evidence.json")
        monkeypatch.setattr(ca, "gather", lambda: {
            "board_total_rows": 100, "board_mapped_rows": 44, "leagues": []})
        monkeypatch.setattr(ca, "git", lambda *a, **k: type(
            "R", (), {"stdout": "" if a[0] == "status" else "abc1234"})())
        monkeypatch.setattr(ca, "decide", lambda: (ok, "claude timed out"))
        monkeypatch.setattr(ca, "_notify_none", lambda said: None)
        return ca

    def test_a_failed_decision_marks_the_run_failed(self, monkeypatch, tmp_path):
        ca = self._stub(monkeypatch, tmp_path, ok=False)
        rec = _Rec()
        ca._main(self._args(), rec)
        assert rec.failed and "timed out" in rec.failed

    def test_a_clean_tree_after_a_SUCCESSFUL_call_is_still_ok(
            self, monkeypatch, tmp_path):
        """"I looked and nothing needed mapping" is the ordinary outcome and
        must stay green -- the distinction the missing check erased."""
        ca = self._stub(monkeypatch, tmp_path, ok=True)
        rec = _Rec()
        ca._main(self._args(), rec)
        assert rec.failed is None


class _Rec:
    """Stand-in for a runlog Run."""

    def __init__(self):
        self.metrics = {}
        self.failed = None

    def update(self, **kw):
        self.metrics.update(kw)

    def fail(self, error):
        self.failed = error
