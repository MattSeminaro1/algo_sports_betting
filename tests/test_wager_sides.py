"""The field that made the demon tier interpretable.

`over_hit` is the rate the OVER landed. That is the rate YOUR BET landed only
where the over was the side the board let you take. Without
allowed_wager_types the two are conflated, and since two thirds of the archive
is demons -- which split into an over-only population at 9.1% and a both-sides
one at 27.7% -- the tier's headline number described neither half of itself.
"""

import gzip
import json

import pytest

from batch_pickem.parse import PROJECTION_FIELDS
from shared import boardstore, db, outcomestore, views  # noqa: F401


# ------------------------------------------------------------ normalisation

def test_the_side_list_is_sorted_so_one_pair_is_one_value():
    """An unordered list written two ways is two buckets with half a sample.

    Already made twice in this codebase -- stat pairs, and mixed-sport labels.
    """
    a = boardstore._wager_sides({"allowed_wager_types": ["over", "under"]})
    b = boardstore._wager_sides({"allowed_wager_types": ["under", "over"]})
    assert a == b == "over,under"


def test_a_string_payload_is_accepted_too():
    assert boardstore._wager_sides(
        {"allowed_wager_types": "under_or_over"}) == "under_or_over"
    assert boardstore._wager_sides(
        {"allowed_wager_types": "over, under"}) == "over,under"


def test_a_missing_field_is_null_not_a_guess():
    """NULL reads as 'never captured', which the splits know to exclude."""
    assert boardstore._wager_sides({}) is None
    assert boardstore._wager_sides({"allowed_wager_types": None}) is None
    assert boardstore._wager_sides({"allowed_wager_types": []}) is None
    assert boardstore._wager_sides({"allowed_wager_types": ["", "  "]}) is None


def test_the_parser_actually_asks_for_the_field():
    """The whole chain starts here; without it every layer below stores NULL."""
    assert "allowed_wager_types" in PROJECTION_FIELDS


# --------------------------------------------------------------- persistence

def board_row(pid, sides, tier="demon", line=0.5):
    return {"projection_id": pid, "player": f"P{pid}", "stat_type": "Hits",
            "line_score": line, "odds_type": tier, "team": "NYY",
            "league": "MLB", "allowed_wager_types": sides,
            "start_time": "2026-09-03T23:00:00Z"}


def test_the_side_survives_a_round_trip():
    boardstore.upsert([board_row("p1", ["over"])])
    r = db.connect().execute(
        "SELECT wager_sides FROM board WHERE projection_id='p1'").fetchone()
    assert r["wager_sides"] == "over"


def test_a_later_scrape_without_the_field_cannot_erase_it():
    """COALESCE, like the resolved ids: a payload that omits it says nothing."""
    boardstore.upsert([board_row("p1", ["under_or_over"])])
    boardstore.upsert([board_row("p1", None)])
    r = db.connect().execute(
        "SELECT wager_sides FROM board WHERE projection_id='p1'").fetchone()
    assert r["wager_sides"] == "under_or_over"


def test_a_later_scrape_with_a_new_value_does_update():
    boardstore.upsert([board_row("p1", ["over"])])
    boardstore.upsert([board_row("p1", ["under_or_over"])])
    r = db.connect().execute(
        "SELECT wager_sides FROM board WHERE projection_id='p1'").fetchone()
    assert r["wager_sides"] == "under_or_over"


# ---------------------------------------------------------------- the split

@pytest.fixture()
def graded():
    """Legs in the archive, keyed by tier and side."""
    def add(pid, tier, sides, over_hit, game="mlb:2026-09-03:a"):
        with db.write_lock:
            db.connect().execute(
                """INSERT OR REPLACE INTO graded_legs(
                     projection_id, game_id, player_id, stat_key, tier, line,
                     value, over_hit, is_push, board_seen_ts, graded_ts,
                     wager_sides)
                   VALUES(?,?,?,'hits',?,0.5,?,?,0,0,0,?)""",
                (pid, game, f"pl{pid}", tier, 1.0 if over_hit else 0.0,
                 1 if over_hit else 0, sides))
            db.connect().commit()
    return add


def test_two_populations_are_not_averaged_into_one(graded):
    """The finding, as a test.

    Ten over-only demons that all miss, and ten both-sides demons that all hit
    the over. Blended that is 50%; split it is 0% and 100%, and the blend
    describes neither.
    """
    for i in range(10):
        graded(f"o{i}", "demon", "over", False, game=f"mlb:2026-09-03:g{i}")
        graded(f"b{i}", "demon", "under_or_over", True,
               game=f"mlb:2026-09-03:g{i}")

    rows = {r["sides"]: r for r in db.connect().execute(
        "SELECT * FROM v_tier_sides WHERE tier='demon'")}
    assert rows["over"]["over_rate"] == 0.0
    assert rows["under_or_over"]["over_rate"] == 1.0
    assert rows["over"]["legs"] == 10 and rows["under_or_over"]["legs"] == 10


