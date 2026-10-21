"""The watchdog checks added for the measurement pipeline.

Both exist for failures nothing else can see. A job that runs on schedule,
exits 0, and stores nothing looks identical to a healthy one from every angle
except the database — so these ask the database.
"""

import time

import pytest

from run import watchdog
from shared import alertstate, db, identity, linestore, outcomestore

TIP_FUTURE = "2099-01-01T00:00:00Z"


class TestClosingLines:
    def test_an_empty_store_is_reported(self):
        r = watchdog.check_closing_lines()
        assert r and r["issue"] == "closing_lines_missing"
        assert "snapshot_lines" in r["body"]

    def test_a_fresh_snapshot_is_quiet(self):
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}])
        assert watchdog.check_closing_lines() is None

    def test_a_stale_snapshot_is_reported(self):
        """The silent-and-total failure: linestore REFUSES a quote taken after
        first pitch, so a job that drifts past the games stores nothing while
        exiting 0 every night, and the loss is unrecoverable."""
        old = time.time() - (watchdog.CLOSING_LINES_MAX_H + 5) * 3600
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}],
            observed_ts=old)
        r = watchdog.check_closing_lines()
        assert r and r["issue"] == "closing_lines_stale"
        assert "cannot be recovered" in r["body"]

    def test_it_names_the_job_and_the_ordering_constraint(self):
        old = time.time() - (watchdog.CLOSING_LINES_MAX_H + 5) * 3600
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}],
            observed_ts=old)
        body = watchdog.check_closing_lines()["body"]
        assert "snapshot lines" in body and "BEFORE" in body


class TestOutcomes:
    def test_an_empty_table_is_reported(self):
        r = watchdog.check_outcomes()
        assert r and r["issue"] == "outcomes_missing"
        assert "run.backfill" in r["body"]

    def test_a_fresh_settlement_is_quiet(self):
        outcomestore.record("g", "p", "hits", 2.0, "mlb_statsapi")
        assert watchdog.check_outcomes() is None

    def test_a_stale_settlement_is_reported(self):
        outcomestore.record("g", "p", "hits", 2.0, "mlb_statsapi")
        old = time.time() - (watchdog.OUTCOMES_MAX_H + 5) * 3600
        with db.write_lock:
            db.connect().execute("UPDATE outcomes SET ingest_ts=?", (old,))
            db.connect().commit()
        r = watchdog.check_outcomes()
        assert r and r["issue"] == "outcomes_stale"

    def test_it_asks_the_database_not_a_file(self):
        """settle_outcomes is idempotent: it can run daily, write nothing new,
        and still leave a fresh mtime behind. The question is whether new
        VALUES arrived, which only the table can answer."""
        import inspect
        src = inspect.getsource(watchdog.check_outcomes)
        assert "MAX(ingest_ts)" in src
        assert "st_mtime" not in src


class TestIdentityConflicts:
    def test_no_conflicts_is_quiet(self):
        assert watchdog.check_identity_conflicts() is None

    def test_a_conflict_is_reported_without_alarm(self):
        """Nothing is wrong, only missing -- those rows are simply never
        graded. It reports so they can be resolved, and offers no auto-fix,
        because the resolution is a judgement about who someone is."""
        identity.resolve_player("mlb_statsapi", "Will Smith", "MLB",
                                source_id="1", team_abbr="LAD")
        identity.resolve_player("mlb_statsapi", "Will Smith", "MLB",
                                source_id="2", team_abbr="ATL")
        identity.resolve_player("prizepicks", "Will Smith", "MLB")
        r = watchdog.check_identity_conflicts()
        assert r and r["issue"] == "identity_conflicts"
        assert r["action"] == "none"
        assert "Will Smith" in r["body"]

    def test_a_team_conflict_names_its_source_key(self):
        """CFB has three teams called Tigers, so two conflicts rendered as the
        same nine characters -- "Tigers (CFB), Tigers (CFB)" -- and the thing
        that tells them apart is the source's own key: `mizz` is Missouri,
        `mem` is Memphis."""
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="AUB")
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="CLEM")
        identity.resolve_team("prizepicks", "CFB", name="Tigers")
        r = watchdog.check_identity_conflicts()
        if r:                       # only if the bare name really was ambiguous
            assert "[" in r["body"], "the source key is missing from the alert"

    def test_a_team_conflict_is_not_told_to_use_split_player(self):
        """split_player is for a PLAYER. A team resolves itself once any source
        supplies its abbreviation, and the candidates offered for the two CFB
        Tigers were all wrong teams -- so following that advice would have
        introduced a bad mapping rather than fixed anything."""
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="AUB")
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="LSU")
        identity.resolve_team("prizepicks", "CFB", name="Tigers")
        r = watchdog.check_identity_conflicts()
        if r and all(x["kind"] == "team" for x in identity.conflicts()):
            assert "split_player" not in r["body"]

    def test_the_headline_count_matches_the_list(self):
        """The count came from identity.stats(), which reads the RAW table,
        while the body came from conflicts(), which prunes. So the headline
        said 2 while the body listed one -- and the one it dropped was the one
        that had been fixed."""
        identity.resolve_player("mlb_statsapi", "Cal Quantrill", "MLB",
                                source_id="10", team_abbr="TEX")
        identity.resolve_player("mlb_statsapi", "Cal Quantrill", "MLB",
                                source_id="11", team_abbr="SEA")
        identity.resolve_player("prizepicks", "Cal Quantrill", "MLB")
        r = watchdog.check_identity_conflicts()
        if r:
            assert str(len(identity.conflicts())) in r["title"]


