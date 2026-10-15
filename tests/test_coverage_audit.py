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


class TestATimeoutOverFinishedWorkIsNotAFailedRun:
    """The 2026-09-30 run (a23f43f) exited 0 and the run log still says failed.

    `decide()` returned (False, "claude timed out after 25 min"), but the agent
    had already rewritten league_markets.py and its tests. So the tree was
    dirty, the gate ran 2,943 tests green, the audit committed a23f43f, pushed
    it to main and exited 0 -- while `rec.fail()` had already been called on the
    way past, and `Run._failure` is sticky (shared/runlog.py: __exit__ reads it
    and nothing clears it). v_runs reports a crash over a commit that shipped,
    which is the worst shape a false failure can take: the next person to look
    reads "failed" and goes hunting for a break that is not there. It is also
    what dispatched the watchdog on 2026-10-02 for "coverage_audit failed 2x".

    Raising DECIDE_TIMEOUT_S (593e70e, pinned by the class above) made the kill
    rarer. It did not stop a killed-but-finished run from being MISREPORTED,
    which is a separate bug on a separate line, and this is its guard.

    The sibling class above pins the other half: a failed call that left the
    tree CLEAN produced nothing and must still be recorded failed.
    """

    def _args(self):
        return type("A", (), {"dry_run": False, "no_apply": False})()

    def _stub(self, monkeypatch, tmp_path, tests_pass=True):
        from run import coverage_audit as ca

        monkeypatch.setattr(ca, "ROOT", tmp_path)
        monkeypatch.setattr(ca, "EVIDENCE", tmp_path / "data" / "evidence.json")
        monkeypatch.setattr(ca, "gather", lambda: {
            "board_total_rows": 100, "board_mapped_rows": 44, "leagues": []})

        # The agent timed out WITH ITS WORK ON DISK. The tree must be CLEAN at
        # the entry guard and dirty only afterwards -- the audit refuses to
        # start on a dirty tree, so "dirty because the agent just wrote
        # league_markets.py" is the only way the commit path is ever reached.
        # A stub that reports dirty to both calls tests the entry refusal
        # instead, which is a different branch with its own class below.
        seen = []

        def git(*a, **k):
            if a[0] == "status":
                seen.append(1)
                out = "" if len(seen) == 1 else " M matching/league_markets.py\n"
            else:
                out = {"rev-parse": "abc1234",
                       "show": "matching/league_markets.py\n"}.get(a[0], "")
            return type("R", (), {"stdout": out, "returncode": 0})()

        monkeypatch.setattr(ca, "git", git)
        monkeypatch.setattr(ca, "decide",
                            lambda: (False, "claude timed out after 25 min"))
        monkeypatch.setattr(ca, "run_tests",
                            lambda: (tests_pass, "2943 passed"))
        # coverage_snapshot, not coverage_now: the run is judged on the ROW
        # delta now, because the percentage could not show this job working
        # (see coverage_snapshot's docstring -- twelve commits reported an
        # unmoved figure). coverage_now still exists and reads this same dict.
        monkeypatch.setattr(ca, "coverage_snapshot",
                            lambda: {"pct": 0.44, "pct_of_mappable": 0.51,
                                     "mapped_rows": 20_000,
                                     "total_rows": 45_000,
                                     "adjudicated_rows": 6_000})
        monkeypatch.setattr(ca, "_notify_done",
                            lambda *a, **k: None)
        monkeypatch.setattr(ca, "_notify_failed", lambda *a, **k: None)
        monkeypatch.setattr(ca, "_notify_none", lambda *a, **k: None)
        return ca

    def test_a_timeout_whose_work_passed_the_gate_is_not_recorded_failed(
            self, monkeypatch, tmp_path):
        ca = self._stub(monkeypatch, tmp_path)
        rec = _Rec()
        ca._main(self._args(), rec)
        assert rec.failed is None, (
            "the run committed and pushed and exited 0; recording it failed "
            "sends a human hunting for a break that is not there")
        assert rec.metrics.get("commit") == "abc1234"

    def test_but_the_timeout_is_still_on_the_record(
            self, monkeypatch, tmp_path):
        """Not-failed must not mean forgotten -- the ceiling was still hit, and
        that is the only trace of it."""
        ca = self._stub(monkeypatch, tmp_path)
        rec = _Rec()
        ca._main(self._args(), rec)
        assert "timed out" in rec.metrics.get("decide_incomplete", "")

    def test_a_timeout_whose_work_FAILED_the_gate_still_fails_the_run(
            self, monkeypatch, tmp_path):
        """The test gate is the arbiter, and it must keep its teeth: an agent
        that died mid-edit leaves a tree that does not pass, and that run is a
        real failure no matter what the clock did."""
        ca = self._stub(monkeypatch, tmp_path, tests_pass=False)
        rec = _Rec()
        with pytest.raises(SystemExit) as e:
            ca._main(self._args(), rec)
        assert "tests failed" in str(e.value)


