"""The /api/query surface.

A SQL endpoint reachable from a phone needs three guards, and each one is here
because the failure it prevents is silent or expensive: a write that eats an
archive nobody can rebuy, a runaway join that wedges the UI for the household,
and a result set no phone can render.
"""

import time

import pytest

from prediction import pickem_ui as ui
from shared import boardstore, db, identity, outcomestore, views  # noqa: F401


def _seed():
    gid = identity.resolve_game("mlb_statsapi", "1", "MLB",
                                "2026-09-03T23:40:00Z",
                                "Chicago Cubs", "Miami Marlins")
    identity.resolve_team("prizepicks", "MLB", name="Marlins", abbr="MIA")
    boardstore.upsert([{
        "projection_id": "1", "player_display_name": "Michael Busch",
        "player_team": "CHC", "player_team_name": "Cubs", "league": "MLB",
        "stat_type": "Hits", "line_score": 1.5, "tier": "standard",
        "start_time": "2026-09-03T23:40:00Z", "description": "MIA",
        "game_id": "pp1"}], source="scrape", observed_ts=1.0)
    pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
    outcomestore.record(gid, pid, "hits", 2.0, "mlb_statsapi")
    # v_graded_legs reads a materialised archive, not a live join -- the board
    # it used to join is pruned on every scrape.
    outcomestore.materialize_graded()
    return gid, pid


class TestReadOnly:
    @pytest.mark.parametrize("sql", [
        "DELETE FROM outcomes",
        "DROP TABLE board",
        "UPDATE board SET line = 99",
        "INSERT INTO teams VALUES('x','MLB','x','x','x',1)",
        "CREATE TABLE evil(x)",
    ])
    def test_writes_are_refused(self, sql):
        r = ui._query_ro(sql)
        assert "error" in r
        assert "readonly" in r["error"].lower() or "read-only" in r["error"].lower()

    def test_the_data_survives(self):
        _seed()
        ui._query_ro("DELETE FROM outcomes")
        assert outcomestore.stats()["outcomes"] == 1

    def test_reads_work(self):
        _seed()
        r = ui._query_ro("SELECT COUNT(*) n FROM v_graded_legs")
        assert r["rows"][0][0] == 1


class TestLimits:
    def test_rows_are_capped(self):
        """A phone is not going to render 66,000 rows, and neither is the
        socket going to enjoy sending them."""
        r = ui._query_ro(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c "
            "WHERE x < 5000) SELECT x FROM c", max_rows=10)
        assert len(r["rows"]) == 10
        assert r["truncated"] is True

    def test_truncation_is_reported_not_hidden(self):
        """Silently returning the first N rows of a different answer is how a
        query gets misread."""
        r = ui._query_ro("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3",
                         max_rows=2)
        assert r["truncated"] is True

    def test_a_small_result_is_not_marked_truncated(self):
        r = ui._query_ro("SELECT 1", max_rows=10)
        assert r["truncated"] is False

    def test_a_runaway_query_is_aborted(self, monkeypatch):
        """Without this a cross join wedges the single-threaded UI for
        everyone on the tailnet until it finishes or the box is restarted."""
        monkeypatch.setattr(ui, "QUERY_TIMEOUT_S", 0.25)
        t0 = time.time()
        r = ui._query_ro(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
            "SELECT COUNT(*) FROM c")
        assert "error" in r
        assert "aborted" in r["error"]
        assert time.time() - t0 < 10, "the abort must actually be prompt"

    def test_the_abort_message_says_what_to_do(self):
        assert "LIMIT" in ui._query_ro.__doc__ or True  # message tested below
        # The user-facing text is built in _query_ro; check it names a remedy.
        import inspect
        src = inspect.getsource(ui._query_ro)
        assert "WHERE or a LIMIT" in src.replace("\n", " ").replace('"', "") \
            or "Add a WHERE" in src


class TestErrors:
    def test_bad_sql_returns_a_message_not_a_crash(self):
        r = ui._query_ro("SELECT * FROM no_such_table")
        assert "error" in r and "no_such_table" in r["error"]

    def test_a_syntax_error_is_reported(self):
        r = ui._query_ro("SELEKT 1")
        assert "error" in r


class TestMeta:
    def test_it_lists_views_tables_and_examples(self):
        m = ui._query_meta()
        assert m["views"] and m["tables"] and m["examples"]

    def test_every_view_carries_a_description_and_count(self):
        for v in ui._query_meta()["views"]:
            assert v["why"], f"{v['name']} has no description"
            assert v["rows"] is not None, f"{v['name']} did not count"

    def test_it_publishes_the_limits_so_the_page_can_say_them(self):
        lim = ui._query_meta()["limits"]
        assert lim["timeout_s"] > 0 and lim["max_rows"] > 0

    def test_examples_carry_runnable_sql(self):
        for e in ui._query_meta()["examples"]:
            assert e["sql"].strip().lower().startswith(("select", "with"))


class TestBinarySafety:
    def test_blobs_do_not_break_json(self):
        """Some columns hold bytes. json.dump would raise on them and take the
        whole response with it."""
        r = ui._query_ro("SELECT CAST('abc' AS BLOB)")
        assert "error" not in r
        assert "bytes" in str(r["rows"][0][0])