class TestDeclinedJobs:
    """A job that keeps REFUSING to run, which no failure check sees any more.

    Giving the coverage audit's dirty-tree refusal its own run-log status
    (shared/runlog.py::Run.decline) stopped it inflating `failures` and
    dispatching an SRE agent at a guard that was working. The cost is that
    nothing counts it, and a job declining every morning is a real outage in
    polite words -- so the repetition has to be loud somewhere.
    """

    def _declines(self, job, n):
        from shared import runlog

        for _ in range(n):
            with runlog.track(job) as run:
                run.decline("working tree is dirty; refusing to patch over it")

    def test_one_decline_is_not_an_alarm(self):
        """Somebody had uncommitted work at 8AM. That is a Tuesday."""
        self._declines("coverage_audit", 1)
        assert watchdog.check_jobs_declined() is None

    def test_two_declines_in_three_days_is(self):
        """Same threshold as check_job_failures, so the reclassification
        cannot make a recurring problem quieter than it was before."""
        self._declines("coverage_audit", 2)
        f = watchdog.check_jobs_declined()
        assert f and f["issue"] == "jobs_declined"
        assert "coverage_audit" in f["title"] and "2x" in f["title"]
        # The reason, so the push says what to clear.
        assert "dirty" in f["body"]

    def test_the_reason_survives_a_later_ok_run(self):
        """2026-10-12: two declines, then the tree was cleaned and the audit
        ran ok. The finding still (correctly) fired, but quoted the newest
        run's error -- None -- and the push said "Most recent reason: ?"."""
        from shared import runlog

        self._declines("coverage_audit", 2)
        with runlog.track("coverage_audit"):
            pass
        f = watchdog.check_jobs_declined()
        assert f and "dirty" in f["body"]

    def test_a_decline_does_not_reach_the_failure_check(self):
        """The whole point: two correct refusals used to read as
        "coverage_audit failed 2x in 3 days"."""
        self._declines("coverage_audit", 2)
        assert watchdog.check_job_failures() is None

    def test_it_does_not_summon_an_agent(self):
        """An unmet precondition the job does not own is not a code bug, and
        the only code change available is removing the guard -- the one thing
        an unattended agent must never be pointed at. Same rule that took
        job_missing out of the list."""
        assert "jobs_declined" not in watchdog.SRE_DISPATCH_ISSUES


class TestRegistration:
    def test_the_new_checks_are_wired_in(self):
        """A check nobody calls is worse than no check: it reads as coverage."""
        for fn in (watchdog.check_outcomes, watchdog.check_identity_conflicts,
                   watchdog.check_closing_lines, watchdog.check_jobs_declined):
            assert fn in watchdog.CHECKS

    def test_one_failing_check_does_not_hide_the_others(self, monkeypatch):
        def _boom():
            raise RuntimeError("check exploded")

        monkeypatch.setattr(watchdog, "CHECKS", (_boom,
                                                 watchdog.check_outcomes))
        found = watchdog.run_checks()
        issues = {f["issue"] for f in found}
        assert any("error" in i for i in issues)
        assert "outcomes_missing" in issues


