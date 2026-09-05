"""A column added to graded_legs must reach the things that read it.

THE BUG THIS REPLACES
`wager_sides` was added to the graded_legs TABLE and then omitted from three
separate explicit column lists: GRADED_LEGS_SQL, the v_graded_legs view, and
_measured_block's per-row access. Remembered in one of three. For two
iterations the recommendations page served the blended demon number from a
table that had the split sitting in it, and every unit test passed, because
each list was internally consistent.

`SELECT *` would prevent this and is worse: it makes a view's contract depend
on column order and silently widens every consumer when a table grows. The
answer is not to stop being explicit, it is to make forgetting fail loudly.

So: every column on the table must be exposed by both surfaces, or be named
below with a reason. That converts a silent omission into a decision somebody
had to write down.
"""

import pytest

from shared import db, outcomestore, views  # noqa: F401


# Columns deliberately NOT exposed, and why. Adding to this list is allowed;
# doing it by accident is what the test prevents.
INTERNAL = {
    # When the archive row was written -- bookkeeping about the capture, not a
    # fact about the leg. `board_seen_ts` (when the LINE was seen) is the
    # point-in-time field consumers actually need, and that one is exposed.
    "graded_ts",
}

# The accessor renames two columns for its callers. Renames are fine; silent
# absence is not, so the mapping is declared rather than inferred.
ACCESSOR_RENAMES = {
    "outcome_source": "source",
    "board_seen_ts": "updated",
}


def table_columns(name):
    return [r[1] for r in db.connect().execute(f"PRAGMA table_info({name})")]


def accessor_columns():
    cur = db.connect().execute(outcomestore.GRADED_LEGS_SQL + " LIMIT 0")
    return [d[0] for d in cur.description]


def test_the_view_exposes_every_column_on_the_table():
    missing = set(table_columns("graded_legs")) - set(
        table_columns("v_graded_legs")) - INTERNAL
    assert not missing, (
        f"v_graded_legs omits {sorted(missing)} -- expose it, or add it to "
        f"INTERNAL with a reason")


def test_the_accessor_exposes_every_column_on_the_table():
    exposed = set(accessor_columns())
    missing = set()
    for col in table_columns("graded_legs"):
        if col in INTERNAL:
            continue
        if ACCESSOR_RENAMES.get(col, col) not in exposed:
            missing.add(col)
    assert not missing, (
        f"GRADED_LEGS_SQL omits {sorted(missing)} -- select it, or add it to "
        f"INTERNAL with a reason")


def test_the_declared_renames_are_real():
    """A stale rename entry would mask a genuine omission."""
    table = set(table_columns("graded_legs"))
    exposed = set(accessor_columns())
    for original, alias in ACCESSOR_RENAMES.items():
        assert original in table, f"{original} is no longer on the table"
        assert alias in exposed, f"{original} is no longer aliased to {alias}"
        assert original not in exposed, (
            f"{original} is now exposed under its own name -- drop the rename")


def test_internal_columns_actually_exist():
    """An INTERNAL entry for a dropped column silently excuses a real gap."""
    table = set(table_columns("graded_legs"))
    stale = INTERNAL - table
    assert not stale, f"INTERNAL names columns that no longer exist: {stale}"


def test_the_side_column_specifically_reaches_both_surfaces():
    """The one that was missed. Named on its own so the regression is legible
    even if the general rule is later relaxed."""
    assert "wager_sides" in table_columns("v_graded_legs")
    assert "wager_sides" in accessor_columns()


def test_a_row_from_the_accessor_carries_what_the_page_reads():
    """_measured_block indexes these by name on a sqlite3.Row, which raises on
    a column the query did not select -- the failure mode that produced an
    empty tier list served behind an error key nobody read."""
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, line, tier,
                 value, over_hit, is_push, wager_sides, board_seen_ts,
                 graded_ts)
               VALUES('p','g','pl','hits',0.5,'demon',1.0,1,0,'over',0,0)""")
        db.connect().commit()

    row = outcomestore.graded_legs(limit=1)[0]
    for col in ("tier", "wager_sides", "value", "line", "commence_time"):
        assert col in row.keys(), f"graded_legs() rows lack {col}"
    assert row["wager_sides"] == "over"
