"""run.poll_board and the board.db half of batch_pickem/parlay_board.py.

The property everything here protects: ParlayAPI's PrizePicks feed is a
rolling, PARTIAL view (15-25% of standard lines swap out minute to minute,
measured 2026-10-14), so one poll's absence must never read as a pull, and a
straggler must never read as a move. Plus the two things that make writing it
into board.db safe: pulled rows stay gradeable, and a line seen by both the
scrape and the poller is graded once.
"""

from __future__ import annotations

import time

from batch_pickem import parlay_board
from run import poll_board
from shared import db, outcomestore, pplinestore


def _feed(**kw) -> dict:
    row = {"sport_key": "americanfootball_nfl", "canonical_event_id": "e1",
           "commence_time": "2099-10-18T17:00:00Z", "bookmaker": "prizepicks",
           "player": "AJ Barner", "market_key": "player_receiving_yards",
           "period": "FULL", "market": "Receiving Yards", "line": 24.5,
           "odds_type": "standard", "last_update": "2099-01-01T00:00:00Z"}
    row.update(kw)
    return row


def _row(**kw) -> dict:
    return parlay_board.to_board_row(_feed(**kw))


def _board(pid):
    return db.connect().execute(
        "SELECT line, status, updated FROM board WHERE projection_id = ?",
        (pid,)).fetchone()


def _history(pid):
    return [tuple(r) for r in db.connect().execute(
        "SELECT event, line, prev_line FROM pp_line_history "
        "WHERE projection_id = ? ORDER BY hist_id", (pid,))]


SPORTS = ["americanfootball_nfl"]


class TestDiff:
    def test_open_move_pulled(self):
        prev = {"a": {"line": 24.5}, "b": {"line": 3.5, "player": "X"}}
        cur = {"a": {"line_score": 26.5}, "c": {"line_score": 1.5}}
        got = {(c["projection_id"], c["event"]) for c in
               pplinestore.diff(prev, cur)}
        assert got == {("a", "move"), ("c", "open"), ("b", "pulled")}

    def test_a_removed_line_reappearing_is_a_return(self):
        got = pplinestore.diff({}, {"a": {"line_score": 24.5}}, {"a": 24.5})
        assert [(c["event"], c["line"], c["prev_line"]) for c in got] == [
            ("return", 24.5, 24.5)]

    def test_an_unchanged_line_writes_nothing(self):
        assert pplinestore.diff({"a": {"line": 24.5}},
                                {"a": {"line_score": 24.5}}) == []