class TestLiveFeeds:
    """The 2026-09-15 outage: ten hours of live feed lost on a machine that
    was powered on the whole time, while every check reported healthy.

    Nothing here watched the event log. The board file was yesterday's and
    fresh enough, the jobs that ran exited 0, and no job failed because no job
    ran. A process started by hand had simply never been restarted after a
    reboot, and that is invisible to every check that asks "did the thing that
    ran, run correctly".
    """

    @staticmethod
    def _venue(monkeypatch, **over):
        row = {"venue": "board_live", "age_h": 0.1, "age_s": 360.0,
               "late": False, "supervised": True, "readable": True,
               "bytes": 1, "from_mtime": True, "driver": "stream",
               "expected_every_s": 3600.0}
        row.update(over)
        from shared import eventlog
        monkeypatch.setattr(eventlog, "venue_freshness", lambda *a, **k: [row])

    def test_a_live_feed_is_quiet(self, monkeypatch):
        self._venue(monkeypatch)
        assert watchdog.check_live_feeds() is None

    def test_a_stalled_feed_is_reported(self, monkeypatch):
        self._venue(monkeypatch, age_h=10.1, age_s=36360.0, late=True)
        r = watchdog.check_live_feeds()
        assert r and r["issue"] == "live_feed_stalled"
        assert "board_live" in r["title"]
        # A one-tap restart, because this one is a long-running process rather
        # than a scheduled pass -- the fix really is "start it again".
        assert r["action"] == "board_live"

    def test_an_unreadable_feed_does_not_say_infinity(self, monkeypatch):
        """age_h is float('inf') for a partition holding nothing readable, and
        "silent infh" is not a reading anyone can act on."""
        self._venue(monkeypatch, age_h=float("inf"), age_s=float("inf"),
                    late=True, readable=False)
        r = watchdog.check_live_feeds()
        assert r and "inf" not in r["title"]
        assert "unreadable" in r["title"]

    def test_an_unsupervised_venue_never_raises(self, monkeypatch):
        """Silence from something nothing is configured to drive is a
        configuration gap, not a fault. eventlog decides this via
        VENUE_CADENCE; a check that pages every evening about it is one that
        teaches you to swipe alerts away."""
        self._venue(monkeypatch, age_h=99.0, late=False, supervised=False)
        assert watchdog.check_live_feeds() is None


class TestAlertState:
    """Dedup, cooldown, escalation and the cleared message.

    Without this, watchdog pushes every finding at priority=high on every run.
    At one run a day that already produced eleven consecutive nights of
    identical identity_conflicts notifications; at the five-minute cadence the
    feed check wants, it would be 288 a day and the alerts would stop being
    read. Every test here is about not training the user to ignore their phone.
    """

    def test_a_new_issue_is_announced(self):
        send, why = alertstate.should_send("live_feed_stalled")
        assert send and why == "new"

    def test_the_same_issue_is_suppressed_inside_its_cooldown(self):
        alertstate.record_seen("live_feed_stalled", sent=True)
        send, why = alertstate.should_send("live_feed_stalled")
        assert not send
        assert "suppressed" in why

    def test_cooldown_is_per_issue_not_global(self):
        """A stalled feed is losing unrecoverable ticks and deserves a nudge
        every half hour. Low credits is a fact about the month. One number
        cannot serve both."""
        assert alertstate.cooldown_for("live_feed_stalled") < \
            alertstate.cooldown_for("credits_low")

    def test_an_issue_resurfaces_once_its_cooldown_expires(self):
        past = time.time() - alertstate.cooldown_for("live_feed_stalled") - 60
        alertstate.record_seen("live_feed_stalled", sent=True, now=past)
        send, _ = alertstate.should_send("live_feed_stalled")
        assert send

    def test_a_long_unresolved_issue_escalates(self):
        old = time.time() - alertstate.ESCALATE_AFTER_S - 3600
        alertstate.record_seen("live_feed_stalled", sent=True, now=old)
        assert alertstate.is_escalated("live_feed_stalled")

    def test_resolving_reports_once_then_forgets(self):
        """The message that earns trust. An alerting system that never says
        'fixed' turns every notification into homework of unknown size."""
        alertstate.record_seen("live_feed_stalled", sent=True)

        first = alertstate.take_resolved(present=set())
        assert [r["issue"] for r in first] == ["live_feed_stalled"]
        assert first[0]["announce"] is True

        # Taken means taken -- a resolution that can be delivered twice is
        # just another way to be noisy.
        assert alertstate.take_resolved(present=set()) == []

    def test_an_issue_still_present_is_not_resolved(self):
        alertstate.record_seen("live_feed_stalled", sent=True)
        assert alertstate.take_resolved(present={"live_feed_stalled"}) == []

    def test_clearing_something_never_announced_is_not_announced(self):
        """Suppressed the whole time it existed, so saying it is over would be
        noise about noise."""
        alertstate.record_seen("quiet_thing", sent=False)
        r = alertstate.take_resolved(present=set())
        assert [x["announce"] for x in r] == [False]