class TestTheReasonTheAgentStoppedSurvivesTheRevert:
    """2026-10-05: the quota ran out mid-edit and the run log blamed a test.

    `decide()` returned (False, "rate limited: You've hit your session limit ·
    resets 11:30am"), the tree was dirty, so the gate ran -- correctly -- on a
    half-finished edit: a new NO_BOOK_REFERENCE key was on disk and the change
    to the two dated tests that count that dict was not. The gate failed on the
    pinned count, reverted, and raised `SystemExit("tests failed; reverted to
    a758e1a")`. `decide_incomplete` held the rate limit in `metrics`, which
    nothing reads, and `v_runs.error` -- which everything reads -- held an
    assertion diff.

    So `watchdog.check_job_failures` said "coverage_audit failed 2x in 3 days",
    `--example failures` showed a pinned count one over, and the SRE run that
    was dispatched arrived at a working test with the words "find the ROOT
    CAUSE and fix it" and no sign anywhere that the cause was a quota. That is
    79b4057's bug on its third path: the reason a human reads is the proximate
    symptom and the cause is dropped.

    THE SECOND HALF IS MECHANICAL, and is why this is not a wording
    preference. agents/budget.py::recent_rate_limit greps `runs.error` for
    "rate limited" and holds the other agents off for RATE_LIMIT_QUIET_MIN so
    unattended runs stop eating the session quota their owner needs. This path
    overwrote the word, so the agent that spends the most model time of any of
    them was the one whose throttling the back-off could not see.
    """

    LIMIT = "rate limited: You've hit your session limit · resets 11:30am"

    def _args(self):
        return type("A", (), {"dry_run": False, "no_apply": False})()

    def _stub(self, monkeypatch, tmp_path, said=LIMIT):
        from run import coverage_audit as ca

        monkeypatch.setattr(ca, "ROOT", tmp_path)
        monkeypatch.setattr(ca, "EVIDENCE", tmp_path / "data" / "evidence.json")
        monkeypatch.setattr(ca, "gather", lambda: {
            "board_total_rows": 100, "board_mapped_rows": 44, "leagues": []})

        # Clean at the entry guard, dirty afterwards: the agent got far enough
        # to write league_markets.py before the session limit cut it off, which
        # is the only way the gate is reached at all.
        seen = []

        def git(*a, **k):
            if a[0] == "status":
                seen.append(1)
                out = "" if len(seen) == 1 else " M matching/league_markets.py\n"
            else:
                out = {"rev-parse": "abc1234"}.get(a[0], "")
            return type("R", (), {"stdout": out, "returncode": 0})()

        monkeypatch.setattr(ca, "git", git)
        monkeypatch.setattr(ca, "decide", lambda: (False, said))
        monkeypatch.setattr(ca, "run_tests", lambda: (
            False, "assert len(set(NO_BOOK_REFERENCE) - {...}) == 26\n"
                   "E   AssertionError: assert 27 == 26"))
        monkeypatch.setattr(ca, "_notify_none", lambda *a, **k: None)
        return ca

    def test_the_cause_leads_the_recorded_error(self, monkeypatch, tmp_path):
        ca = self._stub(monkeypatch, tmp_path)
        notified = []
        monkeypatch.setattr(ca, "_notify_failed",
                            lambda *a: notified.append(a))

        with pytest.raises(SystemExit) as e:
            ca._main(self._args(), _Rec())

        # LEADS, not merely appears: runlog truncates `error` from the front at
        # MAX_ERROR_CHARS, and a 20-line pytest tail is longer than that.
        assert str(e.value).startswith("the agent did not finish:")
        assert "rate limited" in str(e.value)
        # The gate's verdict is still there. It is the second question now, not
        # the only one.
        assert "tests failed" in str(e.value)
        assert "abc1234" in str(e.value)
        # The phone gets the same headline, for the same reason.
        assert "rate limited" in " ".join(str(x) for x in notified[0])

    def test_an_agent_that_finished_cleanly_still_blames_only_the_tests(
            self, monkeypatch, tmp_path):
        """The ordinary bad day: the agent ran to completion and wrote a
        mapping the suite rejects. There is no cause to carry, and inventing a
        lead sentence for it would bury the one thing that matters."""
        ca = self._stub(monkeypatch, tmp_path)
        monkeypatch.setattr(ca, "decide", lambda: (True, "mapped three stats"))
        monkeypatch.setattr(ca, "_notify_failed", lambda *a: None)

        with pytest.raises(SystemExit) as e:
            ca._main(self._args(), _Rec())
        assert str(e.value).startswith("tests failed")
        assert "did not finish" not in str(e.value)

    def test_the_backoff_that_protects_the_quota_can_see_it(
            self, monkeypatch, tmp_path):
        """END TO END, through a real run-log row, because the coupling is a
        substring in a column and nothing but this would notice it breaking.

        `recent_rate_limit` returning None here is the live failure: every
        agent scheduled in the next RATE_LIMIT_QUIET_MIN minutes runs straight
        into the same exhausted session window.
        """
        from agents import budget
        from shared import runlog

        ca = self._stub(monkeypatch, tmp_path)
        monkeypatch.setattr(ca, "_notify_failed", lambda *a: None)

        assert budget.recent_rate_limit() is None, "nothing throttled yet"
        with pytest.raises(SystemExit):
            with runlog.track("coverage_audit") as rec:
                ca._main(self._args(), rec)

        row = runlog.last("coverage_audit")
        assert row["status"] == runlog.FAILED, (
            "the run lost its work and must stay loud -- the point is the "
            "reason, not the status")
        assert "rate limited" in row["error"]
        assert budget.recent_rate_limit() is not None
        allowed, why = budget.may_run()
        assert not allowed and "rate limited" in why