class TestStore:
    def test_a_first_poll_opens_everything(self):
        r = _row()
        parlay_board.store([r], SPORTS)
        assert _board(r["projection_id"])[1] == "pre_game"
        assert _history(r["projection_id"]) == [("open", 24.5, None)]

    def test_a_move_is_one_series(self):
        parlay_board.store([_row()], SPORTS)
        r = _row(line=26.5, last_update="2099-06-01T00:00:00Z")
        parlay_board.store([r], SPORTS)
        assert _board(r["projection_id"])[0] == 26.5
        assert _history(r["projection_id"])[-1] == ("move", 26.5, 24.5)

    def test_one_missing_poll_is_not_a_pull(self):
        r, other = _row(), _row(player="Bo Melton")
        parlay_board.store([r, other], SPORTS)
        parlay_board.store([other], SPORTS)          # r absent this poll
        assert _board(r["projection_id"])[1] == "pre_game"
        assert [e for e, *_ in _history(r["projection_id"])] == ["open"]

    def test_unseen_past_the_window_is_pulled_and_kept(self):
        r, other = _row(), _row(player="Bo Melton")
        parlay_board.store([r, other], SPORTS)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated = ? WHERE projection_id = ?",
                        (time.time() - parlay_board.PULL_AFTER_S - 5,
                         r["projection_id"]))
            con.commit()
        parlay_board.store([other], SPORTS)
        # Removed, not deleted -- it must still be there to grade.
        assert _board(r["projection_id"])[1] == "removed"
        assert _history(r["projection_id"])[-1][0] == "pulled"

    def test_a_pulled_line_seen_again_is_a_return_not_an_open(self):
        """2026-10-15: 907 of 3,383 overnight pulls came back at the same
        line 200-250 minutes later -- the feed, not PrizePicks."""
        r, other = _row(), _row(player="Bo Melton")
        parlay_board.store([r, other], SPORTS)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated = ? WHERE projection_id = ?",
                        (time.time() - parlay_board.PULL_AFTER_S - 5,
                         r["projection_id"]))
            con.commit()
        parlay_board.store([other], SPORTS)
        out = parlay_board.store([r, other], SPORTS)
        assert out["returned"] == 1 and out["opened"] == 0
        assert _board(r["projection_id"])[1] == "pre_game"
        assert [e for e, *_ in _history(r["projection_id"])] == [
            "open", "pulled", "return"]
        assert _history(r["projection_id"])[-1] == ("return", 24.5, 24.5)

    def test_a_straggler_cannot_move_the_line_back(self):
        parlay_board.store([_row(line=26.5,
                                 last_update="2099-06-01T00:00:00Z")], SPORTS)
        old = _row(line=24.5, last_update="2000-01-01T00:00:00Z")
        out = parlay_board.store([old], SPORTS)
        assert out["stragglers"] == 1
        assert _board(old["projection_id"])[0] == 26.5

    def test_a_poll_of_one_sport_leaves_the_others_alone(self):
        nhl = parlay_board.to_board_row(_feed(
            sport_key="icehockey_nhl", market="Shots On Goal",
            market_key="player_shots_on_goal", line=2.5))
        parlay_board.store([nhl], ["icehockey_nhl"])
        con = db.connect()
        with db.write_lock:               # old enough to pull, not to prune
            con.execute("UPDATE board SET updated = ?",
                        (time.time() - parlay_board.PULL_AFTER_S - 5,))
            con.commit()
        parlay_board.store([_row()], SPORTS)        # NFL only
        assert _board(nhl["projection_id"])[1] == "pre_game"

    def test_live_rows_is_the_union(self):
        a, b = _row(), _row(player="Bo Melton")
        parlay_board.store([a, b], SPORTS)
        parlay_board.store([b], SPORTS)
        got = {r["projection_id"] for r in parlay_board.live_rows()}
        assert got == {a["projection_id"], b["projection_id"]}


class TestOneLineOneTier:
    """2026-10-15: Shane Drohan's Hits Allowed 2.5 was standard at 13:14,
    goblin at 15:44 and demon at 16:44; the standard copy lived on in the
    union and the 17:00 report played it as a standard leg."""

    def test_a_standard_line_also_live_as_goblin_is_not_offered(self):
        std = _row(sport_key="baseball_mlb", player="Shane Drohan",
                   market="Hits Allowed", market_key="pitcher_hits_allowed",
                   line=2.5)
        gob = _row(sport_key="baseball_mlb", player="Shane Drohan",
                   market="Hits Allowed", market_key="pitcher_hits_allowed",
                   line=2.5, odds_type="goblin")
        parlay_board.store([std, gob], ["baseball_mlb"])
        live = {(r["projection_id"], r["tier"]) for r in parlay_board.live_rows()}
        assert live == {(gob["projection_id"], "goblin")}

    def test_the_conflict_is_the_same_line_not_the_same_ladder(self):
        std = _row(line=24.5)
        gob = _row(line=19.5, odds_type="goblin")
        parlay_board.store([std, gob], SPORTS)
        tiers = sorted(r["tier"] for r in parlay_board.live_rows())
        assert tiers == ["goblin", "standard"]

    def test_a_pulled_goblin_no_longer_blocks_the_standard(self):
        std, gob = _row(line=24.5), _row(line=24.5, odds_type="goblin")
        parlay_board.store([std, gob], SPORTS)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET status = 'removed' "
                        "WHERE projection_id = ?", (gob["projection_id"],))
            con.commit()
        assert [r["tier"] for r in parlay_board.live_rows()] == ["standard"]

    def test_another_player_at_the_same_line_does_not_block(self):
        std = _row(line=24.5)
        gob = _row(line=24.5, odds_type="goblin", player="Bo Melton")
        parlay_board.store([std, gob], SPORTS)
        assert len(parlay_board.live_rows()) == 2

    def test_boardlive_runs_the_same_rule(self):
        from pathlib import Path
        ex = (Path(__file__).resolve().parent.parent / "phx" / "board_live" /
              "lib" / "board_live" / "matching" / "board.ex").read_text(
                  encoding="utf-8")
        assert "FROM board b WHERE " + parlay_board.NOT_TIER_CONFLICT_SQL in ex


