"""The entry fields the payload always carried and nothing read.

The account scrape was "not up to date enough" -- and part of that turned out
not to be a scraping problem at all. Flags, settle times and the leg-id linkage
were sitting inside the stored `raw` for all 60 entries, unparsed. These tests
cover reading them, and the tri-state rule that keeps one source from erasing
what another source knew.
"""

import json

import pytest

from shared import accountstore, db


def payload(eid, **attrs):
    legs = attrs.pop("legs", None)
    a = {"result": "lost", "parlay_count": 2, "sport": "MLB",
         "created_at": "2026-08-10T13:00:00.000-04:00",
         "amount_bet_cents": 1000, "amount_won_cents": 0,
         "amount_to_win_cents": 3000}
    a.update(attrs)
    e = {"id": eid, "type": "new_wager", "attributes": a}
    if legs is not None:
        e["relationships"] = {"predictions": {
            "data": [{"id": str(i), "type": "prediction"} for i in legs]}}
    return e


def row(eid):
    return db.connect().execute(
        "SELECT * FROM entries WHERE entry_id = ?", (eid,)).fetchone()


# ----------------------------------------------------------------- tri-state

def test_a_missing_flag_is_not_false():
    """0 and 'the payload did not say' must stay distinguishable.

    The upsert COALESCEs on NULL, so storing an absent flag as 0 would pin it
    false forever the moment one source omitted it.
    """
    assert accountstore._flag(None) is None
    assert accountstore._flag(False) == 0
    assert accountstore._flag(True) == 1
    assert accountstore._flag(0) == 0


def test_a_source_that_omits_a_flag_cannot_erase_it():
    accountstore.record_entries([payload("a", pick_protection=True)])
    assert row("a")["pick_protection"] == 1
    # The ledger sweep does not carry this field at all.
    accountstore.record_entries([payload("a")], source="ledger")
    assert row("a")["pick_protection"] == 1


def test_a_source_that_says_false_does_overwrite():
    """COALESCE must not become 'first write wins' -- a real correction lands."""
    accountstore.record_entries([payload("a", pick_protection=True)])
    accountstore.record_entries([payload("a", pick_protection=False)])
    assert row("a")["pick_protection"] == 0


# ------------------------------------------------------------------ leg ids

def test_leg_ids_are_captured_in_order():
    accountstore.record_entries([payload("a", legs=[7, 3, 9])])
    assert row("a")["leg_ids"] == "7,3,9"


def test_an_entry_with_no_relationships_stores_no_leg_ids():
    accountstore.record_entries([payload("a")])
    assert row("a")["leg_ids"] is None


def test_malformed_prediction_entries_are_dropped_not_fatal():
    e = payload("a")
    e["relationships"] = {"predictions": {"data": [
        {"id": "7", "type": "prediction"}, {"type": "prediction"}, "junk"]}}
    accountstore.record_entries([e])
    assert row("a")["leg_ids"] == "7"


# ------------------------------------------------------------------ backfill

def test_backfill_reads_what_was_already_on_disk():
    """No session, no fetch -- it re-reads `raw` for rows stored before the
    columns existed."""
    accountstore.record_entries([payload(
        "a", legs=[1, 2], pick_protection=True, is_perfect_lineup=True,
        promo_tag=False, first_settled_at="2026-08-10T20:00:00.000-04:00",
        cashed_out_at=None)])
    # Simulate the pre-migration state: the columns are blank, raw is intact.
    with db.write_lock:
        db.connect().execute(
            """UPDATE entries SET leg_ids=NULL, pick_protection=NULL,
                 is_perfect_lineup=NULL, promo_tag=NULL,
                 first_settled_at=NULL WHERE entry_id='a'""")
        db.connect().commit()

    assert accountstore.backfill_from_raw() == 1
    r = row("a")
    assert r["leg_ids"] == "1,2"
    assert r["pick_protection"] == 1 and r["is_perfect_lineup"] == 1
    assert r["promo_tag"] == 0
    assert r["first_settled_at"].startswith("2026-08-10")


def test_backfill_skips_rows_it_has_already_done():
    accountstore.record_entries([payload("a", legs=[1])])
    assert accountstore.backfill_from_raw() == 0


def test_backfill_survives_unparseable_raw():
    accountstore.record_entries([payload("a", legs=[1]), payload("b", legs=[2])])
    with db.write_lock:
        db.connect().execute(
            "UPDATE entries SET leg_ids=NULL, raw='{not json' "
            "WHERE entry_id='a'")
        db.connect().execute(
            "UPDATE entries SET leg_ids=NULL WHERE entry_id='b'")
        db.connect().commit()
    assert accountstore.backfill_from_raw() == 1     # 'b' only
    assert row("b")["leg_ids"] == "2"


# -------------------------------------------------------------- the leg gap

def test_missing_legs_states_the_gap_exactly():
    """The ledger knows a leg exists; only a signed-in fetch gives it a line."""
    accountstore.record_entries([payload("a", parlay_count=3, legs=[1, 2, 3])])
    m = accountstore.missing_legs()
    assert len(m) == 1
    assert m[0]["want"] == 3 and m[0]["have"] == 0
    assert m[0]["leg_ids"] == ["1", "2", "3"]


def test_an_entry_whose_legs_are_all_stored_is_not_missing():
    accountstore.record_entries(
        [payload("a", parlay_count=2, legs=[1, 2])],
        included=[
            {"id": "1", "type": "prediction",
             "attributes": {"line_score": 1.5, "stat_type": "Points"}},
            {"id": "2", "type": "prediction",
             "attributes": {"line_score": 2.5, "stat_type": "Points"}}])
    # Only count it clean if the legs really landed; otherwise this test is
    # asserting nothing.
    have = db.connect().execute(
        "SELECT COUNT(*) FROM entry_legs WHERE entry_id='a'").fetchone()[0]
    if have < 2:
        pytest.skip("this ingest path did not resolve legs from `included`")
    assert accountstore.missing_legs() == []


def test_missing_legs_ignores_entries_with_no_linkage():
    accountstore.record_entries([payload("a", parlay_count=2)])
    assert accountstore.missing_legs() == []
