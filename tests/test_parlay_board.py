"""The ParlayAPI board source that stands in for the scrape while DataDome
blocks this network (2026-10-13 onward -- see batch_pickem/parlay_board.py).

Offline: every test here builds feed rows by hand. The shapes are copied from
a live americanfootball_nfl / esports_cs2 pull on 2026-10-14.
"""

from __future__ import annotations

import json

from batch_pickem import daily, parlay_board
from batch_pickem.league_markets import map_stat_for
from shared import config


def _feed_row(**kw) -> dict:
    row = {
        "event_id": "7df166d5", "sport_key": "americanfootball_nfl",
        "game_date": "2026-10-15", "home_team": "", "away_team": "",
        "canonical_event_id": "57ee8a16f0ba4cd5",
        "commence_time": "2099-10-15T20:15:00.000-04:00",
        "bookmaker": "prizepicks", "player": "AJ Barner",
        "market_key": "player_receiving_yards", "period": "FULL",
        "market": "Receiving Yards", "line": 24.5, "over_price": 100,
        "under_price": -100, "is_dfs_flat_payout": True,
        "last_update": "2026-10-15T01:24:45Z", "odds_type": "standard",
        "projection_type": "STANDARD",
    }
    row.update(kw)
    return row


class TestRowShape:
    def test_it_has_every_column_the_scrape_writes(self):
        out = parlay_board.to_board_row(_feed_row())
        scraped = {"projection_id", "league", "stat_type", "line_score",
                   "odds_type", "allowed_wager_types", "is_promo",
                   "start_time", "game_id", "player_display_name",
                   "player_team", "tier", "is_discounted",
                   "flash_sale_line_score"}
        assert scraped <= set(out)

    def test_the_stat_reaches_the_matcher(self):
        """map_stat_for lowercases, so the feed's own label is enough."""
        out = parlay_board.to_board_row(_feed_row())
        assert map_stat_for(out["league"], out["stat_type"])

    def test_wager_sides_is_unknown_not_invented(self):
        """+100/-100 is a placeholder, so over-only cannot be told apart."""
        out = parlay_board.to_board_row(_feed_row(odds_type="demon"))
        assert out["allowed_wager_types"] is None
        assert out["tier"] == "demon"

    def test_a_standard_line_keeps_its_id_when_it_moves(self):
        """So a move is one series in pp_line_history, not a pull + an open."""
        a = parlay_board.to_board_row(_feed_row())
        b = parlay_board.to_board_row(_feed_row(line=29.5))
        assert a["projection_id"].startswith("pa:")
        assert a["projection_id"] == b["projection_id"]

    def test_ladder_rungs_are_separate_projections(self):
        a = parlay_board.to_board_row(_feed_row(odds_type="demon"))
        b = parlay_board.to_board_row(_feed_row(odds_type="demon", line=29.5))
        assert a["projection_id"] != b["projection_id"]

    def test_two_standard_lines_at_once_are_told_apart(self):
        """11 of 2,156 standard keys carried two lines on 2026-10-14."""
        class C:
            quota = "t"
            def props(self, sk, book):
                return [_feed_row(), _feed_row(line=29.5)]
        rows, _ = parlay_board.fetch(C(), ["americanfootball_nfl"])
        assert len({r["projection_id"] for r in rows}) == 2


class TestLeagueNames:
    def test_split_periods_get_prizepicks_suffixes(self):
        assert parlay_board._league("americanfootball_nfl", "FULL") == "NFL"
        assert parlay_board._league("americanfootball_nfl", "1H") == "NFL1H"
        assert parlay_board._league("americanfootball_nfl", "Q1") == "NFL1Q"
        assert parlay_board._league("icehockey_nhl", "P1") == "NHL1P"

    def test_esports_map_splits_stay_in_the_base_league(self):
        """The scraped board files 'MAPS 1-2 Kills' under CS2, not CS2MAPS1_2,
        and corr_providers looks rows up by that league name."""
        assert parlay_board._league("esports_cs2", "MAPS1_2") == "CS2"
        assert parlay_board._league("esports_lol", "MAPS1_3") == "LoL"

    def test_priced_leagues_come_from_league_markets(self):
        for name, cfg in parlay_board.LEAGUES.items():
            assert parlay_board.SPORT_TO_LEAGUE[cfg["sport_key"]] == name