class TestOneLineOneLeg:
    def test_a_scraped_row_wins_over_the_same_parlayapi_line(self):
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO games(game_id, league, commence_time, "
                        "ingest_ts) VALUES ('g1', 'NFL', "
                        "'2099-10-18T17:00:00Z', 1.0)")
            for pid, src in (("15667516", "scrape"), ("pa:abc", "parlayapi")):
                con.execute(
                    "INSERT INTO board(projection_id, player, player_key, "
                    "league, stat, stat_key, line, tier, source, updated, "
                    "player_id, game_id) VALUES (?, 'AJ Barner', 'aj barner', "
                    "'NFL', 'Receiving Yards', 'receiving yards', 24.5, "
                    "'standard', ?, 1.0, 'p1', 'g1')", (pid, src))
            con.commit()
        outcomestore.record_many([{"game_id": "g1", "player_id": "p1",
                                   "stat_key": "receiving yards",
                                   "source": "espn", "value": 30.0}])
        outcomestore.materialize_graded()
        ids = [r[0] for r in con.execute(
            "SELECT projection_id FROM graded_legs WHERE game_id = 'g1'")]
        assert ids == ["15667516"]


class TestPlan:
    def test_no_state_is_a_full_sweep(self):
        sports, full = poll_board.plan({}, time.time())
        assert full and sports == parlay_board.DEFAULT_SPORTS

    def test_inside_the_hour_only_active_sports(self):
        now = time.time()
        sports, full = poll_board.plan(
            {"active_sports": ["americanfootball_nfl"], "last_full_ts": now - 60},
            now)
        assert not full and sports == ["americanfootball_nfl"]

    def test_an_hour_on_it_sweeps_again(self):
        now = time.time()
        _, full = poll_board.plan(
            {"active_sports": ["americanfootball_nfl"],
             "last_full_ts": now - poll_board.FULL_SWEEP_EVERY_S}, now)
        assert full


class TestTheWindowCoversTheFeedCycle:
    def test_the_pull_window_exceeds_the_longest_measured_absence(self):
        """2026-10-15: with a 30-minute window, 5,849 of 9,557 logged pulls
        re-opened after a median 50 minutes absent, max 90. A window below
        that turns the collector's ~hourly refresh into fake pulls."""
        assert parlay_board.PULL_AFTER_S >= 90 * 60

    def test_history_before_the_fix_is_flagged(self):
        assert pplinestore.RELIABLE_FROM_TS > 1792000000


class TestFallbackBooks:
    """2026-10-15: no NHL market was quoted by bet365 / draftkings / fanatics,
    so every NHL board row went unpriced; the poller now falls back to the
    books the free listing names (NHL 0 -> 1,369 matched props)."""

    class _Client:
        def prop_markets(self, sport_key):
            return [
                {"key": "player_shots_on_goal", "bookmakers": ["novig", "fliff", "underdog"]},
                {"key": "player_points", "bookmakers": ["novig", "fanduel"]},
                {"key": "player_not_a_mapped_market", "bookmakers": ["bovada"]},
            ]

    def test_books_quoting_mapped_markets_most_first_without_dfs(self):
        from batch_pickem.match import fallback_books
        got = fallback_books(self._Client(), "icehockey_nhl", "NHL",
                             exclude=["draftkings"])
        assert got[0] == "novig"
        assert "underdog" not in got and "bovada" not in got

    def test_the_daily_books_are_never_repeated(self):
        from batch_pickem.match import fallback_books
        got = fallback_books(self._Client(), "icehockey_nhl", "NHL",
                             exclude=["novig"])
        assert "novig" not in got

    def test_only_the_poller_asks_for_it(self):
        """The 17:00 report keeps its own book set; plays must not change."""
        import inspect
        from batch_pickem import daily
        from run import poll_board
        assert "run_all_parlay(fallback=True)" in inspect.getsource(poll_board)
        assert "fallback=True" not in inspect.getsource(daily)


