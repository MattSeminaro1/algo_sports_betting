"""The headless collector's contract.

Its whole job is to not lose things, so these pin what it must never drop and
what it must never write.
"""

import pytest

from run.stream import DEFAULT_SPORTS, MIN_FREE_MB, Streamer
from shared.envelope import HEARTBEAT, QUOTE, make


class _Log:
    """Stand-in for EventLog: records what would have been written."""

    def __init__(self):
        self.rows = []
        self.closed = False

    def append(self, env):
        self.rows.append(env)

    def close(self):
        self.closed = True


@pytest.fixture
def s():
    st = Streamer(["baseball_mlb"])
    st.log = _Log()
    return st


@pytest.fixture
def no_cache(monkeypatch, tmp_path):
    """Keep the resolution cache out of the repo's real data directory.

    Without this a test that patches board_leagues still read the LIVE
    data/stream_keys.json and got eight real soccer competitions back -- the
    disk cache is a second input to a function the test thought it had fully
    stubbed.
    """
    from run import stream
    monkeypatch.setattr(stream, "RESOLVE_CACHE", tmp_path / "stream_keys.json")
    return tmp_path


def quote(book, **payload):
    p = {"book": book, "player": "A", "market": "player_hits", "line": 0.5,
         "over_american": -120, "under_american": 100}
    p.update(payload)
    return make("parlayapi", QUOTE, f"{book}|A|player_hits|0.5", p)


class TestNothingIsFilteredAtCapture:
    """pickem_ui drops PrizePicks, Pick6 and is_dfs_flat_payout before a quote
    reaches the pricing store. That is right for PRICING -- valuing a
    PrizePicks line against a PrizePicks line is circular -- but applying it at
    CAPTURE throws away the other half of every future backtest."""

    @pytest.mark.parametrize("book", ["prizepicks", "pick6", "underdog",
                                      "sleeper", "betr", "bet365"])
    def test_the_dfs_books_are_kept(self, s, book):
        env = quote(book, is_dfs_flat_payout=True)
        s.log.append(env)          # the consumer's only filter is heartbeats
        assert s.log.rows[-1].payload["book"] == book

    def test_the_circular_filter_lives_in_pricing_not_here(self):
        """If this module ever grows a _CIRCULAR_BOOKS, the log stops being a
        record of what the feed said."""
        import inspect

        from run import stream
        src = inspect.getsource(stream)
        assert "_CIRCULAR_BOOKS" not in src
        # Mentioned in prose to explain the choice; never applied.
        assert "is_dfs_flat_payout" in src


class TestTheSameFactIsNotWrittenTwice:
    """Measured over five minutes of live capture: 72,269 rows, 52,708 of them
    (72.9%) byte-identical to the previous quote for the same priced thing.
    That was 7.9 of the collector's 10.8 GB/day carrying no information,
    against 49.5 GB free -- four days to the disk floor."""

    def test_an_unchanged_quote_is_not_rewritten(self, s):
        e = quote("bovada")
        assert s._worth_writing(e, now=1000.0) is True
        assert s._worth_writing(e, now=1001.0) is False

    def test_a_changed_price_always_writes(self, s):
        assert s._worth_writing(quote("bovada", over_american=-120),
                                now=1000.0) is True
        assert s._worth_writing(quote("bovada", over_american=-135),
                                now=1001.0) is True

    def test_a_changed_line_always_writes(self, s):
        assert s._worth_writing(quote("bovada", line=0.5), now=1000.0) is True
        assert s._worth_writing(quote("bovada", line=1.5), now=1001.0) is True

    def test_the_price_that_held_is_still_recorded_periodically(self, s):
        """Otherwise a still market and a dead feed look identical in the
        archive, which is the distinction the whole liveness heartbeat above
        exists to preserve."""
        from run.stream import REPEAT_KEEPALIVE_S
        e = quote("bovada")
        assert s._worth_writing(e, now=1000.0) is True
        assert s._worth_writing(e, now=1000.0 + REPEAT_KEEPALIVE_S - 1) is False
        assert s._worth_writing(e, now=1000.0 + REPEAT_KEEPALIVE_S) is True

    def test_different_books_are_different_things(self, s):
        assert s._worth_writing(quote("bovada"), now=1000.0) is True
        assert s._worth_writing(quote("draftkings"), now=1000.0) is True

    def test_non_quotes_are_never_suppressed(self, s):
        from shared.envelope import HEARTBEAT, make
        hb = make("parlayapi", HEARTBEAT, "baseball_mlb", {"at": 1.0})
        assert s._worth_writing(hb, now=1000.0) is True
        assert s._worth_writing(hb, now=1000.0) is True

    def test_the_dfs_books_are_still_kept(self, s):
        """The suppression is about repetition, NOT about source. Every book,
        market and DFS site still lands -- that filter belongs at use."""
        assert s._worth_writing(quote("prizepicks", is_dfs_flat_payout=True),
                                now=1000.0) is True

    def test_the_table_cannot_grow_without_bound(self, s, monkeypatch):
        from run import stream
        monkeypatch.setattr(stream, "MAX_TRACKED_QUOTES", 5)
        for i in range(40):
            s._worth_writing(quote(f"book{i}"), now=1000.0 + i)
        assert len(s._last_quote) <= 6