class TestARefusalSaysWhyInTheRunLog:
    """Both refusals raised a bare `SystemExit(1)`, so the run log could not
    tell them apart.

    2026-09-27 (the agent added NASCAR/F1/BOXING to the unpriceable pile, the
    dated set-equality tests caught it, the tree was reverted) and 2026-10-02
    (a human had uncommitted work in the tree at 8AM, so the audit correctly
    declined to fold it into an unattended commit) both land in v_runs as the
    string "SystemExit: 1". The watchdog counted them as one recurring fault.
    They share no cause, and only one of them is a fault at all.

    The exit STATUS is deliberately unchanged -- a non-integer SystemExit still
    exits 1, so Task Scheduler and run_coverage_audit.cmd's `exit /b %RC%` see
    exactly what they saw before. Only the recorded reason improves.
    """

    def test_the_dirty_tree_refusal_names_itself(self, monkeypatch, tmp_path):
        from run import coverage_audit as ca

        monkeypatch.setattr(ca, "ROOT", tmp_path)
        monkeypatch.setattr(ca, "EVIDENCE", tmp_path / "data" / "evidence.json")
        monkeypatch.setattr(ca, "gather", lambda: {
            "board_total_rows": 100, "board_mapped_rows": 44, "leagues": []})
        monkeypatch.setattr(ca, "git", lambda *a, **k: type(
            "R", (), {"stdout": " M run/query.py\n", "returncode": 0})())
        args = type("A", (), {"dry_run": False, "no_apply": False})()

        with pytest.raises(SystemExit) as e:
            ca._main(args, _Rec())
        assert "dirty" in str(e.value)
        # Not SystemExit(1): the bare code is what made this indistinguishable.
        assert str(e.value) != "1"

    def test_the_dirty_tree_refusal_is_declined_not_failed(self, monkeypatch,
                                                            tmp_path):
        """WHAT THE WATCHDOG COUNTS, which naming the reason did not fix.

        2026-10-02 and 2026-10-04 were both this refusal, both correct, and
        both recorded `failed` -- which tripped
        watchdog.check_job_failures ("coverage_audit failed 2x in 3 days") and
        dispatched an unattended SRE run to find a bug in a working guard.
        The guard still refuses and still exits non-zero; only the recorded
        STATUS changes. See shared/runlog.py::Run.decline.
        """
        from run import coverage_audit as ca

        monkeypatch.setattr(ca, "ROOT", tmp_path)
        monkeypatch.setattr(ca, "EVIDENCE", tmp_path / "data" / "evidence.json")
        monkeypatch.setattr(ca, "gather", lambda: {
            "board_total_rows": 100, "board_mapped_rows": 44, "leagues": []})
        porcelain = """ M run/query.py
?? scratch.py
"""
        monkeypatch.setattr(ca, "git", lambda *a, **k: type(
            "R", (), {"stdout": porcelain, "returncode": 0})())
        args = type("A", (), {"dry_run": False, "no_apply": False})()

        rec = _Rec()
        with pytest.raises(SystemExit):
            ca._main(args, rec)
        assert rec.failed is None, "a guard working correctly is not a failure"
        assert rec.declined and "dirty" in rec.declined
        # WHICH paths, so the next person does not have to guess whether it was
        # their own work or a job writing a tracked file. Both the 10-02 and
        # 10-04 logs recorded only "working tree is dirty".
        assert "run/query.py" in rec.declined and "scratch.py" in rec.declined

    def test_both_refusals_are_distinguishable(self):
        """The two reasons must not collapse back into one string."""
        import inspect

        from run import coverage_audit as ca

        src = inspect.getsource(ca._main)
        raises = [ln.strip() for ln in src.splitlines()
                  if "raise SystemExit" in ln]
        assert len(raises) == 2, "the two refusals are the two exits here"
        assert not any(ln == "raise SystemExit(1)" for ln in raises), \
            "a bare exit code tells the run log nothing"