class TestPollerWatch:
    """The poller is the board's only source; check_board waits 26h. pulse
    owns `poller_stale` on a 45-minute limit, from the run log."""

    def _run(self, ended, status="ok"):
        from shared import runlog  # noqa: F401 -- registers the runs table
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO runs(job, host, started_ts, ended_ts, "
                        "duration_s, status) VALUES ('poll_board','h',?,?,1,?)",
                        (ended - 1, ended, status))
            con.commit()

    def test_never_ran_is_not_a_finding(self):
        from run import watchdog
        assert watchdog.check_poller() is None

    def test_a_recent_poll_is_quiet(self):
        from run import watchdog
        self._run(time.time() - 600)
        assert watchdog.check_poller() is None

    def test_silence_past_the_limit_is_raised(self):
        from run import watchdog
        self._run(time.time() - watchdog.POLLER_MAX_S - 60)
        f = watchdog.check_poller()
        assert f and f["issue"] == "poller_stale"

    def test_failed_runs_do_not_count_as_alive(self):
        from run import watchdog
        self._run(time.time() - watchdog.POLLER_MAX_S - 60)
        self._run(time.time() - 60, status="failed")
        assert watchdog.check_poller()["issue"] == "poller_stale"

    def test_pulse_owns_it(self):
        from run import watchdog
        assert "poller_stale" in watchdog.FEED_ISSUES
        assert watchdog.check_poller not in watchdog.CHECKS


class TestWatchdogWatch:
    """A daily job cannot report its own missed day. On 2026-10-14 a reboot
    skipped every daily task, the watchdog included, and nothing alerted."""

    def _run(self, started, job="watchdog"):
        from shared import runlog  # noqa: F401 -- registers the runs table
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO runs(job, host, started_ts, ended_ts, "
                        "duration_s, status) VALUES (?,'h',?,?,1,'ok')",
                        (job, started, started + 1))
            con.commit()

    def test_never_ran_is_not_a_finding(self):
        from run import watchdog
        assert watchdog.check_watchdog_ran() is None

    def test_yesterdays_run_is_quiet(self):
        from run import watchdog
        self._run(time.time() - 24 * 3600)
        assert watchdog.check_watchdog_ran() is None

    def test_a_skipped_day_is_raised(self):
        from run import watchdog
        self._run(time.time() - (watchdog.WATCHDOG_MAX_H + 1) * 3600)
        f = watchdog.check_watchdog_ran()
        assert f and f["issue"] == "watchdog_missed"
        assert "logged in" in f["body"]

    def test_other_jobs_do_not_count(self):
        from run import watchdog
        self._run(time.time() - (watchdog.WATCHDOG_MAX_H + 1) * 3600)
        self._run(time.time() - 60, job="poll_board")
        assert watchdog.check_watchdog_ran()["issue"] == "watchdog_missed"

    def test_pulse_owns_it(self):
        import inspect
        from run import pulse, watchdog
        assert "watchdog_missed" in watchdog.FEED_ISSUES
        assert watchdog.check_watchdog_ran not in watchdog.CHECKS
        assert "check_watchdog_ran()" in inspect.getsource(pulse)

    def test_settlement_is_expected_daily(self):
        from run import watchdog
        assert watchdog.EXPECTED_JOBS.get("settle_espn") == 36.0