class TestBoardLiveHealth:
    """Judging the feed on FRAMES rather than archive mtime.

    The upstream heartbeats every 30s, so frames arrive whether or not a game
    is on the board. That makes their absence unambiguous, where an absence of
    matched rows is just a thin slate -- which is why the mtime check needs a
    two-hour grace and this one does not.
    """

    def test_unreachable_is_inconclusive_not_a_finding(self, monkeypatch):
        """The service restarts on failure; a reading taken mid-restart must
        not page about a system already fixing itself. A real outage is still
        caught by the archive check, just more slowly."""
        def boom(*a, **k):
            raise OSError("connection refused")

        monkeypatch.setattr("urllib.request.urlopen", boom)
        assert watchdog._board_live_health() is None

    def test_a_404_is_inconclusive_not_a_dead_feed(self, monkeypatch):
        """An older build has no /api/health. Treating that as a dead feed
        would fire a high-priority alert every time a release lagged the
        checker by one deploy -- a false alarm manufactured by the monitoring
        itself."""
        import urllib.error

        def old_build(*a, **k):
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)

        monkeypatch.setattr("urllib.request.urlopen", old_build)
        assert watchdog._board_live_health() is None

    def test_a_partial_job_only_clears_what_it_checked(self):
        """run.pulse checks the live feed and nothing else. Without scoping, a
        five-minute pulse run would 'resolve' a stale settlement it never
        looked at, and the daily watchdog would re-raise it as new -- an alert
        that flaps forever because two jobs disagree about what they saw."""
        alertstate.record_seen("live_feed_stalled", sent=True)
        alertstate.record_seen("settlement_stale", sent=True)

        r = alertstate.take_resolved(present=set(), only={"live_feed_stalled"})
        assert [x["issue"] for x in r] == ["live_feed_stalled"]

        # Untouched, still outstanding, still the daily job's business.
        assert alertstate.should_send("settlement_stale")[0] is False


