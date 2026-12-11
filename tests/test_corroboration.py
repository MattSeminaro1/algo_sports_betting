"""Which priced multipliers have ever actually been quoted, and which have not.

POWER_MULT carries entry sizes 2 through 6. This account has only ever been
quoted 2 and 3. The rest come from "the widely-published US standard tables"
per payouts.py's own docstring.

That would be a minor caveat if the published table were reliable. It is not:
a 3-pick priced at 6.00x was quoted anywhere from 3.25x to 6.20x, exact on 48%
of entries. A table demonstrably wrong on the sizes that can be checked is not
more trustworthy on the sizes that cannot -- so an EV computed for a 4-pick is
an assumption multiplied by a probability, and must not sit unlabelled beside
an EV computed from a measured multiplier.
"""

import pytest

from batch_pickem.payouts import POWER_MULT
from shared import accountstore, outcomestore, payoutaudit  # noqa: F401
from tests.test_payoutaudit import entry


def quotes(size, top, n=6):
    lad = [[top]] + [[0.0, 0.0, 0.0]] * (size - 1)
    accountstore.record_entries(
        [entry(f"e{size}-{top}-{i}", size, lad) for i in range(n)])


# ------------------------------------------------------------ corroboration

def test_a_never_quoted_size_is_marked_unverified():
    c = payoutaudit.corroboration(5)
    assert c["corroborated"] is False
    assert c["quotes"] == 0
    assert c["priced"] == POWER_MULT[5]
    assert "never quoted" in c["why"]


def test_an_observed_size_is_corroborated_with_its_evidence():
    quotes(3, 6.0, n=8)
    c = payoutaudit.corroboration(3)
    assert c["corroborated"] is True
    assert c["quotes"] == 8
    assert c["median"] == 6.0
    assert "8 observed quote" in c["why"]


def test_corroboration_reports_the_spread_not_just_the_median():
    """The spread is the reason an unverified size is worrying."""
    quotes(3, 6.0, n=5)
    quotes(3, 3.25, n=1)
    c = payoutaudit.corroboration(3)
    assert c["min"] == 3.25 and c["max"] == 6.0
    # Priced at 6.00 and quoted as low as 3.25 -- that is the whole argument.
    assert c["priced"] - c["min"] > 2.0


def test_a_size_not_in_the_table_still_answers():
    c = payoutaudit.corroboration(9)
    assert c["priced"] is None and c["corroborated"] is False


def test_corroboration_ignores_protected_and_promo_entries():
    """They carry a different ladder, so they are not evidence about this one."""
    accountstore.record_entries([
        entry("p", 4, [[12.0, 1.5, 0.0], [3.6, 0, 0], [2.9, 0, 0], [1.4, 0, 0]],
              protection=True)])
    assert payoutaudit.corroboration(4)["corroborated"] is False


# --------------------------------------------------------------- the page

def test_the_ev_table_labels_unverified_rows():
    """4- and 5-pick rows must not read like the 2- and 3-pick rows."""
    from batch_pickem import recommendations as ui
    from shared import db

    quotes(2, 3.0, n=6)
    quotes(3, 6.0, n=6)
    with db.write_lock:
        db.connect().executemany(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, line, tier,
                 value, over_hit, is_push, commence_time, wager_sides,
                 board_seen_ts, graded_ts)
               VALUES(?,?,?,'hits',0.5,'standard',?,?,0,
                      '2026-09-03T23:00:00Z','over',0,0)""",
            [(f"g{i}", f"mlb:2026-09-03:g{i}", f"pl{i}",
              1.0 if i % 2 else 0.0, 1 if i % 2 else 0) for i in range(120)])
        db.connect().commit()

    ui._measured_cache = (None, 0.0)
    rows = {r["label"]: r for r in ui._measured_block()["ev"]}
    assert rows["2-pick"]["corroborated"] is True
    assert rows["3-pick"]["corroborated"] is True
    assert rows["4-pick"]["corroborated"] is False
    assert rows["5-pick"]["corroborated"] is False
    assert "never quoted" in rows["4-pick"]["quote_note"]
    assert rows["2-pick"]["quotes"] == 6


def test_the_doctor_names_the_unverified_sizes():
    from run import doctor

    quotes(2, 3.0, n=6)
    quotes(3, 6.0, n=6)
    c = doctor.check_payout_table()
    assert "never quoted" in c.detail
    assert "4-pick" in c.detail and "5-pick" in c.detail
    assert "2-pick" not in c.detail.split("never quoted")[1]
