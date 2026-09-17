"""A push is not a loss, in every consumer of the graded archive.

`graded_legs.is_push` flags a leg whose stat landed exactly on the line. It is
neither a win nor a loss: PrizePicks voids the leg and re-prices the entry one
size down (batch_pickem/pushes.py). Four SQL surfaces already say so --
v_stat_edge, v_tier_sides and v_coverage_by_date all carry `is_push = 0`, and
shared/boardedge.py filters it in every query.

Three Python consumers did not, and counted the push in the DENOMINATOR while
it could never reach the numerator: run.measure._tally, run.digest._tiers, and
pickem_ui._measured_block. So the same archive answered "what is the standard
tier's over rate" two different ways depending on which surface you asked --
0.4967 push-inclusive against 0.5019 push-excluded on 1,826 legs. Both figures
are in the docs, recorded as though they were one measurement (PIPELINE.md
prints 49.7%, FINDINGS.md prints 50.3%).

The bias is systematic rather than random: a push can only ever lower the
reported rate, so every tier reads slightly worse than it is and the z against
a 50% null is dragged negative. Small here (19 legs in 1,826) because only MLB
settles today and its stats are integer-valued at half-point lines; on the
whole-number lines that are 54% of Pitcher Strikeouts, pushes.py measured a
13.8% median push rate.

It also breaks the comparison run.measure exists to make. A book's half-point
line cannot push, so its devigged probability is already conditional on a
decision being reached -- pushes.LegProbs.conditional_win says exactly this.
Comparing it against a push-inclusive rate understates the leg by the push
probability, in the calibration buckets and in the Brier score.
"""

import pytest

from run import digest, measure
from shared import db, outcomestore
from shared import views  # noqa: F401


def _leg(pid, line, value, tier="standard", stat="Hits", gid="mlb:g1"):
    con = db.connect()
    with db.write_lock:
        con.execute(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, league, player,
                 team, stat, line, tier, value, outcome_source, over_hit,
                 is_push, commence_time, game_date, board_seen_ts, graded_ts,
                 wager_sides)
               VALUES(?,?,?,?,'MLB','P','CHC',?,?,?,?,'mlb_statsapi',?,?,
                      '2026-09-03T23:40:00Z','2026-09-03',1.0,2.0,
                      'under_or_over')""",
            (pid, gid, f"mlb:{pid}", stat.lower(), stat, line, tier, value,
             1 if value > line else 0, 1 if value == line else 0))
        con.commit()


@pytest.fixture()
def half_over_half_pushed():
    """90 legs on a whole-number line: 30 over, 30 under, 30 exactly on it.

    The decided legs are 30 of 60 = 50%. Counting the pushes as trials makes
    it 30 of 90 = 33%, and no arrangement of these outcomes could ever produce
    33% as an honest over rate.

    Ninety rather than three because _measured_block hides any (tier, sides)
    bucket under 50 legs -- a floor worth keeping the test on the right side
    of, since a fixture that dodges it would not exercise the display path.
    """
    for i in range(30):
        _leg(f"w{i}", 2.0, 3.0)
        _leg(f"l{i}", 2.0, 1.0)
        _leg(f"p{i}", 2.0, 2.0)


class TestMeasure:
    def test_the_rate_is_over_decided_legs(self, half_over_half_pushed):
        t = measure._tally(outcomestore.graded_legs(), lambda l: l["tier"])
        b = t["standard"]
        assert b["push"] == 30
        assert b["over"] == 30
        assert b["n"] == 60, "a pushed leg is not a trial"
        assert b["over"] / b["n"] == pytest.approx(0.5)

    def test_the_report_still_says_how_many_pushed(self,
                                                   half_over_half_pushed):
        """Excluded from the arithmetic, never from the page: a reader has to
        be able to see that a third of this sample produced no decision."""
        text = measure.report()
        assert "30 push" in text

    def test_an_all_push_bucket_does_not_divide_by_zero(self):
        _leg("p1", 2.0, 2.0)
        _leg("p2", 3.0, 3.0)
        t = measure._tally(outcomestore.graded_legs(), lambda l: l["tier"])
        assert t["standard"]["n"] == 0
        measure.report()      # must not raise

    def test_a_board_with_no_pushes_is_unchanged(self):
        _leg("w", 1.5, 3.0)
        _leg("l", 1.5, 1.0)
        b = measure._tally(outcomestore.graded_legs(),
                           lambda l: l["tier"])["standard"]
        assert (b["n"], b["over"], b["push"]) == (2, 1, 0)


class TestDigest:
    def test_the_tier_rate_is_over_decided_legs(self, half_over_half_pushed):
        t = digest._tiers(outcomestore.graded_legs())
        hits, n = t["standard"]
        assert (hits, n) == (30, 60)


class TestMeasuredBlock:
    def test_the_page_agrees_with_the_views(self, half_over_half_pushed):
        """/api/recommendations renders these beside v_tier_sides' numbers."""
        from batch_pickem import recommendations as pickem_ui

        pickem_ui._measured_cache = (None, 0.0)
        block = pickem_ui._measured_block()
        assert "error" not in block, block.get("error")
        row = next(r for r in block["tiers"] if r["tier"] == "standard")
        assert row["n"] == 60
        assert row["over_rate"] == pytest.approx(0.5)

    def test_it_matches_v_tier_sides_exactly(self, half_over_half_pushed):
        """The view is the reference: it has carried `is_push = 0` all along,
        and Datasette and Grafana read it directly."""
        from batch_pickem import recommendations as pickem_ui

        pickem_ui._measured_cache = (None, 0.0)
        block = pickem_ui._measured_block()
        row = next(r for r in block["tiers"] if r["tier"] == "standard")
        v = db.connect().execute(
            "SELECT legs, over_rate FROM v_tier_sides "
            "WHERE tier='standard'").fetchone()
        assert row["n"] == v["legs"]
        assert row["over_rate"] == pytest.approx(v["over_rate"])