class TestDeployStale:
    """2026-10-15: the live app was the 10-07 build, 12 lib/ commits behind,
    and the only place that said so was an agent report nobody is pushed."""

    def _stamp(self, tmp_path, built):
        import os
        p = tmp_path / "start_erl.data"
        p.write_text("x")
        os.utime(p, (built, built))
        return p

    def test_commits_waiting_past_the_grace_alert(self, tmp_path, monkeypatch):
        from run import deploy
        monkeypatch.setattr(deploy, "task_registered", lambda: True)
        built, now = 1_000_000.0, 1_000_000.0 + 8 * 86400
        monkeypatch.setattr(watchdog, "_git_commits_since", lambda ts: [
            (built + 3600, "an old fix"), (now - 60, "the goblin fix")])
        f = watchdog.check_deploy_stale(now=now, stamp=self._stamp(tmp_path, built))
        assert f["issue"] == "deploy_stale" and f["action"] == "none"
        assert "2 commit(s)" in f["title"]
        assert "the goblin fix" in f["body"] and "run.deploy" in f["body"]

    def test_no_deploy_task_is_its_own_issue(self, tmp_path, monkeypatch):
        """Only a person can register the elevated task, so that case must
        not dispatch the SRE every cooldown to be told so."""
        from run import deploy
        monkeypatch.setattr(deploy, "task_registered", lambda: False)
        built, now = 1_000_000.0, 1_000_000.0 + 8 * 86400
        monkeypatch.setattr(watchdog, "_git_commits_since",
                            lambda ts: [(built + 3600, "a fix")])
        f = watchdog.check_deploy_stale(now=now, stamp=self._stamp(tmp_path, built))
        assert f["issue"] == "deploy_unregistered"
        assert "register_deploy_task.ps1" in f["body"]
        assert "deploy_unregistered" not in watchdog.SRE_DISPATCH_ISSUES

    def test_a_commit_inside_the_grace_is_not_yet_a_finding(self, tmp_path,
                                                            monkeypatch):
        built, now = 1_000_000.0, 1_000_000.0 + 86400
        monkeypatch.setattr(watchdog, "_git_commits_since",
                            lambda ts: [(now - 3600, "just committed")])
        assert watchdog.check_deploy_stale(
            now=now, stamp=self._stamp(tmp_path, built)) is None

    def test_up_to_date_never_deployed_or_no_git_is_silent(self, tmp_path,
                                                           monkeypatch):
        monkeypatch.setattr(watchdog, "_git_commits_since", lambda ts: [])
        assert watchdog.check_deploy_stale(
            stamp=self._stamp(tmp_path, 1.0)) is None
        assert watchdog.check_deploy_stale(stamp=tmp_path / "nope") is None

        def _no_git(ts):
            raise FileNotFoundError("git")
        monkeypatch.setattr(watchdog, "_git_commits_since", _no_git)
        assert watchdog.check_deploy_stale(
            stamp=self._stamp(tmp_path, 1.0)) is None

    def test_wired_in_and_dispatched_to_the_sre(self):
        """2026-10-15, the operator: "let agents deploy"."""
        assert watchdog.check_deploy_stale in watchdog.CHECKS
        assert "deploy_stale" in watchdog.SRE_DISPATCH_ISSUES


