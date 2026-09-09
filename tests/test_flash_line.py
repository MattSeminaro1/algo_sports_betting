"""The discounted line, and why not storing it cost the whole flash question.

`is_promo` records that a discount EXISTED. It does not record what it was, and
a flash is priced entirely off the gap between the ordinary line and the
discounted one -- so with only the flag there was no flash history at all, the
hit rate could never be measured, and daily.py fell back to FLASH_DEFAULT_PROB.

That constant is not a detail. On 2026-09-08 a tennis flash -- Carlos Alcaraz,
Fantasy Score 23.5 -> 16.5 -- was published in TOP PLAYS at "+42% EV", and that
figure was arithmetic on a hardcoded 0.75, because the distribution model runs
for MLB only.

Flashes are rare and single-use. The sample only ever grows by being captured
as it happens; nothing recovers the ones already missed.
"""

import pytest

from shared import boardedge, boardstore, db, outcomestore  # noqa: F401


def _row(pid, **over):
    r = {"projection_id": pid, "player_display_name": "Test Player",
         "stat_type": "Fantasy Score", "line_score": 23.5,
         "league": "TENNIS", "status": "pre_game"}
    r.update(over)
    return r


class TestTheDiscountIsRecorded:
    def test_a_flash_stores_its_discounted_line(self):
        boardstore.upsert([_row("f1", flash_sale_line_score=16.5,
                                is_promo=True)], source="t")
        r = db.connect().execute(
            "SELECT line, flash_line FROM board WHERE projection_id='f1'"
        ).fetchone()
        assert r["line"] == 23.5 and r["flash_line"] == 16.5

    def test_an_ordinary_row_stores_none(self):
        boardstore.upsert([_row("f2")], source="t")
        r = db.connect().execute(
            "SELECT flash_line FROM board WHERE projection_id='f2'").fetchone()
        assert r["flash_line"] is None

    def test_a_discount_equal_to_the_line_is_not_a_discount(self):
        assert boardstore._flash_line(
            {"line_score": 23.5, "flash_sale_line_score": 23.5}) is None

    def test_a_string_payload_is_accepted(self):
        """This is the one row that cannot be re-fetched, so the parse is
        forgiving: the field has arrived as a number and as a string."""
        assert boardstore._flash_line(
            {"line_score": "23.5", "flash_sale_line_score": "16.5"}) == 16.5

    def test_garbage_is_none_rather_than_an_exception(self):
        assert boardstore._flash_line({"flash_sale_line_score": "n/a"}) is None
        assert boardstore._flash_line({}) is None
        assert boardstore._flash_line({"flash_sale_line_score": None}) is None

    def test_a_later_scrape_cannot_erase_the_discount(self):
        """A flash is withdrawn when it sells out, so the very next scrape
        carries the ordinary line again. Overwriting would erase the discount
        minutes after seeing it -- the only moment it was ever visible."""
        boardstore.upsert([_row("f3", flash_sale_line_score=16.5,
                                is_promo=True)], source="t")
        boardstore.upsert([_row("f3", is_promo=False)], source="t")
        r = db.connect().execute(
            "SELECT flash_line FROM board WHERE projection_id='f3'").fetchone()
        assert r["flash_line"] == 16.5


class TestTheMeasuredRate:
    def test_no_history_is_none_not_a_number(self):
        """None sends daily.py to the constant and SAYS so. A zero here would
        read as 'flashes never hit', which is a very different claim."""
        assert boardedge.flash_hit_rate("NO_SUCH_LEAGUE") is None

    def test_a_thin_sample_is_flagged_rather_than_used(self):
        """The constant it would replace is at least stable. A rate off four
        flashes is not -- the same lesson the correlation lifts taught."""
        got = boardedge.flash_hit_rate()
        if got is not None:
            assert "thin" in got
            assert got["thin"] == (got["n"] < boardedge.MIN_FLASHES)

    def test_it_grades_against_the_flash_line_not_the_ordinary_one(self):
        """Grading a discount at the undiscounted line measures a bet nobody
        placed. `over_hit` on graded_legs is computed against `line`, which is
        why this cannot simply reuse it."""
        import inspect
        src = inspect.getsource(boardedge.flash_hit_rate)
        # The docstring explains why over_hit is wrong here, so strip it before
        # asserting the CODE does not use it.
        body = src.split('"""')[-1]
        assert "b.flash_line" in body
        assert "over_hit" not in body