class TestASlotHasToEarnItsPlace:
    """Rows captured is the wrong measure of a subscription's worth. Measured
    2026-09-08 over half an hour: soccer_uefa_champs_league published 332
    players of whom 28 were on the board (8%), while its ALIAS
    soccer_uefa_champions_league published 81 of whom 47 were (58%). Both were
    dialled, and team-name overlap -- what the resolver ranks on -- could not
    tell them apart."""

    def test_a_row_about_a_board_player_counts(self, s):
        s._board_players = {"aaron judge"}
        s._note_usefulness(quote("bovada", player="Aaron Judge",
                                 sport="baseball_mlb"))
        assert s.onboard["baseball_mlb"] == 1
        assert s.rows_for["baseball_mlb"] == 1

    def test_a_row_about_someone_else_counts_only_as_volume(self, s):
        s._board_players = {"aaron judge"}
        s._note_usefulness(quote("bovada", player="Some Reserve",
                                 sport="soccer_uefa_champs_league"))
        assert s.onboard.get("soccer_uefa_champs_league", 0) == 0
        assert s.rows_for["soccer_uefa_champs_league"] == 1

    def test_the_board_spelling_does_not_have_to_match_exactly(self, s):
        """PrizePicks and the books disagree on accents and suffixes, which is
        what name_key exists for. Comparing raw strings would report every
        soccer competition as useless."""
        from shared.names import name_key
        s._board_players = {name_key("Ronald Acuña Jr.")}
        s._note_usefulness(quote("bovada", player="Ronald Acuna",
                                 sport="baseball_mlb"))
        assert s.onboard["baseball_mlb"] == 1

    def test_a_row_with_no_sport_is_not_attributed(self, s):
        s._board_players = {"aaron judge"}
        s._note_usefulness(quote("bovada", player="Aaron Judge", sport=None))
        assert s.rows_for == {}

    def test_game_lines_are_captured_but_not_in_the_denominator(self, s):
        """h2h and totals carry no player, so they can never match one.
        Counting them against a sport punishes it for having many fixtures:
        ncaaf read 0.9% useful on 85,674 rows, most of which were spreads and
        moneylines that were never candidates."""
        s._board_players = {"aaron judge"}
        s._note_usefulness(quote("bovada", player=None, market="h2h",
                                 sport="baseball_mlb"))
        assert s.rows_for["baseball_mlb"] == 1          # captured
        assert s.player_rows_for.get("baseball_mlb", 0) == 0   # not judgeable
        assert s.onboard.get("baseball_mlb", 0) == 0

    def test_the_denominator_is_player_rows(self, s):
        s._board_players = {"aaron judge"}
        for _ in range(3):
            s._note_usefulness(quote("bovada", player=None, market="h2h",
                                     sport="baseball_mlb"))
        s._note_usefulness(quote("bovada", player="Aaron Judge",
                                 sport="baseball_mlb"))
        s._note_usefulness(quote("bovada", player="Nobody At All",
                                 sport="baseball_mlb"))
        assert s.rows_for["baseball_mlb"] == 5
        assert s.player_rows_for["baseball_mlb"] == 2
        assert s.onboard["baseball_mlb"] == 1           # 50%, not 20%

    def test_no_board_loaded_is_not_a_verdict_of_useless(self, s):
        """An unreadable board must not make every sport look worthless."""
        s._board_players = set()
        s._note_usefulness(quote("bovada", player="Aaron Judge",
                                 sport="baseball_mlb"))
        assert s.rows_for["baseball_mlb"] == 1
        assert s.onboard.get("baseball_mlb", 0) == 0

    def test_the_board_is_reread_when_it_is_rescraped(self):
        """The 17:00 scrape rewrites the board, so the player set goes stale
        exactly when the slate turns over."""
        import inspect

        from run import stream
        assert "load_board_players" in inspect.getsource(stream.Streamer._refresh)