class TestUpstreamOutage:
    """2026-10-18 to 10-20: a ParlayAPI outage, then a flaky day, read as
    "poll_board failed 72x in 3 days" and dispatched the SRE agent three
    nights running, while the pulse paged live_feed_stalled every 30 minutes.
    """

    NO_ROWS = "poll returned no rows; board.db left as it was"
    TIMEOUT = ("RuntimeError: ParlayAPI /sports/baseball_mlb/events timed out: "
               "The read operation timed out")
    BAD_GATEWAY = ("RuntimeError: ParlayAPI /sports/basketball_wnba/events -> "
                   "HTTP 502: error code: 502")

    def _runs(self, job, *errors):
        """One run per entry, oldest first: an error string fails it, None is ok."""
        from shared import runlog

        for err in errors:
            with runlog.track(job) as run:
                if err:
                    run.fail(err)

    @pytest.mark.parametrize("err", [NO_ROWS, TIMEOUT, BAD_GATEWAY])
    def test_the_weekend_errors_are_upstream(self, err):
        assert watchdog.is_upstream_error(err)

    @pytest.mark.parametrize("err", [
        "SystemExit: tests failed; reverted to 7e7d4f2.",
        # A refused key is OUR configuration, not their outage.
        "RuntimeError: ParlayAPI /sports/x/events -> HTTP 401: unauthorized",
        "KeyError: 'line_score'",
        None,
    ])
    def test_everything_else_is_not(self, err):
        assert not watchdog.is_upstream_error(err)

    def test_upstream_failures_do_not_make_job_failing(self):
        self._runs("poll_board", self.NO_ROWS, self.TIMEOUT, self.BAD_GATEWAY)
        assert watchdog.check_job_failures() is None

    def test_they_are_reported_without_a_dispatch(self):
        self._runs("poll_board", self.NO_ROWS, self.BAD_GATEWAY)
        f = watchdog.check_upstream_failing()
        assert f and f["issue"] == "upstream_failing"
        assert "poll_board 2x" in f["title"] and "502" in f["body"]
        assert "upstream_failing" not in watchdog.SRE_DISPATCH_ISSUES
        assert "parlayapi_down" not in watchdog.SRE_DISPATCH_ISSUES

    def test_a_local_failure_still_dispatches(self):
        """Mixed in with an outage, a real bug must not be hidden by it."""
        self._runs("poll_board", self.NO_ROWS, "KeyError: 'tier'",
                   self.TIMEOUT, "KeyError: 'tier'")
        f = watchdog.check_job_failures()
        assert f and "poll_board failed 2x" in f["title"]

    def test_three_upstream_polls_in_a_row_is_an_outage(self):
        self._runs("poll_board", None, self.NO_ROWS, self.TIMEOUT, self.NO_ROWS)
        f = watchdog.check_parlayapi_down()
        assert f and f["issue"] == "parlayapi_down" and "3 polls" in f["title"]
        assert f["issue"] in watchdog.FEED_ISSUES

    def test_a_blip_is_not(self):
        self._runs("poll_board", self.NO_ROWS, self.NO_ROWS, None)
        assert watchdog.check_parlayapi_down() is None
        self._runs("poll_board", self.TIMEOUT, self.TIMEOUT)
        assert watchdog.check_parlayapi_down() is None

    def test_a_local_failure_breaks_the_streak(self):
        self._runs("poll_board", self.NO_ROWS, self.NO_ROWS, "KeyError: 'x'")
        assert watchdog.check_parlayapi_down() is None

    def test_an_outage_folds_the_feed_alerts(self):
        down = {"issue": "parlayapi_down", "title": "t"}
        feed = {"issue": "live_feed_stalled", "title": "t"}
        poller = {"issue": "poller_stale", "title": "t"}
        other = {"issue": "settlement_stale", "title": "t"}
        assert watchdog.fold_outage([feed, poller, down, other]) == [down, other]

    def test_no_outage_folds_nothing(self):
        """Sockets silent while the REST feed answers is a LOCAL fault."""
        feed = {"issue": "live_feed_stalled", "title": "t"}
        assert watchdog.fold_outage([feed]) == [feed]

    def test_the_daily_check_is_wired_in(self):
        assert watchdog.check_upstream_failing in watchdog.CHECKS

    def test_the_pulse_owns_the_outage(self):
        """Like every FEED_ISSUES finding: only the pulse raises and clears
        it; the daily run uses it to fold, never as a finding of its own."""
        import inspect
        from run import pulse
        assert watchdog.check_parlayapi_down not in watchdog.CHECKS
        assert "check_parlayapi_down()" in inspect.getsource(pulse)

    def test_a_passed_outage_folds_too(self):
        feed = {"issue": "live_feed_stalled", "title": "t"}
        other = {"issue": "settlement_stale", "title": "t"}
        assert watchdog.fold_outage([feed, other], {"issue": "parlayapi_down"}) == [other]

    def test_the_pulse_sends_one_alert_and_resolves_nothing(self, monkeypatch):
        """Mid-outage: one parlayapi_down push, and the live_feed_stalled
        alert already open is neither re-sent nor announced Resolved."""
        from run import deploy, pulse
        from shared import notify

        sent, pushed = [], []
        alertstate.record_seen("live_feed_stalled", True)
        monkeypatch.setattr(deploy, "deploying", lambda: False)
        monkeypatch.setattr(deploy, "maybe_start", lambda: "idle")
        monkeypatch.setattr(watchdog, "check_live_feeds",
                            lambda: {"issue": "live_feed_stalled", "title": "silent"})
        monkeypatch.setattr(watchdog, "check_poller",
                            lambda: {"issue": "poller_stale", "title": "silent"})
        monkeypatch.setattr(watchdog, "check_watchdog_ran", lambda: None)
        monkeypatch.setattr(watchdog, "check_parlayapi_down",
                            lambda: {"issue": "parlayapi_down", "title": "down",
                                     "action": "none", "body": ""})
        monkeypatch.setattr(watchdog, "alert", lambda f, dry: sent.append(f["issue"]))
        monkeypatch.setattr(notify, "push", lambda *a, **k: pushed.append(a[0]))
        monkeypatch.setattr("sys.argv", ["pulse"])

        with pytest.raises(SystemExit):
            pulse.main()

        assert sent == ["parlayapi_down"]
        assert not [p for p in pushed if p.startswith("Resolved")]
        assert alertstate._row("live_feed_stalled") is not None

    def test_the_outage_alert_does_not_nag_every_half_hour(self):
        assert alertstate.cooldown_for("parlayapi_down") >= 2 * 3600