class TestFetch:
    class _Client:
        quota = "test"

        def __init__(self, rows):
            self.rows = rows

        def props(self, sport_key, bookmaker):
            assert bookmaker == "prizepicks"
            return self.rows

    def test_started_games_and_null_lines_are_dropped(self):
        rows = [_feed_row(),
                _feed_row(commence_time="2020-01-01T00:00:00Z"),
                _feed_row(line=None)]
        got, raw = parlay_board.fetch(self._Client(rows),
                                      ["americanfootball_nfl"])
        assert len(got) == 1
        assert len(raw["americanfootball_nfl"]) == 3

    def test_save_writes_the_board_files_and_not_a_pp_board_snapshot(
            self, tmp_path, monkeypatch):
        """backfill replays data/raw/pp_board_*; these rows must not enter it."""
        monkeypatch.setattr(parlay_board, "DATA_DIR", tmp_path)
        row = parlay_board.to_board_row(_feed_row())
        parlay_board.save([row], {"americanfootball_nfl": [_feed_row()]})
        lines = (tmp_path / "board_latest.jsonl").read_text().splitlines()
        assert json.loads(lines[0])["player_display_name"] == "AJ Barner"
        assert (tmp_path / "board_latest.csv").exists()
        assert not list((tmp_path / "raw").glob("pp_board_*"))
        assert list((tmp_path / "raw").glob("parlay_pp_board_*.json"))


class TestTheSwitch:
    def _config(self, tmp_path, monkeypatch, body):
        p = tmp_path / "config.local.json"
        if body is not None:
            p.write_text(json.dumps(body), encoding="utf-8")
        monkeypatch.setattr(config, "LOCAL_CONFIG", p)

    def test_absent_means_scrape(self, tmp_path, monkeypatch):
        self._config(tmp_path, monkeypatch, {})
        assert config.get_board_source() == "scrape"

    def test_parlayapi_is_honoured(self, tmp_path, monkeypatch):
        self._config(tmp_path, monkeypatch, {"board_source": "ParlayAPI"})
        assert config.get_board_source() == "parlayapi"

    def test_a_typo_falls_back_to_scrape(self, tmp_path, monkeypatch):
        self._config(tmp_path, monkeypatch, {"board_source": "parlay"})
        assert config.get_board_source() == "scrape"

    def test_daily_runs_the_feed_not_the_browser(self):
        module, banner = daily._board_step("parlayapi")
        assert module == "batch_pickem.parlay_board"
        assert "not contacted" in banner
        assert daily._board_step("scrape")[0] == "batch_pickem.scrape"