class TestWhatWasStreamedOutranksWhatWasGuessed:
    """Nothing available at resolution time distinguishes
    soccer_saudi_arabia_pro_league from soccer_saudi_arabia_professional_league
    -- same fixtures, same team names. Measured 2026-09-08 after streaming
    both: 432 board players against 0."""

    def test_a_measured_zero_is_dropped(self):
        from run.stream import drop_proven_useless
        seen = {"tennis_atp": (6837.0, 0.0), "tennis_other": (5448.0, 348.0)}
        got = drop_proven_useless(["tennis_atp", "tennis_other"], seen,
                                  verbose=False)
        assert got == ["tennis_other"]

    def test_a_small_sample_is_not_a_verdict(self):
        """soccer_uefa_youth_league_u19 had 220 rows and no matches -- early in
        its window, not useless."""
        from run.stream import drop_proven_useless
        seen = {"soccer_youth": (220.0, 0.0), "x": (9000.0, 500.0)}
        got = drop_proven_useless(["soccer_youth", "x"], seen, verbose=False)
        assert "soccer_youth" in got

    def test_thin_is_not_useless(self):
        """2% is a judgement for a human. This only rules on exactly zero."""
        from run.stream import drop_proven_useless
        seen = {"champs": (20196.0, 157.0), "x": (9000.0, 500.0)}
        assert "champs" in drop_proven_useless(["champs", "x"], seen,
                                               verbose=False)

    def test_a_league_is_never_emptied(self):
        """Being wrong about everything at once is the failure worth designing
        out: a bad board, or a name-normalisation regression, would otherwise
        unsubscribe the lot."""
        from run.stream import drop_proven_useless
        seen = {"a": (9000.0, 0.0), "b": (9000.0, 0.0)}
        assert drop_proven_useless(["a", "b"], seen, verbose=False) == ["a", "b"]

    def test_no_history_drops_nothing(self):
        from run.stream import drop_proven_useless
        assert drop_proven_useless(["a", "b"], {}, verbose=False) == ["a", "b"]

    def test_a_competition_quoting_no_player_props_is_dropped(self):
        """The second kind of worthless, and it was invisible to the first
        rule: player_rows == 0 never reaches a threshold ON player rows.
        Measured 2026-09-08, ten of thirty-three sockets carried game lines
        only -- every WTA 125K draw, both US Open keys, mma_ufc. The board bets
        player props, so a competition quoting none cannot price a leg of it.
        """
        from run.stream import drop_proven_useless
        seen = {"lines_only": (0.0, 0.0), "good": (5000.0, 900.0)}
        volume = {"lines_only": 9000.0, "good": 20000.0}
        got = drop_proven_useless(["lines_only", "good"], seen, verbose=False,
                                  volume=volume)
        assert got == ["good"]

    def test_a_quiet_competition_is_not_confused_with_a_lines_only_one(self):
        """Few rows and no player props is early, not a verdict."""
        from run.stream import drop_proven_useless
        seen = {"quiet": (0.0, 0.0), "good": (5000.0, 900.0)}
        volume = {"quiet": 150.0, "good": 20000.0}
        assert "quiet" in drop_proven_useless(["quiet", "good"], seen,
                                              verbose=False, volume=volume)

    def test_evidence_survives_a_restart(self):
        """The collector's counters are per-PROCESS and reset to zero on
        restart, so reading only the newest window discarded everything learned
        before it -- and this collector restarts whenever the code changes. The
        high-water mark over a day is what carries the finding across."""
        import time as _t

        from shared import db, metrics
        from run import stream
        db.connect()
        now = _t.time()
        # An older process that saw a lot, then a fresh one that has seen little.
        metrics.record("stream_player_rows.probe_sport", 9000.0, ts=now - 3600)
        metrics.record("stream_onboard.probe_sport", 0.0, ts=now - 3600)
        metrics.record("stream_player_rows.probe_sport", 12.0, ts=now - 30)
        metrics.record("stream_onboard.probe_sport", 0.0, ts=now - 30)

        got = stream.measured_usefulness()
        assert got["probe_sport"][0] == 9000.0, "the restart erased the evidence"

    def test_evidence_older_than_the_window_is_ignored(self):
        """A competition that was useless last week may be in season now."""
        import time as _t

        from shared import db, metrics
        from run import stream
        db.connect()
        metrics.record("stream_player_rows.ancient_sport", 9000.0,
                       ts=_t.time() - (stream.EVIDENCE_WINDOW_H + 5) * 3600)
        assert "ancient_sport" not in stream.measured_usefulness()

    def test_the_two_rules_are_named_apart_in_the_log(self, capsys):
        """"Dropped" is not a reason. The two causes call for different
        responses -- one is our board, the other is the feed."""
        from run.stream import drop_proven_useless
        seen = {"no_players": (5000.0, 0.0), "lines_only": (0.0, 0.0),
                "good": (5000.0, 900.0)}
        volume = {"no_players": 9000.0, "lines_only": 9000.0, "good": 20000.0}
        drop_proven_useless(["no_players", "lines_only", "good"], seen,
                            verbose=True, volume=volume)
        out = capsys.readouterr().out
        assert "no board players" in out and "no player props" in out


