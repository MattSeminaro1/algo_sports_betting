"""The query layer: views that cannot be joined wrongly, and a read-only shell.

The point of shipping views rather than documentation is that an exploratory
query is exactly where the lookahead clause gets forgotten -- and forgetting it
produces plausible, wrong numbers rather than an error. So the tests here are
mostly "does the view still exclude what it must exclude".
"""

import sqlite3
import time

import pytest

from run import query
from shared import boardstore, db, identity, linestore, outcomestore, views

MLB = "MLB"
FIRST_PITCH = "2026-09-03T23:40:00Z"
import datetime

TIP = datetime.datetime.fromisoformat(
    FIRST_PITCH.replace("Z", "+00:00")).timestamp()


def _slate(capture: bool = True):
    """Seed a graded slate.

    `capture=False` leaves the board seeded but not yet recorded, for tests
    that need to move the clock before the lookahead guard is applied -- that
    guard now runs once, at capture, rather than on every read.
    """
    gid = identity.resolve_game("mlb_statsapi", "7", MLB, FIRST_PITCH,
                                "Chicago Cubs", "Miami Marlins")
    rows = [
        {"projection_id": "1", "player_display_name": "Michael Busch",
         "player_team": "CHC", "player_team_name": "Cubs", "league": MLB,
         "stat_type": "Hits", "line_score": 1.5, "tier": "standard",
         "start_time": FIRST_PITCH, "description": "MIA", "game_id": "pp1"},
        {"projection_id": "2", "player_display_name": "Agustin Ramirez",
         "player_team": "MIA", "player_team_name": "Marlins", "league": MLB,
         "stat_type": "Hits", "line_score": 1.5, "tier": "standard",
         "start_time": FIRST_PITCH, "description": "CHC", "game_id": "pp1"},
    ]
    boardstore.upsert(rows, source="scrape", observed_ts=TIP - 3600)
    for name, value in (("Michael Busch", 2.0), ("Agustin Ramirez", 0.0)):
        pid = boardstore.row_for(name, "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", value, "mlb_statsapi")
    if capture:
        outcomestore.materialize_graded()
    return gid


class TestGradedLegsView:
    def test_it_returns_the_slate(self):
        _slate()
        rows = db.connect().execute("SELECT * FROM v_graded_legs").fetchall()
        assert len(rows) == 2

    def test_it_computes_the_over(self):
        _slate()
        by = {r["player"]: r["over_hit"] for r in
              db.connect().execute("SELECT player, over_hit FROM v_graded_legs")}
        assert by["Michael Busch"] == 1      # 2 hits over 1.5
        assert by["Agustin Ramirez"] == 0    # 0 hits

    def test_it_excludes_a_line_priced_after_first_pitch(self):
        """The clause the archive exists to enforce.

        Omit it and every hit rate is inflated by lines read once the outcome
        was already partly known -- and nothing looks wrong, because the
        arithmetic is fine and the numbers are plausible.
        """
        _slate(capture=False)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated=? WHERE projection_id='1'",
                        (TIP + 3600,))
            con.commit()
        outcomestore.materialize_graded()
        players = [r[0] for r in con.execute("SELECT player FROM v_graded_legs")]
        assert "Michael Busch" not in players
        assert "Agustin Ramirez" in players

    def test_a_line_priced_a_minute_before_survives(self):
        _slate(capture=False)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated=?", (TIP - 60,))
            con.commit()
        outcomestore.materialize_graded()
        assert con.execute("SELECT COUNT(*) FROM v_graded_legs").fetchone()[0] == 2

    def test_a_later_board_refresh_cannot_rewrite_history(self):
        """Once captured, a leg records what we knew PRE-GAME. A board row
        touched afterwards -- which happens on every live refresh -- must not
        retroactively change or remove it."""
        _slate()
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE board SET updated=?", (TIP + 99999,))
            con.commit()
        outcomestore.materialize_graded()
        assert con.execute("SELECT COUNT(*) FROM v_graded_legs").fetchone()[0] == 2

    def test_it_carries_readable_identity(self):
        _slate()
        r = db.connect().execute(
            "SELECT player, team, game_date FROM v_graded_legs "
            "WHERE player='Michael Busch'").fetchone()
        assert r["team"] and r["game_date"] == "2026-09-03"

    def test_pushes_are_flagged_not_graded(self):
        """Whole-number lines have asymmetric PrizePicks rules that live in
        batch_pickem.pushes. Restating them in SQL -- possibly differently --
        would be worse than pointing at them."""
        gid = _slate()
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", 1.5, "mlb_statsapi")
        outcomestore.materialize_graded()      # picks up the corrected value
        r = db.connect().execute(
            "SELECT is_push FROM v_graded_legs WHERE player='Michael Busch'"
        ).fetchone()
        assert r["is_push"] == 1

    def test_a_corrected_outcome_reaches_the_archive(self):
        """Box scores get amended, and a disputed stat can resolve the other
        way. Ground truth must be correctable."""
        gid = _slate()
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", 0.0, "mlb_statsapi")
        outcomestore.materialize_graded()
        r = db.connect().execute(
            "SELECT value, over_hit FROM v_graded_legs "
            "WHERE player='Michael Busch'").fetchone()
        assert r["value"] == 0.0 and r["over_hit"] == 0

    def test_a_correction_does_not_rewrite_the_pre_game_record(self):
        """The line and when we saw it are what the row exists to preserve.
        Letting a late refresh touch those would launder a post-game price
        into history."""
        gid = _slate()
        before = db.connect().execute(
            "SELECT line, board_seen_ts FROM graded_legs "
            "WHERE player='Michael Busch'").fetchone()
        pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
        outcomestore.record(gid, pid, "hits", 9.0, "mlb_statsapi")
        outcomestore.materialize_graded()
        after = db.connect().execute(
            "SELECT line, board_seen_ts FROM graded_legs "
            "WHERE player='Michael Busch'").fetchone()
        assert (after["line"], after["board_seen_ts"]) == \
               (before["line"], before["board_seen_ts"])


