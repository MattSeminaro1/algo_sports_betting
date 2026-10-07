"""Stamping game_date onto legs recorded before it was captured.

The repair half of the slate-date bug. shared/paperstore._with_game_date fixes
it at record time; this fixes the 128-of-177 entries written before that
existed, and it only works because run/backfill.py re-imported those board rows
from the raw snapshots.

THE RULE IS REFUSE-ON-AMBIGUITY. A stored leg carries a player, a stat and a
line and nothing else. One board date for that pair is a fact; two is a guess,
and a guess here writes a wrong number into the one record whose whole value is
that it was fixed before the outcome existed.
"""

import json

import pytest

from shared import db
from run import paper_stamp_dates as stamper


@pytest.fixture(autouse=True)
def schema():
    from shared import boardstore, outcomestore, paperstore  # noqa: F401

    db.connect()


def _board(player, stat, start_time, pid):
    with db.write_lock:
        db.connect().execute(
            "INSERT OR REPLACE INTO board"
            "(projection_id, player, stat, line, start_time, league) "
            "VALUES(?,?,?,?,?,?)",
            (pid, player, stat, 0.5, start_time, "NFL"))
        db.connect().commit()


def _entry(slate_date, legs, status="ungradeable"):
    """A LEGACY row, written straight to the table.

    Not through paperstore.record(): that now stamps a game_date on every leg,
    which is the forward half of the fix. The rows this script exists for are
    the ones written before it did, so the test has to produce legs exactly as
    they are stored -- with no game_date key at all.
    """
    con = db.connect()
    with db.write_lock:
        cur = con.execute(
            "INSERT INTO paper_entries(placed_ts, slate_date, source, section, "
            "confidence, n_legs, breakeven, ev_claimed, stake, legs_json, "
            "status, trigger) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (0.0, slate_date, "batch", "edge", "MED", len(legs), 3.0, 0.1, 1.0,
             json.dumps(legs, sort_keys=True), status, "push"))
        con.commit()
    return cur.lastrowid


def _legs_of(entry_id):
    return json.loads(db.connect().execute(
        "SELECT legs_json FROM paper_entries WHERE entry_id=?", (entry_id,)
    ).fetchone()[0])


def test_one_board_date_is_stamped():
    _board("Solo Player", "Receptions", "2026-10-08T17:00:00Z", "sp-1")
    eid = _entry("2026-10-06", [{"player": "Solo Player", "key": "solo player",
                                 "stat": "Receptions", "line": 4.5,
                                 "side": "Over"}])

    stamper.stamp()

    assert _legs_of(eid)[0]["game_date"] == "2026-10-08"


def test_two_board_dates_are_left_alone():
    """THE REFUSAL. An MLB regular plays almost daily, so the same player and
    stat appear on several dates and nothing in the leg chooses between them."""
    _board("Daily Guy", "Hits", "2026-10-07T17:00:00Z", "dg-1")
    _board("Daily Guy", "Hits", "2026-10-08T17:00:00Z", "dg-2")
    eid = _entry("2026-10-06", [{"player": "Daily Guy", "key": "daily guy",
                                 "stat": "Hits", "line": 0.5,
                                 "side": "Over"}])

    t = stamper.stamp()

    assert _legs_of(eid)[0].get("game_date") is None
    assert t["ambiguous"] >= 1


def test_a_player_absent_from_the_board_is_left_alone():
    eid = _entry("2026-10-06", [{"player": "Ghost Player", "key": "ghost player",
                                 "stat": "Hits", "line": 0.5, "side": "Over"}])

    t = stamper.stamp()

    assert _legs_of(eid)[0].get("game_date") is None
    assert t["absent"] >= 1


def test_an_existing_date_is_never_overwritten():
    """Idempotent, and it must not undo what record() already got right."""
    _board("Known Player", "Receptions", "2026-10-08T17:00:00Z", "kp-1")
    eid = _entry("2026-10-06", [{"player": "Known Player",
                                 "key": "known player", "stat": "Receptions",
                                 "line": 4.5, "side": "Over",
                                 "game_date": "2026-10-09"}])

    stamper.stamp()

    assert _legs_of(eid)[0]["game_date"] == "2026-10-09"


def test_a_settled_entry_is_not_touched():
    """won/lost/void are verdicts. Re-dating a settled entry would let a later
    coverage change rewrite a result that was fixed before the outcome."""
    _board("Settled Player", "Receptions", "2026-10-08T17:00:00Z", "stp-1")
    eid = _entry("2026-10-06", [{"player": "Settled Player",
                                 "key": "settled player", "stat": "Receptions",
                                 "line": 4.5, "side": "Over"}], status="lost")

    stamper.stamp()

    assert _legs_of(eid)[0].get("game_date") is None


def test_a_dry_run_writes_nothing():
    _board("Dry Player", "Receptions", "2026-10-08T17:00:00Z", "dp-1")
    eid = _entry("2026-10-06", [{"player": "Dry Player", "key": "dry player",
                                 "stat": "Receptions", "line": 4.5,
                                 "side": "Over"}])

    t = stamper.stamp(dry_run=True)

    assert t["legs_stamped"] >= 1, "the dry run did not report what it would do"
    assert _legs_of(eid)[0].get("game_date") is None


def test_the_serialisation_still_deduplicates():
    """record() writes legs with sort_keys=True against a unique index. A
    rewrite that reordered the keys would let the same report insert twice."""
    _board("Sorted Player", "Receptions", "2026-10-08T17:00:00Z", "sop-1")
    eid = _entry("2026-10-06", [{"player": "Sorted Player",
                                 "key": "sorted player", "stat": "Receptions",
                                 "line": 4.5, "side": "Over"}])

    stamper.stamp()

    raw = db.connect().execute(
        "SELECT legs_json FROM paper_entries WHERE entry_id=?", (eid,)
    ).fetchone()[0]
    assert raw == json.dumps(json.loads(raw), sort_keys=True)


def test_a_game_outside_the_window_is_not_stamped():
    """THE WINDOW IS PART OF THE REFUSAL. A board posted on the slate carries a
    few days ahead, not a few weeks: a player turning up only on 2026-10-20 is
    not the game a 2026-10-06 entry was betting, however uniquely he appears.
    Tuned on the real archive -- see paperstore.PAPER_DATE_WINDOW_D."""
    _board("Far Future Player", "Receptions", "2026-10-20T17:00:00Z", "ffp-1")
    eid = _entry("2026-10-06", [{"player": "Far Future Player",
                                 "key": "far future player",
                                 "stat": "Receptions", "line": 4.5,
                                 "side": "Over"}])

    stamper.stamp()

    assert _legs_of(eid)[0].get("game_date") is None


def test_the_window_is_shared_with_the_record_time_path():
    """One definition. paperstore stamps at record time and this repairs the
    rows written before it did; a window that differed between them would grade
    two entries from the same report by different rules."""
    from shared import paperstore

    assert paperstore.PAPER_DATE_WINDOW_D >= 1
    _board("Shared Window Player", "Receptions", "2026-10-08T17:00:00Z", "swp-1")

    assert paperstore.board_game_date(
        "Shared Window Player", "Receptions", "2026-10-06") == "2026-10-08"
    assert paperstore.board_game_date(
        "Shared Window Player", "Receptions", "2026-10-01") is None