class _Rec:
    """Stand-in for a runlog Run."""

    def __init__(self):
        self.metrics = {}
        self.failed = None
        self.declined = None

    def update(self, **kw):
        self.metrics.update(kw)

    def fail(self, error):
        self.failed = error

    def decline(self, why):
        self.declined = why


class TestTheDecisionTimeoutClearsTheObservedRuntime:
    """Two of four runs in the 14 days to 2026-09-30 were killed at the ceiling.

    The audit took 1302.9s, 1543.0s, 1608.6s and 1629.8s end to end against a
    1500s (25 min) limit, and the two that crossed it were recorded failed --
    one of them (a23f43f) over a commit the agent had already finished, tested
    and pushed. A timeout that fires on completed work is not a guard, it is a
    mislabel, so the limit has to sit above what the job actually takes.

    Pinned at both ends: too low and the failures come back, too high and it
    collides with the scheduler's two-hour ExecutionTimeLimit, where Windows
    kills the process and there is no run-log row at all.
    """

    def test_it_clears_the_slowest_run_on_record(self):
        from run import coverage_audit as ca

        assert ca.DECIDE_TIMEOUT_S > 1629.8, \
            "the slowest observed run must not be a timeout"

    def test_it_leaves_room_for_the_test_gate_under_the_task_limit(self):
        from run import coverage_audit as ca

        # run_tests() is capped at 900s and runs AFTER decide() returns; the
        # task's own limit is two hours.
        assert ca.DECIDE_TIMEOUT_S + 900 < 2 * 60 * 60, \
            "decide + the test gate must finish inside the 2h task limit"

    def test_decide_defaults_to_it(self):
        import inspect

        from run import coverage_audit as ca

        default = inspect.signature(ca.decide).parameters["timeout_s"].default
        assert default == ca.DECIDE_TIMEOUT_S


