"""One key, two feeds: every read of `outcomes` must pick the ranked source.

`outcomes` is keyed on (game_id, player_id, stat_key, SOURCE) on purpose --
outcomestore's own docstring calls two independent observers of one number "the
cheapest parser test that exists", `disagreements()` reports them, and
run.settle_outcomes records `disputed` as a job metric precisely so a broken
parser shows up.

That design has a consequence nothing enforced: every OTHER query that joins
`outcomes` gets one row PER SOURCE. `value_for()` was the only reader that
knew, ranking by SOURCE_RANK so the official box score beats a Kalshi string
someone parsed. The archive-building SQL and the closing-line views did not:

  * `_MATERIALISE_SQL` joined all sources and let INSERT OR IGNORE keep
    whichever arrived first -- index order, which is source name ASCENDING, so
    'kalshi' beat 'mlb_statsapi'. Exactly backwards from SOURCE_RANK.
  * `_REFRESH_SQL` set `value` from the RANKED source but recomputed `over_hit`
    and `is_push` from an UNRANKED `LIMIT 1` -- so one row could record
    value=2.0 against line=1.5 with over_hit=0, the stored grade contradicting
    the stored value.
  * `v_closing_lines` and `linestore.GRADED_LINES_SQL` joined every source, so
    a leg with two feeds counted TWICE in calibration and the edge test.

Only MLB box scores are recorded today, so none of this is live -- which is the
argument for pinning it now rather than after the Kalshi settlement path
(batch_pickem/settle_board.py, already written) starts writing a second source
into a 38,000-leg archive.
"""

import time

from shared import boardstore, db, identity, linestore, outcomestore
from shared import views  # noqa: F401 -- registers v_closing_lines

MLB = "MLB"
FIRST_PITCH = "2026-09-03T23:40:00Z"
STAT = "hits"


def _sync_game(pk="777"):
    return identity.resolve_game("mlb_statsapi", pk, MLB, FIRST_PITCH,
                                 "Chicago Cubs", "Miami Marlins")


def _board_row(**kw):
    row = {"projection_id": "1", "player_display_name": "Michael Busch",
           "player_team": "CHC", "player_team_name": "Cubs", "league": MLB,
           "stat_type": "Hits", "line_score": 1.5, "tier": "standard",
           "status": "pre_game", "start_time": FIRST_PITCH,
           "description": "MIA", "game_id": "pp_game_1"}
    row.update(kw)
    return row


def _opponent_row():
    return _board_row(projection_id="9",
                      player_display_name="Agustin Ramirez",
                      player_team="MIA", player_team_name="Marlins",
                      description="CHC")


def _wire(official=2.0, kalshi=None, order=("mlb_statsapi", "kalshi")):
    """A graded leg on a 1.5 line, with one or two sources for the outcome."""
    gid = _sync_game()
    boardstore.upsert([_board_row(), _opponent_row()], source="scrape",
                      observed_ts=1.0)
    pid = boardstore.row_for("Michael Busch", "Hits")["player_id"]
    values = {"mlb_statsapi": official, "kalshi": kalshi}
    for src in order:
        if values[src] is not None:
            outcomestore.record(gid, pid, STAT, values[src], src)
    outcomestore.materialize_graded()
    return gid, pid