class TestOtherViews:
    def test_every_declared_view_exists_and_runs(self):
        """A view named in VIEWS but absent from the DDL would only surface as
        an error inside someone's exploratory session."""
        con = db.connect()
        for name in views.VIEWS:
            con.execute(f"SELECT * FROM {name} LIMIT 1").fetchall()

    def test_coverage_by_date_aggregates(self):
        _slate()
        r = db.connect().execute("SELECT * FROM v_coverage_by_date").fetchone()
        assert r["graded_legs"] == 2 and r["games"] == 1
        # The rate is STANDARD-only now. Pooled it was a blend of three tiers
        # that matched none of them -- 0.26 where standard was 0.39 and demons
        # 0.19 -- on a view read to judge whether collection is healthy.
        assert r["standard_over_rate"] == 0.5
        assert r["standard_legs"] == 2

    def test_games_view_renders_a_matchup(self):
        _slate()
        r = db.connect().execute("SELECT matchup FROM v_games").fetchone()
        assert "@" in r["matchup"] and "?" not in r["matchup"]

    def test_board_open_excludes_started_games(self):
        _slate()   # FIRST_PITCH is 2026-09-03, long past
        assert db.connect().execute(
            "SELECT COUNT(*) FROM v_board_open").fetchone()[0] == 0


class TestReadOnly:
    def test_writes_are_refused(self):
        """The archive cannot be recreated at any price, and an exploratory
        session is exactly where a careless statement gets pasted."""
        _slate()
        con = query.connect_ro()
        for sql in ("DELETE FROM outcomes",
                    "DROP TABLE board",
                    "UPDATE board SET line=99",
                    "INSERT INTO outcomes VALUES('a','b','c','d',1,1,1)"):
            with pytest.raises(sqlite3.Error):
                con.execute(sql)

    def test_reads_still_work(self):
        _slate()
        con = query.connect_ro()
        assert con.execute("SELECT COUNT(*) FROM v_graded_legs").fetchone()[0] == 2

    def test_the_data_survives_an_attempted_write(self):
        _slate()
        con = query.connect_ro()
        with pytest.raises(sqlite3.Error):
            con.execute("DELETE FROM outcomes")
        assert outcomestore.stats()["outcomes"] == 2


class TestExamples:
    def test_every_example_is_valid_sql(self):
        """A canned analysis that does not parse is worse than none: it is
        offered by --examples as though it works."""
        con = query.connect_ro()
        for name, (why, sql) in query.EXAMPLES.items():
            try:
                con.execute(sql).fetchall()
            except sqlite3.Error as e:
                pytest.fail(f"example {name!r} failed: {e}")

    def test_every_example_is_described(self):
        for name, (why, sql) in query.EXAMPLES.items():
            assert why and len(why) > 10, f"{name} has no description"

    def test_examples_prefer_views_over_raw_tables(self):
        """Anything joining board to outcomes by hand skips the lookahead
        guard -- the examples must not teach that."""
        for name, (_why, sql) in query.EXAMPLES.items():
            low = " ".join(sql.lower().split())
            if "from board" in low and "join outcomes" in low:
                pytest.fail(f"example {name!r} hand-joins board to outcomes")

    def test_a_real_example_returns_rows(self):
        """`by_date`, not `tier_rates`.

        tier_rates now reads v_tier_sides WHERE legs >= 50, so a two-leg
        fixture correctly returns nothing -- the floor is there so a bucket of
        three legs never reaches a reader as if it meant something. That every
        example EXECUTES is covered in test_query_examples.py.
        """
        _slate()
        con = query.connect_ro()
        _why, sql = query.EXAMPLES["by_date"]
        rows = con.execute(sql).fetchall()
        assert rows and rows[0]["graded_legs"] == 2