class TestBookContext:
    """Each poll stamps its own history rows with where the books stood, so
    'does PrizePicks follow the books' does not depend on line_moves, which
    held a book quote for 91 of 653 standard moves on 2026-10-15."""

    def _m(self, **kw):
        from batch_pickem.match import MatchedProp
        base = dict(league="NFL", player="AJ Barner", player_team="SEA",
                    pp_stat="Receiving Yards", market="player_reception_yds",
                    pp_line=24.5, pp_tier="standard", pp_is_discounted=False,
                    book_line=26.5, line_match=False, n_books=3,
                    fair_prob_over=0.55, fair_prob_under=0.45,
                    shift_prob_over=0.58, shift_guard=None)
        base.update(kw)
        return MatchedProp(**base)

    def _cols(self, pid):
        return db.connect().execute(
            "SELECT book_line, book_p_over FROM pp_line_history "
            "WHERE projection_id = ? ORDER BY hist_id DESC", (pid,)).fetchone()

    def test_the_poll_that_wrote_the_row_prices_it(self):
        r = _row()
        out = parlay_board.store([r], SPORTS)
        assert pplinestore.annotate(out["history_ts"], [self._m()]) == 1
        assert tuple(self._cols(r["projection_id"])) == (26.5, 0.58)

    def test_an_exact_line_uses_the_devigged_price(self):
        r = _row()
        out = parlay_board.store([r], SPORTS)
        pplinestore.annotate(out["history_ts"],
                             [self._m(book_line=24.5, line_match=True)])
        assert tuple(self._cols(r["projection_id"])) == (24.5, 0.55)

    def test_a_guarded_shift_is_no_price(self):
        r = _row()
        out = parlay_board.store([r], SPORTS)
        pplinestore.annotate(out["history_ts"],
                             [self._m(shift_guard="gap_too_wide")])
        assert tuple(self._cols(r["projection_id"])) == (26.5, None)

    def test_older_rows_are_never_rewritten(self):
        r = _row()
        out = parlay_board.store([r], SPORTS)
        assert pplinestore.annotate(out["history_ts"] + 1, [self._m()]) == 0
        assert tuple(self._cols(r["projection_id"])) == (None, None)


class TestPruneKeepsUngradedPollerRows:
    """A parlayapi row cannot be replayed from data/raw like a scraped one,
    so prune spares it until graded (up to boardstore.UNGRADED_KEEP_S)."""

    def _aged(self, pid, age_s, status="removed", game="g1"):
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated = ?, status = ?, game_id = ? "
                        "WHERE projection_id = ?",
                        (time.time() - age_s, status, game, pid))
            con.commit()

    def _left(self, pid):
        return db.connect().execute(
            "SELECT COUNT(*) FROM board WHERE projection_id = ?",
            (pid,)).fetchone()[0]

    def test_an_ungraded_removed_row_survives_two_days(self):
        from shared import boardstore
        r = _row()
        parlay_board.store([r], SPORTS)
        self._aged(r["projection_id"], 48 * 3600)
        boardstore.prune()
        assert self._left(r["projection_id"]) == 1

    def test_a_week_is_the_limit(self):
        from shared import boardstore
        r = _row()
        parlay_board.store([r], SPORTS)
        self._aged(r["projection_id"], boardstore.UNGRADED_KEEP_S + 60)
        boardstore.prune()
        assert self._left(r["projection_id"]) == 0

    def test_a_graded_row_goes_on_schedule(self):
        from shared import boardstore
        r = _row()
        parlay_board.store([r], SPORTS)
        self._aged(r["projection_id"], 48 * 3600)
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO graded_legs(projection_id, game_id, "
                        "player_id, stat_key, line, value, over_hit, is_push, "
                        "board_seen_ts, graded_ts) VALUES (?,'g1','p','s',1,2,1,0,1,1)",
                        (r["projection_id"],))
            con.commit()
        boardstore.prune()
        assert self._left(r["projection_id"]) == 0

    def test_live_or_unlinked_rows_are_not_spared(self):
        from shared import boardstore
        a, b = _row(), _row(player="Bo Melton")
        parlay_board.store([a, b], SPORTS)
        self._aged(a["projection_id"], 48 * 3600, status="pre_game")
        self._aged(b["projection_id"], 48 * 3600, game=None)
        boardstore.prune()
        assert self._left(a["projection_id"]) == 0
        assert self._left(b["projection_id"]) == 0