def test_a_forced_over_reports_the_over_as_the_takeable_side(graded):
    """You had no choice, so the over rate IS your rate -- even at 9%."""
    for i in range(10):
        graded(f"o{i}", "demon", "over", i == 0, game=f"mlb:2026-09-03:g{i}")
    r = db.connect().execute(
        "SELECT * FROM v_tier_sides WHERE sides='over'").fetchone()
    assert r["forced"] == 1
    assert r["over_rate"] == 0.1
    assert r["best_side_rate"] == 0.1     # NOT 0.9 -- the under was not offered


def test_a_both_sides_line_reports_the_better_side(graded):
    for i in range(10):
        graded(f"b{i}", "demon", "under_or_over", i < 3,
               game=f"mlb:2026-09-03:g{i}")
    r = db.connect().execute(
        "SELECT * FROM v_tier_sides WHERE sides='under_or_over'").fetchone()
    assert r["forced"] == 0
    assert r["over_rate"] == 0.3
    assert r["best_side_rate"] == 0.7     # the under was takeable and landed


def test_the_accessor_actually_returns_the_side(graded):
    """Adding the column is half the job; selecting it is the other half.

    GRADED_LEGS_SQL named its columns explicitly, so for two iterations every
    consumer of graded_legs() saw `tier` and no side -- the blended number the
    split exists to replace, served from a table that had the answer in it.
    """
    graded("p1", "demon", "over", False)
    row = outcomestore.graded_legs(limit=5)[0]
    assert "wager_sides" in row.keys()
    assert row["wager_sides"] == "over"


def test_the_measured_block_splits_by_side(graded):
    """The page that consumes it, end to end.

    sqlite3.Row has no .get(), so the first attempt at this raised and the
    block silently served its error fallback with an empty tier list.
    """
    from batch_pickem import recommendations as ui

    # Past the block's own 50-leg floor, which is there so a three-leg bucket
    # never reaches the page as if it meant something.
    for i in range(60):
        graded(f"o{i}", "demon", "over", False, game=f"mlb:2026-09-03:g{i}")
        graded(f"b{i}", "demon", "under_or_over", True,
               game=f"mlb:2026-09-03:g{i}")
    ui._measured_cache = (None, 0.0)
    block = ui._measured_block()

    assert "error" not in block, block.get("error")
    sides = {t["sides"] for t in block["tiers"]}
    assert sides == {"over", "under_or_over"}


def test_legs_with_no_captured_side_are_their_own_bucket(graded):
    """Not folded into either -- an unknown side is not evidence about a side."""
    graded("u1", "demon", None, True)
    r = db.connect().execute(
        "SELECT * FROM v_tier_sides WHERE sides='(unknown)'").fetchone()
    assert r is not None and r["legs"] == 1


def test_the_view_counts_games_not_only_legs(graded):
    for i in range(5):
        graded(f"a{i}", "standard", "over", True, game="mlb:2026-09-03:one")
    r = db.connect().execute(
        "SELECT * FROM v_tier_sides WHERE tier='standard'").fetchone()
    assert r["legs"] == 5 and r["games"] == 1


# ---------------------------------------------------------------- snapshots

def test_backfill_reads_compressed_snapshots(tmp_path, monkeypatch):
    """51 of 58 snapshots were gzipped and the glob asked for `.json`.

    A backfill that cannot see 88% of the history it exists to replay reports
    success on almost nothing.
    """
    from run import backfill

    monkeypatch.setattr(backfill, "RAW_DIR", tmp_path)
    doc = {"fetched_at": 0, "leagues": ["MLB"], "responses": {}}
    (tmp_path / "pp_board_20260901_120000.json").write_text(
        json.dumps(doc), encoding="utf-8")
    with gzip.open(tmp_path / "pp_board_20260902_120000.json.gz", "wt",
                   encoding="utf-8") as fh:
        json.dump(doc, fh)

    found = backfill.snapshots()
    assert len(found) == 2
    assert [p.name for p in found] == ["pp_board_20260901_120000.json",
                                       "pp_board_20260902_120000.json.gz"]
    # And both must actually parse.
    for p in found:
        assert backfill.read_snapshot(p)["leagues"] == ["MLB"]