class TestTheMarketCutDoesNotHideWhatCanBePriced:
    """Volume is not mappability, and the cut used to conflate them.

    The packet showed the top 80 markets by snapshot volume and nothing else.
    That ordering was right; using it as the ONLY gate was not. Whether a market
    can be priced depends on two consensus books quoting both sides, which is
    unrelated to how heavily it trades -- so on the 2026-10-01 listings a top-80
    cut (floor 1,505 snapshots) hid 102 of the 144 NFL markets with 2+ consensus
    books. NFL player_tackles_assists had 4 consensus books on 47 snapshots.

    The agent discovered it by noticing five markets it had reported the previous
    day had disappeared, and correctly refused to treat the absence as evidence.
    These assert on the SELECTION, not on any comment describing it.
    """

    @staticmethod
    def _market(key, snapshots, books=()):
        return {"use_this_key": key, "feed_key": key, "snapshots": snapshots,
                "bookmakers": list(books), "consensus_books": list(books)}

    def _filler(self, n, books=("draftkings",)):
        """n heavily traded markets, enough to fill the volume ranks.

        One book by default, so that these qualify on VOLUME ONLY and a test can
        isolate what the volume rule contributes. Pass two to make them qualify
        on both rules at once.
        """
        return [self._market(f"filler_{i}", 100_000 - i, books)
                for i in range(n)]

    def test_a_thin_market_on_two_consensus_books_survives_the_cut(self):
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        tackles = self._market("player_tackles_assists", 47,
                               ["draftkings", "bet365", "fanduel", "parx"])
        out = _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [tackles])

        assert tackles in out, \
            "a devigable market was hidden for trading too little"

    def test_a_thin_market_on_one_book_is_still_cut(self):
        # The cut has to stay a cut: one book cannot be devigged, so including it
        # would just grow the packet with markets that fail rule 5 anyway.
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        lonely = self._market("player_only_one_book", 12, ["draftkings"])
        out = _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [lonely])

        assert lonely not in out

    def test_an_exchange_and_the_books_being_priced_do_not_make_a_consensus(self):
        """novig is already no-vig; prizepicks and underdog ARE the board.

        Three entries in "bookmakers" and zero consensus, so this must not reach
        the packet on book count. Measured case: player_longest_completion
        carries prizepicks and underdog among its ten.
        """
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        m = self._market("player_fake", 9, [])
        m["bookmakers"] = ["novig", "prizepicks", "underdog"]
        out = _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [m])

        assert m not in out

    def test_the_volume_ranks_are_still_included_and_still_ordered(self):
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        out = _packet_markets(self._filler(TOP_BY_VOLUME + 50))
        snaps = [m["snapshots"] for m in out]

        assert len(out) == TOP_BY_VOLUME, "the volume cut stopped applying"
        assert snaps == sorted(snaps, reverse=True), \
            "the agent reads these in order; the ordering was lost"

    def test_nothing_is_listed_twice(self):
        """A market can qualify on BOTH volume and books, and a duplicate would
        read to the agent as two separate pieces of evidence for one market."""
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        # Two books AND top-of-volume, so every filler qualifies on both rules.
        out = _packet_markets(
            self._filler(TOP_BY_VOLUME + 50, ["draftkings", "bet365"])
            + [self._market("player_thin", 1, ["draftkings", "bet365"])])
        keys = [m["use_this_key"] for m in out]

        assert len(keys) == len(set(keys))

    def test_the_consensus_count_is_computed_against_the_real_book_list(self):
        """The packet precomputes consensus_books so the agent never has to, and
        it must be filtered against the SAME list the pricing code uses."""
        from shared.feeds.parlayapi import CONSENSUS_BOOKS, EXCHANGE_BOOKS

        assert "draftkings" in CONSENSUS_BOOKS
        for book in (*EXCHANGE_BOOKS, "prizepicks", "underdog"):
            assert book not in CONSENSUS_BOOKS, \
                f"{book} would be counted as an independent reference price"

    def test_a_row_built_the_way_the_packet_builds_it_survives_the_cut(self):
        """The two halves must agree on the field name, end to end.

        _market_row() writes the consensus list and _packet_markets() reads it.
        Rename it on one side only and every thinly-traded market silently
        vanishes from the packet again -- the original bug, re-entered through a
        typo. So this feeds a REAL row from the real builder through the real cut
        rather than asserting that some string appears in the source.
        """
        from run.coverage_audit import (TOP_BY_VOLUME, _market_row,
                                        _packet_markets)

        row = _market_row(
            {"key": "player_tackles_assists", "label": "Tackles + Assists",
             "total_snapshots": 47,
             "bookmakers": ["draftkings", "bet365", "fanduel", "parx"]},
            "player_tackles_assists")

        assert len(row["consensus_books"]) == 4
        assert row in _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [row])

    def test_a_real_row_of_exchange_books_only_is_cut(self):
        from run.coverage_audit import (TOP_BY_VOLUME, _market_row,
                                        _packet_markets)

        row = _market_row(
            {"key": "player_fake", "total_snapshots": 9,
             "bookmakers": ["novig", "prizepicks", "underdog"]}, "player_fake")

        assert row["consensus_books"] == []
        assert row not in _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [row])

    def test_a_one_sided_market_is_not_admitted_on_book_count(self):
        """Milestone ladders have an over and no under, so rule 2 rejects every
        one of them however many books carry it. 142 of the 196 rows the book
        rule first added were these; admitting them grew the agent's reading by
        38% to restate rule 2 line by line."""
        from run.coverage_audit import TOP_BY_VOLUME, _packet_markets

        ladder = self._market("player_passing_yards_milestones_225_or_more", 339,
                              ["draftkings", "bet365", "fanduel", "parx", "fliff"])
        out = _packet_markets(self._filler(TOP_BY_VOLUME + 50) + [ladder])

        assert ladder not in out

    def test_a_heavily_traded_one_sided_market_is_still_shown(self):
        """The exclusion applies to the BOOK rule only. An absence in the packet
        is what caused the original false conclusions, so a one-sided market that
        trades heavily must still appear and be rejected knowingly."""
        from run.coverage_audit import _packet_markets

        anytime = self._market("player_anytime_td", 99_999, ["draftkings"])
        out = _packet_markets([anytime] + self._filler(20))

        assert anytime in out

    @pytest.mark.parametrize("key", [
        "player_longest_completion",       # a real over/under on a number
        "player_rushing_receiving_yards",  # a composite, still two-sided
        "player_passing_rushing_yards",
        "player_tackles_assists",
        "player_field_goals_made",
        "player_passing_tds",
        "batter_doubles",
    ])
    def test_the_one_sided_pattern_does_not_swallow_a_real_over_under(self, key):
        """THE WAY THIS FIX COULD BECOME THE BUG IT FIXES.

        A pattern broad enough to catch every milestone family would also catch
        `longest_`, and player_longest_completion -- 8 consensus books -- was one
        of the five markets the old volume cut hid. Excluding it here would have
        re-created the original bug inside its own fix, so the pattern is kept
        deliberately narrow and these are the names it must never match.
        """
        from run.coverage_audit import ONE_SIDED_MARKETS

        assert not ONE_SIDED_MARKETS.search(key)