class TestTheArchiveTakesTheRankedSource:
    """`value_for` already ranks mlb_statsapi above kalshi. The permanent
    archive has to agree with it, or the two disagree about the same game."""

    def test_one_leg_is_captured_once_however_many_sources(self):
        """The board offered ONE line. Two feeds observing it is not two bets.

        Without a source filter the join fans out, and only INSERT OR IGNORE's
        primary key hid it -- which is luck, not a guarantee.
        """
        _wire(official=2.0, kalshi=1.0)
        legs = outcomestore.graded_legs()
        assert len(legs) == 1

    def test_the_official_feed_supplies_the_value(self):
        gid, pid = _wire(official=2.0, kalshi=1.0)
        leg = outcomestore.graded_legs()[0]
        assert leg["value"] == 2.0
        assert leg["source"] == "mlb_statsapi"
        # ...and it agrees with the reader that already knew how to rank.
        assert leg["value"] == outcomestore.value_for(gid, pid, STAT)

    def test_the_ranking_does_not_depend_on_arrival_order(self):
        """Index order over `outcomes` is source name ascending, so 'kalshi'
        sorts before 'mlb_statsapi' whichever was written first. A test that
        only inserted them one way round would pass against the bug."""
        for order in (("mlb_statsapi", "kalshi"), ("kalshi", "mlb_statsapi")):
            _wire(official=2.0, kalshi=1.0, order=order)
            leg = outcomestore.graded_legs()[0]
            assert leg["source"] == "mlb_statsapi", order
            assert leg["value"] == 2.0, order
            con = db.connect()
            with db.write_lock:
                con.execute("DELETE FROM graded_legs")
                con.execute("DELETE FROM outcomes")
                con.commit()

    def test_the_grade_agrees_with_the_value_it_is_stored_beside(self):
        """The defect that makes a number wrong rather than merely arbitrary.

        `value` came from the ranked source and `over_hit` from an unranked
        LIMIT 1, so a row could read value=2.0, line=1.5, over_hit=0 -- the
        archive contradicting itself, and every tier rate computed off the
        column that lost.
        """
        _wire(official=2.0, kalshi=1.0)
        leg = outcomestore.graded_legs()[0]
        assert leg["line"] == 1.5
        assert leg["value"] == 2.0
        assert leg["over_hit"] == 1, "2 hits clears a 1.5 line"
        assert leg["is_push"] == 0

    def test_a_correction_regrades_from_the_ranked_source(self):
        """_REFRESH_SQL exists so an amended box score reaches the archive.
        A second, lower-ranked feed disagreeing must not hijack that path."""
        gid, pid = _wire(official=2.0, kalshi=None)
        assert outcomestore.graded_legs()[0]["over_hit"] == 1
        # The official feed is corrected downward; Kalshi still says 2.
        outcomestore.record(gid, pid, STAT, 1.0, "mlb_statsapi")
        outcomestore.record(gid, pid, STAT, 2.0, "kalshi")
        outcomestore.materialize_graded()
        leg = outcomestore.graded_legs()[0]
        assert leg["value"] == 1.0
        assert leg["over_hit"] == 0, "1 hit does not clear a 1.5 line"

    def test_a_push_is_graded_from_the_ranked_source_too(self):
        gid, pid = _wire(official=1.5, kalshi=3.0)
        leg = outcomestore.graded_legs()[0]
        assert leg["value"] == 1.5 and leg["is_push"] == 1
        assert leg["over_hit"] == 0


class TestClosingLinesDoNotDoubleCount:
    """A leg observed by two feeds is one leg. Counted twice it inflates every
    `legs` figure in calibration -- the column that sits beside `games`
    precisely so a reader can see when a sample is thinner than it looks."""

    def _closing_line(self, gid, pid):
        linestore.record_many([{
            "game_id": gid, "player_id": pid, "stat_key": STAT,
            "market": "batter_hits", "book_line": 1.5, "fair_prob_over": 0.6,
            "n_books": 3, "dispersion": 0.01, "pp_line": 1.5,
            "pp_tier": "standard", "line_match": 1,
            "commence_time": FIRST_PITCH}], observed_ts=1.0)

    def test_the_view_yields_one_row_per_closing_line(self):
        gid, pid = _wire(official=2.0, kalshi=1.0)
        self._closing_line(gid, pid)
        rows = db.connect().execute(
            "SELECT value, over_hit FROM v_closing_lines").fetchall()
        assert len(rows) == 1
        assert rows[0]["value"] == 2.0
        assert rows[0]["over_hit"] == 1

    def test_graded_lines_yields_one_row_per_closing_line(self):
        gid, pid = _wire(official=2.0, kalshi=1.0)
        self._closing_line(gid, pid)
        rows = linestore.graded_lines()
        assert len(rows) == 1
        assert rows[0]["value"] == 2.0

    def test_a_single_source_is_unaffected(self):
        """The fix must not cost the ordinary case a row."""
        gid, pid = _wire(official=2.0, kalshi=None)
        self._closing_line(gid, pid)
        assert len(linestore.graded_lines()) == 1
        assert len(db.connect().execute(
            "SELECT 1 FROM v_closing_lines").fetchall()) == 1


class TestSourceRankSql:
    """SOURCE_RANK is a Python dict and the joins need it as SQL. Generated
    from the dict, the way views.py generates JOB_KIND, so a source cannot be
    ranked one way in `value_for` and another inside a view."""

    def test_every_known_source_appears(self):
        sql = outcomestore.source_rank_sql("o")
        for src in outcomestore.SOURCE_RANK:
            assert f"'{src}'" in sql

    def test_it_ranks_the_way_value_for_does(self):
        con = db.connect()
        sql = outcomestore.source_rank_sql("x")
        for src, rank in outcomestore.SOURCE_RANK.items():
            got = con.execute(
                f"SELECT {sql} FROM (SELECT ? AS source) x", (src,)).fetchone()
            assert got[0] == rank, src
        assert con.execute(
            f"SELECT {sql} FROM (SELECT 'nobody' AS source) x").fetchone()[0] \
            == outcomestore.UNKNOWN_RANK