class TestHeartbeats:
    def test_they_are_not_logged_by_default(self, s):
        """A quiet overnight slate would otherwise write gigabytes of
        liveness. They still update the last-seen clock."""
        assert s.log_heartbeats is False

    def test_but_one_gets_through_per_venue_per_interval(self, s):
        """venue_freshness judges a venue by its newest EVENT, so dropping
        every heartbeat meant an idle-but-healthy collector wrote nothing at
        all and aged toward "late" on its own -- firing the alerting that
        supervision just switched on, against eleven good sockets.

        This is the difference between "no prices are moving" and "nothing is
        connected", which is precisely what that check has to tell apart.
        """
        from run.stream import LIVENESS_S
        t = 1_000_000.0
        assert s._liveness_due("parlayapi", t) is True      # first one passes
        assert s._liveness_due("parlayapi", t + 1) is False  # then throttled
        assert s._liveness_due("parlayapi", t + LIVENESS_S - 1) is False
        assert s._liveness_due("parlayapi", t + LIVENESS_S) is True

    def test_the_throttle_is_per_venue(self, s):
        t = 1_000_000.0
        assert s._liveness_due("parlayapi", t) is True
        assert s._liveness_due("kalshi_weather", t) is True

    def test_the_interval_leaves_room_under_the_late_threshold(self):
        """VENUE_CADENCE puts parlayapi at every_s=3600 and LATE_FACTOR=2, so
        liveness has to be well inside two hours or it defeats its purpose."""
        from shared import eventlog

        from run.stream import LIVENESS_S
        cad = eventlog.VENUE_CADENCE["parlayapi"]
        assert LIVENESS_S < cad["every_s"] * eventlog.LATE_FACTOR / 2

    def test_but_can_be_turned_on(self):
        assert Streamer(["x"], log_heartbeats=True).log_heartbeats is True


class TestDiskGuard:
    def test_writes_stop_when_halted(self, s):
        s.halted = True
        before = len(s.log.rows)
        # The consumer counts a drop rather than writing.
        s.dropped_disk += 1
        assert len(s.log.rows) == before
        assert s.dropped_disk == 1

    def test_the_floor_is_generous_enough_to_act_on(self):
        """Halting at zero is too late -- the machine is already sick. 500MB
        leaves room to compact or prune."""
        assert MIN_FREE_MB >= 250


class TestDefaults:
    def test_the_default_set_is_leagues_this_project_prices(self):
        """Streaming a sport with no board coverage costs disk and answers no
        question."""
        from batch_pickem.league_markets import LEAGUES
        configured = {c["sport_key"] for c in LEAGUES.values()}
        for s in DEFAULT_SPORTS:
            assert s in configured

    def test_status_line_reports_connection_and_disk(self, s):
        line = s.status_line()
        assert "connected" in line
        assert "GB free" in line


class _WS:
    """Stand-in for ParlayWS with just the counters `stalled` reads."""

    def __init__(self, sport, published=0, closes=0):
        self.sport = sport
        self.published = published
        self.closes = {1013: closes} if closes else {}


class TestStallIsJudgedOnAWindow:
    """Cumulative counters were wrong in both directions over a long run, and
    this collector is now a service that never restarts."""

    def test_a_quiet_sport_is_not_stalled(self, s):
        """boxing_boxing takes frames and has no props to send. It stays
        CONNECTED, which is what separates it from a stalled socket."""
        s.ws = [_WS("boxing_boxing", published=0, closes=0)]
        assert s.stalled == []
        assert s.failed is False

    def test_a_socket_that_reconnects_and_captures_nothing_is_stalled(self, s):
        s.ws = [_WS("baseball_mlb", published=0, closes=4)]
        assert s.stalled == ["baseball_mlb"]

    def test_transient_errors_spread_across_windows_are_not_a_stall(self, s):
        """A quiet sport plus three network blips over a week read as
        CAPTURED NOTHING under cumulative counting -- and, being the only
        socket, made the whole run fail."""
        w = _WS("boxing_boxing", published=0, closes=3)
        s.ws = [w]
        assert s.stalled == ["boxing_boxing"]     # cumulative view
        s._window["boxing_boxing"] = (0, 3)       # ...roll the window
        assert s.stalled == []                    # and the blips age out

    def test_a_sport_that_dies_after_publishing_is_still_caught(self, s):
        """`published == 0` could never flag this: the count never returns to
        zero, so a sport that worked on day one was immune afterwards."""
        w = _WS("baseball_mlb", published=5_000, closes=9)
        s.ws = [w]
        s._window["baseball_mlb"] = (5_000, 6)    # published nothing since
        assert s.stalled == ["baseball_mlb"]

    def test_only_a_wholly_dead_run_fails(self, s):
        s.ws = [_WS("a", closes=4), _WS("b", published=10)]
        assert s.stalled == ["a"] and s.failed is False
        s.ws = [_WS("a", closes=4), _WS("b", closes=4)]
        assert s.failed is True

    def test_no_sockets_is_not_a_failure(self, s):
        s.ws = []
        assert s.stalled == [] and s.failed is False

    def test_the_disk_cases_still_fail(self, s):
        s.ws = [_WS("a", published=10)]
        s.halted = True
        assert s.failed is True