class TestTeams:
    """Without a team, corr_bets builds nothing: every bucket pairs legs by
    team, and "" == "" for every blank pair. The 2026-10-14 20:52 run turned
    14 usable legs into 0 candidate entries that way."""

    def _db(self, tmp_path):
        import sqlite3
        p = tmp_path / "board.db"
        con = sqlite3.connect(p)
        con.executescript("""
            CREATE TABLE teams (team_id TEXT, abbr_key TEXT);
            CREATE TABLE players (league TEXT, name TEXT, team_id TEXT);
            CREATE TABLE board (league TEXT, player TEXT, team TEXT, updated REAL);
            INSERT INTO teams VALUES ('nfl:mia', 'mia'), ('nfl:den', 'den');
            INSERT INTO players VALUES ('NFL', 'Jaylen Waddle', 'nfl:mia'),
                                       ('NFL1H', 'AJ Barner', 'nfl:sea');
            INSERT INTO teams VALUES ('nfl:sea', 'sea');
            INSERT INTO board VALUES ('NFL', 'Jaylen Waddle', 'DEN', 1.0);
        """)
        con.commit(); con.close()
        return p

    def test_prizepicks_own_code_beats_the_identity_table(self, tmp_path):
        t = parlay_board.team_lookup(self._db(tmp_path))
        assert t[("NFL", "jaylen waddle")] == "DEN"

    def test_split_leagues_share_the_base_league_team(self, tmp_path):
        t = parlay_board.team_lookup(self._db(tmp_path))
        assert t[("NFL", "aj barner")] == "SEA"
        row = parlay_board.to_board_row(_feed_row(period="1H"), t)
        assert row["league"] == "NFL1H" and row["player_team"] == "SEA"

    def test_a_missing_database_is_teamless_not_a_crash(self, tmp_path):
        assert parlay_board.team_lookup(tmp_path / "nope.db") == {}

    def _siblings(self, tmp_path, rows):
        import sqlite3
        p = tmp_path / "board.db"
        con = sqlite3.connect(p)
        con.executescript("""
            CREATE TABLE teams (team_id TEXT, abbr_key TEXT);
            CREATE TABLE players (league TEXT, name TEXT, team_id TEXT);
            CREATE TABLE board (league TEXT, player TEXT, team TEXT, updated REAL);
            INSERT INTO teams VALUES ('nbaszn:okc', 'okc'), ('nbap:thunder', 'okc'),
                                     ('nbap:mil', 'mil'), ('nbaszn:bos', 'bos');
        """)
        con.executemany("INSERT INTO players VALUES (?,?,?)", rows)
        con.commit(); con.close()
        return p

    def test_a_teamless_player_takes_the_team_its_sibling_leagues_agree_on(
            self, tmp_path):
        """2026-10-15: NBA's Chet Holmgren row had no team, NBASZN and NBAP
        both said OKC, and 39 NBA board rows went teamless."""
        t = parlay_board.team_lookup(self._siblings(tmp_path, [
            ("NBA", "Chet Holmgren", None),
            ("NBASZN", "Chet Holmgren", "nbaszn:okc"),
            ("NBAP", "Chet Holmgren", "nbap:thunder")]))
        assert t[("NBA", "chet holmgren")] == "OKC"

    def test_siblings_that_disagree_leave_the_player_teamless(self, tmp_path):
        """NBAP is last season's playoffs: a traded player differs."""
        t = parlay_board.team_lookup(self._siblings(tmp_path, [
            ("NBA", "Traded Guy", None),
            ("NBASZN", "Traded Guy", "nbaszn:bos"),
            ("NBAP", "Traded Guy", "nbap:mil")]))
        assert ("NBA", "traded guy") not in t

    def test_a_sibling_never_overrides_the_league_own_team(self, tmp_path):
        t = parlay_board.team_lookup(self._siblings(tmp_path, [
            ("NBA", "Moved Guy", "nbap:mil"),
            ("NBASZN", "Moved Guy", "nbaszn:okc")]))
        assert t[("NBA", "moved guy")] == "MIL"

    def test_a_league_is_not_a_sibling_of_a_longer_unrelated_name(self, tmp_path):
        """WNBA does not start with NBA, and NBA must not borrow from it."""
        t = parlay_board.team_lookup(self._siblings(tmp_path, [
            ("NBA", "Same Name", None),
            ("WNBA", "Same Name", "nbaszn:okc")]))
        assert ("NBA", "same name") not in t

    def test_base_league(self):
        assert parlay_board._base_league("NFL1Q") == "NFL"
        assert parlay_board._base_league("NHL1P") == "NHL"
        assert parlay_board._base_league("CS2") == "CS2"


class TestDfsBooksAreNotReferences:
    def test_a_dfs_row_without_the_flag_is_dropped(self):
        from shared.feeds.parlayapi import _usable
        row = {"bookmaker": "underdog", "player": "Evan Bouchard", "line": 1.5}
        assert not _usable(row)
        assert _usable({**row, "bookmaker": "novig"})

    def test_python_and_elixir_hold_the_same_list(self):
        import re
        from pathlib import Path
        from shared.feeds.parlayapi import DFS_BOOKS
        ex = (Path(__file__).resolve().parent.parent / "phx" / "board_live" / "lib"
              / "board_live" / "streaming" / "parlay_protocol.ex").read_text(encoding="utf-8")
        m = re.search(r"@dfs_books MapSet\.new\(~w\(([^)]*)\)\)", ex)
        assert m and set(m.group(1).split()) == set(DFS_BOOKS)