class TestTheTestDisciplineRuleReachesThisAgent:
    """This job never sees agents.registry.HOUSE_RULES.

    decide() calls ask_privileged(PROMPT, ...) with no system prompt, so every
    standing rule the other six agents get is absent here -- and this is the job
    that committed `assert "187 -> 2,191 -> 6,936" in src` on 2026-10-01. Putting
    the rule only in HOUSE_RULES would have left the one agent that broke it as
    the only one not told.

    So TEST_DISCIPLINE has a single definition and is substituted into both. If
    that wiring is removed the agent silently reverts to the old behaviour, which
    is exactly the kind of quiet regression a test has to catch.
    """

    def test_the_rule_is_in_the_prompt_this_agent_actually_receives(self):
        from run.coverage_audit import PROMPT

        assert "@TEST_DISCIPLINE@" not in PROMPT, "the slot was never filled"
        assert "NEVER ON THE WORDS OF A COMMENT" in PROMPT

    def test_it_is_one_definition_and_not_two_copies(self):
        from agents.registry import HOUSE_RULES, TEST_DISCIPLINE
        from run.coverage_audit import PROMPT

        assert TEST_DISCIPLINE in PROMPT
        assert TEST_DISCIPLINE in HOUSE_RULES

    def test_the_rule_shows_what_a_real_assertion_looks_like(self):
        """A prohibition the agent cannot act on just blocks it. The rule has to
        name what to assert instead, or the next commit has no tests at all."""
        from agents.registry import TEST_DISCIPLINE

        for alternative in ("RETURN VALUE", "raised exception", "row count",
                            "commit message"):
            assert alternative in TEST_DISCIPLINE

    def test_both_prompts_are_ascii(self):
        """These reach a cp1252 Windows console. Two runs in this repo have died
        of UnicodeEncodeError after the work was already done."""
        from agents.registry import HOUSE_RULES
        from run.coverage_audit import PROMPT

        for text, name in ((PROMPT, "PROMPT"), (HOUSE_RULES, "HOUSE_RULES")):
            for ch in text:
                assert ord(ch) < 128, f"non-ASCII {ch!r} in {name}"