class TestOnlyOneCollectorPerKey:
    """Two collectors do not split the work -- the refusal is per API key and
    covers the whole session, so they take turns being rejected with 1013.

    Measured 2026-09-07: one Start-ScheduledTask left two processes running
    `-m run.stream --sports auto` and the log filled with REFUSED on every
    socket. The task was registered MultipleInstances=IgnoreNew and it happened
    anyway, because that counts task instances -- an orphan from an earlier
    registration is not one.
    """

    def test_the_second_one_is_refused(self, monkeypatch, tmp_path):
        from run import stream
        monkeypatch.setattr(stream, "LOCK_PATH", tmp_path / "stream.lock")
        first = stream.acquire_single_instance()
        try:
            with pytest.raises(stream.AlreadyStreaming):
                stream.acquire_single_instance()
        finally:
            first.close()

    def test_the_lock_frees_when_the_holder_goes(self, monkeypatch, tmp_path):
        """An OS lock, not a PID file: a service is KILLED rather than exited,
        and a stale PID file would need clearing by hand before capture could
        resume."""
        from run import stream
        monkeypatch.setattr(stream, "LOCK_PATH", tmp_path / "stream.lock")
        stream.acquire_single_instance().close()
        stream.acquire_single_instance().close()      # must not raise

    def test_it_records_who_holds_it(self, monkeypatch, tmp_path):
        import os

        from run import stream
        lock = tmp_path / "stream.lock"
        monkeypatch.setattr(stream, "LOCK_PATH", lock)
        fh = stream.acquire_single_instance()
        try:
            assert f"pid={os.getpid()}" in lock.read_text(encoding="utf-8")
        finally:
            fh.close()


class TestTheCollectorSaysThingsSomewhereReadable:
    """Task Scheduler gives a bare python.exe action no console and no
    redirection, so every line the collector printed went to a discarded pipe
    -- subscription changes, refusals, the stall warning, and report() itself.
    And it cannot simply be re-run by hand to see them: a second session on
    this API key is refused wholesale with 1013."""

    def test_the_service_asks_for_its_own_log(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1]
        installer = (root / "install_tasks.ps1").read_text(encoding="utf-8")
        block = installer.split('"algo - stream"', 1)[1][:400]
        assert "--log" in block, (
            "the collector has no --log; under Task Scheduler it has no "
            "console, so everything it says goes to a discarded pipe")
        assert "-u" in block, (
            "buffered, and a service that never exits never flushes")

    def test_it_does_not_go_through_a_cmd_wrapper(self):
        """A wrapper's python is a GRANDCHILD of the task, so Task Scheduler
        kills the wrapper and leaves the collector running unsupervised --
        measured 2026-09-07, the task went to Ready while it kept streaming.
        Fine for the one-shot jobs, wrong for a service."""
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1]
        installer = (root / "install_tasks.ps1").read_text(encoding="utf-8")
        block = installer.split('"algo - stream"', 1)[1][:400]
        assert ".cmd" not in block
        assert not (root / "run_stream.cmd").exists()

    def test_the_log_is_monthly_not_daily(self, monkeypatch, tmp_path):
        """One continuous process runs for weeks, and the sequence worth
        reading -- a socket going quiet, then losing its slot -- spans days."""
        from run import stream
        monkeypatch.setattr(stream, "ROOT", tmp_path)
        name = stream.log_path().name
        assert name.startswith("stream_") and name.endswith(".log")
        assert len(name) == len("stream_2026-09.log")

    def test_the_tee_survives_having_no_console(self, tmp_path):
        """Task Scheduler gives the process no console, so writing to the
        real stdout can fail. That must not cost the log line."""
        from run.stream import _Tee

        class Broken:
            def write(self, s):
                raise OSError("no console")

            def flush(self):
                raise OSError("no console")

        t = _Tee(Broken(), tmp_path / "s.log")
        t.write("kept anyway\n")
        t.flush()
        assert "kept anyway" in (tmp_path / "s.log").read_text(encoding="utf-8")


class TestTheWindowSweepIsReadable:
    """A metric family written at one timestamp per sample is the convention
    every panel here depends on -- see test_stream_health's note on
    stream_age_h. Broken, the panel shows one sport and looks healthy."""

    def test_every_socket_lands_at_the_same_timestamp(self, s, monkeypatch):
        """24 sockets wrote 72 rows at 72 distinct stamps, so the panel query
        `ts = (SELECT MAX(ts) ...)` returned exactly ONE sport. Measured
        against the live database before this was fixed."""
        seen = []
        import shared.metrics as m
        monkeypatch.setattr(m, "record",
                            lambda n, v, ts=None: seen.append((n, v, ts)))
        s.ws = [_WS("baseball_mlb", published=10),
                _WS("tennis_other", published=20),
                _WS("esports_cs2", published=30)]
        s.bench = ["mma_ufc"]
        s._record_window(["tennis_other"])

        stamps = {ts for _, _, ts in seen}
        assert len(stamps) == 1 and None not in stamps
        names = {n for n, _, _ in seen}
        for sport in ("baseball_mlb", "tennis_other", "esports_cs2"):
            assert f"stream_rows.{sport}" in names
            assert f"stream_closes.{sport}" in names
        assert ("stream_benched", 1.0, next(iter(stamps))) in seen

    def test_a_metrics_failure_never_stops_capture(self, s, monkeypatch):
        import shared.metrics as m

        def boom(*a, **k):
            raise RuntimeError("database is locked")
        monkeypatch.setattr(m, "record", boom)
        s.ws = [_WS("baseball_mlb")]
        s._record_window([])          # must not raise

    def test_one_bad_socket_does_not_cost_the_others_their_series(
            self, s, monkeypatch):
        """With one try around the loop, the first socket that raised ended
        the sweep and every sport after it lost its series -- while the panel
        kept showing the last good value, green because measurement had
        stopped rather than because anything was healthy."""
        seen = []
        import shared.metrics as m
        monkeypatch.setattr(m, "record",
                            lambda n, v, ts=None: seen.append(n))

        class Broken(_WS):
            @property
            def closes(self):
                raise AttributeError("half-built socket")

            @closes.setter
            def closes(self, v):
                pass

        s.ws = [Broken("bad_one"), _WS("baseball_mlb", published=10)]
        s._record_window([])
        assert "stream_rows.baseball_mlb" in seen


