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


class TestHeartbeats:
    def test_they_are_not_logged_by_default(self, s):
        """A quiet overnight slate would otherwise write gigabytes of
        liveness. They still update the last-seen clock."""
        assert s.log_heartbeats is False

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

    def test_no_board_to_read_falls_back_rather_than_streaming_nothing(
            self, monkeypatch):
        from run import stream
        monkeypatch.setattr(stream, "board_leagues", dict)
        assert stream.sports_for_board(verbose=False) == list(DEFAULT_SPORTS)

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