class TestPushMain:
    """2026-10-15: the audit committed 8f0a97e on elixir-live, pushed an
    unchanged main as a no-op, and told the phone "pushed to main"."""

    def _git(self, monkeypatch, branch, push_rc=0, ancestor_rc=0):
        from run import coverage_audit as ca
        calls = []

        def git(*a, **k):
            calls.append(a)
            out, rc = "", 0
            if a[:2] == ("rev-parse", "--abbrev-ref"):
                out = branch
            elif a[0] == "push":
                rc = push_rc
            elif a[0] == "merge-base":
                rc = ancestor_rc
            return type("R", (), {"stdout": out, "returncode": rc})()

        monkeypatch.setattr(ca, "git", git)
        return ca, calls

    def test_off_main_it_does_not_push_or_claim_to(self, monkeypatch):
        ca, calls = self._git(monkeypatch, "elixir-live")
        pushed, where = ca.push_main("8f0a97e")
        assert not pushed and "elixir-live" in where and "NOT pushed" in where
        assert not any(a[0] == "push" for a in calls)

    def test_on_main_a_verified_push_is_pushed(self, monkeypatch):
        ca, _ = self._git(monkeypatch, "main")
        assert ca.push_main("abc1234") == (True, "pushed to main")

    def test_an_exit_zero_is_not_proof(self, monkeypatch):
        ca, _ = self._git(monkeypatch, "main", ancestor_rc=1)
        pushed, where = ca.push_main("abc1234")
        assert not pushed and "not on origin/main" in where

    def test_a_failed_push_says_so(self, monkeypatch):
        ca, _ = self._git(monkeypatch, "main", push_rc=1)
        assert ca.push_main("abc1234") == (False, "COMMIT MADE BUT PUSH FAILED")