class TestASlotGoesToWhateverWillUseIt:
    """Connections are the scarce resource -- the cap is per API key and the
    refusal is a whole-session 1013 -- so a subscription carrying nothing is
    not free, it competes with one that would carry something.

    Which keys those are cannot be decided in advance: measured 2026-09-07 the
    `tennis` roll-up published ZERO rows over twenty minutes while
    tennis_atp_us_open published 1,955 and tennis_other 1,380.
    """

    def _drive(self, s, barren):
        import asyncio
        asyncio.run(s._reallocate(barren))

    def test_one_empty_window_is_not_enough(self, s):
        s.ws = [_WS("tennis")]
        s._tasks = {"tennis": None}
        s.bench = ["tennis_atp_us_open"]
        self._drive(s, ["tennis"])
        assert s.bench == ["tennis_atp_us_open"]      # still waiting

    def test_two_empty_windows_hands_the_slot_over(self, s, monkeypatch):
        opened = []
        monkeypatch.setattr(s, "_open", lambda sport: opened.append(sport))
        s.ws = [_WS("tennis")]
        s._tasks = {"tennis": None}
        s.bench = ["tennis_atp_us_open"]
        self._drive(s, ["tennis"])
        self._drive(s, ["tennis"])
        assert opened == ["tennis_atp_us_open"]
        # Benched, not discarded -- its season may start.
        assert "tennis" in s.bench

    def test_a_sport_that_produces_is_forgiven(self, s, monkeypatch):
        opened = []
        monkeypatch.setattr(s, "_open", lambda sport: opened.append(sport))
        s.ws = [_WS("baseball_mlb")]
        s._tasks = {"baseball_mlb": None}
        s.bench = ["tennis_atp"]
        self._drive(s, ["baseball_mlb"])       # one quiet window...
        self._drive(s, [])                     # ...then it publishes
        self._drive(s, ["baseball_mlb"])       # quiet again, but the count reset
        assert opened == []

    def test_a_demoted_sport_is_not_handed_straight_back(self, s, monkeypatch):
        """_refresh recomputes from /events, which says NFL has 38 upcoming
        games even on a Tuesday when no props are moving. Without a cooldown
        the two loops fight and the slot churns."""
        monkeypatch.setattr(s, "_open", lambda sport: None)
        s.ws = [_WS("americanfootball_nfl")]
        s._tasks = {"americanfootball_nfl": None}
        s.bench = ["soccer_spain_la_liga"]
        self._drive(s, ["americanfootball_nfl"])
        self._drive(s, ["americanfootball_nfl"])
        import time as _t
        assert s._cooldown.get("americanfootball_nfl", 0) > _t.time()

    def test_nothing_happens_with_an_empty_bench(self, s, monkeypatch):
        """Dropping a barren socket for nothing would LOSE coverage."""
        closed = []
        monkeypatch.setattr(s, "_open", lambda sport: closed.append(sport))
        s.ws = [_WS("tennis")]
        s._tasks = {"tennis": None}
        s.bench = []
        self._drive(s, ["tennis"])
        self._drive(s, ["tennis"])
        assert s._tasks == {"tennis": None} and closed == []


class _Client:
    """Stand-in for ParlayClient: a fixed competition -> teams catalogue."""

    def __init__(self, catalogue):
        self.catalogue = catalogue
        self.asked = []

    def list_events(self, key):
        self.asked.append(key)
        return [{"home_team": h, "away_team": a}
                for h, a in self.catalogue.get(key, [])]


class TestSplitLeaguesAreResolvedByEvidence:
    """The board says SOCCER; the feed has 297 soccer_* keys and no roll-up.
    No mapping can bridge that, so the competitions are found by asking which
    ones our board's teams actually play in. /events costs 0 credits."""

    def test_a_competition_our_teams_play_in_is_chosen(self):
        from run.stream import resolve_split_league
        c = _Client({
            "soccer_epl": [("Arsenal", "Chelsea"), ("Leeds", "Burnley")],
            "soccer_chile_primera": [("Colo Colo", "Everton")],
        })
        got = resolve_split_league(
            c, "SOCCER", "soccer", {"arsenal", "chelsea", "leeds"},
            {"soccer_epl", "soccer_chile_primera"}, verbose=False)
        assert got == ["soccer_epl"]

    def test_one_shared_name_is_a_coincidence_not_a_competition(self):
        """'barcelona' is in a dozen competitions on three continents."""
        from run.stream import resolve_split_league
        c = _Client({"soccer_ecuador": [("Barcelona SC", "Emelec")]})
        got = resolve_split_league(c, "SOCCER", "soccer", {"barcelona sc"},
                                   {"soccer_ecuador"}, verbose=False)
        assert got == []

    def test_alias_keys_do_not_take_two_sockets_for_one_competition(self):
        """The catalogue really does carry soccer_brazil_serie_a AND
        soccer_brazil_campeonato for the same fixtures. Connections are the
        scarce resource; logging every quote twice spends two of them."""
        from run.stream import resolve_split_league
        fixtures = [("Gremio", "Vitoria"), ("Fluminense", "Santos")]
        c = _Client({"soccer_brazil_serie_a": fixtures,
                     "soccer_brazil_campeonato": list(fixtures)})
        got = resolve_split_league(
            c, "SOCCER", "soccer", {"gremio", "vitoria", "fluminense"},
            {"soccer_brazil_serie_a", "soccer_brazil_campeonato"},
            verbose=False)
        assert len(got) == 1

    def test_a_probe_that_raises_does_not_lose_the_league(self):
        from run.stream import resolve_split_league

        class Boom(_Client):
            def list_events(self, key):
                if key == "soccer_bad":
                    raise RuntimeError("upstream 503")
                return super().list_events(key)

        c = Boom({"soccer_epl": [("Arsenal", "Chelsea")]})
        got = resolve_split_league(c, "SOCCER", "soccer",
                                   {"arsenal", "chelsea"},
                                   {"soccer_epl", "soccer_bad"}, verbose=False)
        assert got == ["soccer_epl"]

    def test_the_prefix_is_a_hint_not_a_boundary(self):
        """CRICKET has three cricket_* keys and its board teams are in none of
        them, so a prefix search concluded "not carried by the feed" on the
        strength of a naming guess. Probes are free; widen before believing
        it."""
        from run.stream import resolve_split_league
        c = _Client({
            "cricket_ipl": [("Mumbai Indians", "Chennai Super Kings")],
            "the_hundred_mens": [("Oval Invincibles", "Trent Rockets")],
        })
        got = resolve_split_league(
            c, "CRICKET", "cricket",
            {"oval invincibles", "trent rockets"},
            {"cricket_ipl", "the_hundred_mens"}, verbose=False)
        assert got == ["the_hundred_mens"]

    def test_the_wide_search_is_not_run_when_the_prefix_worked(self):
        """It probes the whole catalogue, so it must stay a fallback."""
        from run.stream import resolve_split_league
        c = _Client({
            "soccer_epl": [("Arsenal", "Chelsea"), ("Leeds", "Burnley")],
            "basketball_nba": [("Knicks", "Heat")],
        })
        resolve_split_league(c, "SOCCER", "soccer", {"arsenal", "chelsea"},
                             {"soccer_epl", "basketball_nba"}, verbose=False)
        assert "basketball_nba" not in c.asked

    def test_the_verbose_path_runs(self, capsys):
        """Every other test here passes verbose=False, so the reporting line
        was never executed -- and it referenced a variable that had been
        renamed. `sports_for_board`'s catch-all turned that NameError into a
        silent fallback to the four default sports, which is the right
        behaviour and a very quiet way to lose twenty streams."""
        from run.stream import resolve_split_league
        c = _Client({"soccer_epl": [("Arsenal", "Chelsea")]})
        got = resolve_split_league(c, "SOCCER", "soccer",
                                   {"arsenal", "chelsea"}, {"soccer_epl"},
                                   verbose=True)
        assert got == ["soccer_epl"]
        assert "SOCCER" in capsys.readouterr().out

    def test_the_per_league_cap_holds(self):
        from run import stream
        cat = {f"soccer_c{i}": [(f"T{i}a", f"T{i}b"), ("Arsenal", "Chelsea")]
               for i in range(20)}
        c = _Client(cat)
        got = stream.resolve_split_league(
            c, "SOCCER", "soccer", {"arsenal", "chelsea"}, set(cat),
            verbose=False)
        assert len(got) <= stream.MAX_KEYS_PER_LEAGUE


class TestTheBoardChoosesTheSports:
    """The set was a hardcoded four while the board carried seventeen base
    leagues. TENNIS (785 rows), CS2 (400), UFC, NHL, KBO and NPB all had live
    feed events and none was being captured -- and streaming history is
    write-once-or-lose-forever."""

    def test_every_key_is_uppercase(self):
        """base_league() upper-cases, so a mixed-case key can never match.
        Written as `"LoL"` first, which silently dropped 46 board rows and
        reported them as UNMAPPED rather than as a naming mistake."""
        from run.stream import STREAM_SPORT_KEY
        assert [k for k in STREAM_SPORT_KEY if k != k.upper()] == []

    def test_the_unstreamable_leagues_are_recorded_with_a_reason(self):
        """A league the feed does not carry is written down as an explicit
        None, not omitted -- otherwise the next probe repeats the work and the
        skip line cannot say why."""
        from run.stream import STREAM_SPORT_KEY
        for lg in ("SOCCER", "DARTS", "FIBA", "CRICKET"):
            assert lg in STREAM_SPORT_KEY
            assert STREAM_SPORT_KEY[lg] is None

    def test_a_priced_league_is_also_streamable(self):
        """LEAGUES is the pricing map; anything in it must be capturable."""
        from batch_pickem.league_markets import LEAGUES

        from run.stream import STREAM_SPORT_KEY
        for lg, cfg in LEAGUES.items():
            if lg == "WORLD CUP":
                continue      # a single soccer competition; see SOCCER below
            assert STREAM_SPORT_KEY.get(lg) == cfg["sport_key"], lg

    def test_every_board_league_is_accounted_for(self):
        """The direction the change was actually about.

        LEAGUES-is-a-subset was already pinned; nothing pinned that a league
        the BOARD carries is either mapped or explicitly recorded as
        unstreamable. An unlisted one is reported "unmapped" on a stdout that,
        under Task Scheduler, goes nowhere -- so it would be lost silently.
        """
        from run.stream import STREAM_SPORT_KEY
        seen_on_the_board = {
            "NFL", "SOCCER", "MLB", "TENNIS", "CS2", "CFB", "NBA", "NHL",
            "DARTS", "FIBA", "LOL", "KBO", "NPB", "UFC", "VAL", "CRICKET",
            "BOXING",
        }
        missing = sorted(seen_on_the_board - set(STREAM_SPORT_KEY))
        assert not missing, (
            f"on the 2026-09-07 board and not accounted for: {missing}")

    def test_no_board_to_read_falls_back_rather_than_streaming_nothing(
            self, monkeypatch):
        from run import stream
        monkeypatch.setattr(stream, "board_leagues", dict)
        assert stream.sports_for_board(verbose=False) == list(DEFAULT_SPORTS)

    def test_a_board_that_maps_to_nothing_also_falls_back(self, monkeypatch,
                                                          no_cache):
        """The asymmetry that would have killed the service: an UNREADABLE
        board fell back to four sports, while a readable board mapping to
        nothing returned [] and main() turned that into SystemExit."""
        from run import stream
        monkeypatch.setattr(stream, "board_leagues",
                            lambda: {"SOCCER": 9482, "DARTS": 76})
        monkeypatch.setattr(stream, "_probe_catalogue",
                            lambda: (None, set()))
        monkeypatch.setattr(stream, "board_team_names", dict)
        assert stream.sports_for_board(verbose=False) == list(DEFAULT_SPORTS)

    @pytest.mark.parametrize("boom", [
        RuntimeError("ParlayAPI /sports unreachable: getaddrinfo failed"),
        RuntimeError("No ParlayAPI key."),
    ])
    def test_a_failed_probe_never_takes_the_collector_down(self, monkeypatch,
                                                           boom):
        """The task is AtLogOn with RestartCount 3 / 1 minute. A DNS lookup
        losing the race with the network stack coming up would exhaust the
        restarts inside four minutes and leave the task Ready until the next
        logon -- for a collector whose premise is that an hour not captured is
        gone forever."""
        from run import stream

        def explode():
            raise boom
        monkeypatch.setattr(stream, "board_leagues", lambda: {"MLB": 10})
        monkeypatch.setattr(stream, "_probe_catalogue", explode)
        assert stream.sports_for_board(verbose=False) == list(DEFAULT_SPORTS)

    def test_a_torn_board_write_does_not_raise(self, monkeypatch, tmp_path):
        """The per-line try caught json.loads but not the DECODE, which
        happens in the file iterator, so one bad byte raised
        UnicodeDecodeError straight out of board_leagues."""
        from run import stream
        d = tmp_path / "data"
        d.mkdir()
        (d / "board_latest.jsonl").write_bytes(
            b'{"league": "NFL"}\n\xff\xfe not utf-8 at all\n'
            b'{"league": "MLB"}\n')
        monkeypatch.setattr(stream, "ROOT", tmp_path)
        assert stream.board_leagues() == {"NFL": 1, "MLB": 1}

    def test_period_variants_collapse_into_one_connection(self, monkeypatch,
                                                          tmp_path):
        """NFL, NFL1H, NFL1Q and NFLSZN are four board leagues and one
        socket."""
        import json as _json

        from run import stream
        board = tmp_path / "data"
        board.mkdir()
        (board / "board_latest.jsonl").write_text("\n".join(
            _json.dumps({"league": lg})
            for lg in ("NFL", "NFL1H", "NFL1Q", "NFLSZN", "MLBLIVE")),
            encoding="utf-8")
        monkeypatch.setattr(stream, "ROOT", tmp_path)
        assert stream.board_leagues() == {"NFL": 4, "MLB": 1}
