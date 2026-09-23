"""Reading legs back out of two reports that were never written to be parsed.

COUNTING PLAYS IS NOT COMPARING THEM. batch_pickem and the Elixir shortlist
both saying "3 plays" while sharing no leg is not agreement, and for weeks the
only thing compared was the counts. These tests are about the leg level --
and about the one category that means something is actually wrong, which is
the two systems reading the same prop and pointing opposite ways.
"""

import sqlite3

import pytest

from run.compare_push import diff_legs, parse_legs

BATCH = """
1. [LOW] +96% EV  3-leg [corr-Dota2]  need >= 3.06x   [locks in 108m]
     - SumaiL: MORE 17 MAPS 1-2 Kills (LGD)  [confirm not subbed]
     - Kelsey Mitchell: MORE 19.5 Points  [FLASH]
     - Abimelec Ortiz: MORE 0.5 Total Bases (WSN)
2. [MED] -1% EV  2-leg [edge]  need >= 3.02x  [UNDER BREAKEVEN -- not +EV]
     - Michael King: LESS 4.5 Pitcher Strikeouts (NYY)
"""

ELIXIR = """
#1  [MED]  14.1% EV  |  3-leg  |  need 5.5x+   [locks in 16h44m]
  - Austin Hedges Under 0.5 Total Bases  (MED, 4 books)
  - Abimelec Ortiz Over 0.5 Total Bases  (MED, 3 books)
  - Michael King Over 4.5 Pitcher Strikeouts  (HIGH, 5 books)

BEST SINGLE LEG (not placeable alone)
  Allisha Gray (ATL) Over 17.5 Points -- >=52.0%  (PP line 5.4% softer)
"""


def test_batch_legs_parse():
    legs = parse_legs(BATCH, "batch")

    assert len(legs) == 4
    first = legs[0]
    assert first["player"] == "SumaiL"
    assert first["side"] == "Over"          # MORE is Over said differently
    assert first["line"] == 17.0            # integers, not only .5 lines
    assert first["stat"] == "maps 1-2 kills"


def test_the_team_tag_and_flags_are_annotations_not_stats():
    legs = {leg["player"]: leg for leg in parse_legs(BATCH, "batch")}

    assert legs["Abimelec Ortiz"]["stat"] == "total bases"   # "(WSN)" dropped
    assert legs["Kelsey Mitchell"]["stat"] == "points"       # "[FLASH]" dropped


def test_less_is_under():
    legs = {leg["player"]: leg for leg in parse_legs(BATCH, "batch")}

    assert legs["Michael King"]["side"] == "Under"


def test_elixir_legs_parse():
    legs = parse_legs(ELIXIR, "elixir")
    by = {leg["player"]: leg for leg in legs}

    assert by["Austin Hedges"]["side"] == "Under"
    assert by["Austin Hedges"]["line"] == 0.5
    assert by["Austin Hedges"]["stat"] == "total bases"
    assert by["Michael King"]["stat"] == "pitcher strikeouts"  # book count gone


# The single-leg footer is not a pick in an entry, and the line does not start
# with "- ", which is what keeps it out.
def test_the_best_single_footer_is_not_counted_as_a_leg():
    players = {leg["player"] for leg in parse_legs(ELIXIR, "elixir")}

    assert "Allisha Gray" not in players


def test_headings_and_caveats_are_never_coerced_into_picks():
    noise = """
    == TOP PLAYS ==
    EV assumes independent legs (not a measured joint rate).
    Lines move -- re-check before entering.
    """
    assert parse_legs(noise, "batch") == []
    assert parse_legs(noise, "elixir") == []


def test_an_empty_message_yields_no_legs():
    assert parse_legs("", "batch") == []
    assert parse_legs(None, "elixir") == []


# ---------------------------------------------------------------------------
# THE DIFF
# ---------------------------------------------------------------------------

def test_the_four_categories():
    d = diff_legs(parse_legs(BATCH, "batch"), parse_legs(ELIXIR, "elixir"))

    agreed = {leg["player"] for leg in d["agreed"]}
    conflict = {leg["player"] for leg in d["conflict"]}
    b_only = {leg["player"] for leg in d["batch_only"]}
    e_only = {leg["player"] for leg in d["elixir_only"]}

    assert agreed == {"Abimelec Ortiz"}
    assert conflict == {"Michael King"}
    assert b_only == {"SumaiL", "Kelsey Mitchell"}
    assert e_only == {"Austin Hedges"}


# THE CATEGORY THAT MEANS SOMETHING IS WRONG. batch_only and elixir_only are
# usually a universe difference; a conflict is the two systems reading the
# SAME prop and disagreeing about which way the edge points.
def test_a_conflict_records_both_sides_so_it_can_be_settled_later():
    d = diff_legs(parse_legs(BATCH, "batch"), parse_legs(ELIXIR, "elixir"))
    king = d["conflict"][0]

    assert king["side"] == "Under"          # what the batch said
    assert king["elixir_side"] == "Over"    # what the app said
    assert king["line"] == 4.5 and king["elixir_line"] == 4.5


def test_the_same_line_on_the_same_side_is_agreement_not_conflict():
    one = [{"player": "A", "key": "a", "side": "Over", "line": 1.5,
            "stat": "hits"}]
    d = diff_legs(one, list(one))

    assert len(d["agreed"]) == 1 and not d["conflict"]


# A different LINE on the same side is not agreement either -- Over 0.5 and
# Over 3.5 are different bets on the same player.
def test_a_different_line_is_not_agreement():
    a = [{"player": "A", "key": "a", "side": "Over", "line": 0.5,
          "stat": "hits"}]
    b = [{"player": "A", "key": "a", "side": "Over", "line": 3.5,
          "stat": "hits"}]
    d = diff_legs(a, b)

    assert not d["agreed"]
    assert len(d["conflict"]) == 1


def test_one_player_in_several_entries_counts_once():
    twice = BATCH + "\n     - SumaiL: MORE 17 MAPS 1-2 Kills (LGD)\n"

    assert len(parse_legs(twice, "batch")) == 4


def test_empty_sides_diff_cleanly():
    d = diff_legs([], [])

    assert d == {"agreed": [], "conflict": [], "batch_only": [],
                 "elixir_only": []}


# ---------------------------------------------------------------------------
# THE SERIES
# ---------------------------------------------------------------------------

def test_a_comparison_is_stored_and_read_back():
    from shared import comparestore

    comparestore.record({
        "slate_date": "2026-09-22", "source": "live",
        "batch_plays": 3, "batch_positive": 3, "batch_title": "b",
        "elixir_plays": 3, "elixir_positive": 3, "elixir_props": 1598,
        "elixir_title": "e",
        "agreed": 1, "conflict": 1, "batch_only": 2, "elixir_only": 1,
        "legs": {"agreed": [{"player": "Abimelec Ortiz"}]},
    })

    got = comparestore.recent(5)
    assert got and got[0]["slate_date"] == "2026-09-22"
    assert got[0]["conflict"] == 1
    assert "Abimelec Ortiz" in got[0]["legs_json"]


# THE COLUMN-ORDER TRAP. db.ensure_column APPENDS, so a database that predates
# a column orders it LAST while a fresh one built from _SCHEMA does not. A
# positional INSERT is correct on exactly one of them -- and on the real
# database it silently wrote the age into legs_json and the JSON into the age
# column. Nothing errored; the series just read 0.0h.
def test_values_land_in_the_right_columns_after_a_late_added_column():
    from shared import comparestore, db

    con = db.connect()
    con.execute("DROP TABLE IF EXISTS push_comparisons")
    # Rebuild the table WITHOUT report_age_h, the way an older database has
    # it, then let ensure_column append it as ALTER TABLE does.
    con.execute("""
        CREATE TABLE push_comparisons(
            run_ts REAL NOT NULL, slate_date TEXT NOT NULL, source TEXT NOT NULL,
            batch_plays INTEGER, batch_positive INTEGER, batch_title TEXT,
            elixir_plays INTEGER, elixir_positive INTEGER, elixir_props INTEGER,
            elixir_title TEXT, agreed INTEGER NOT NULL, conflict INTEGER NOT NULL,
            batch_only INTEGER NOT NULL, elixir_only INTEGER NOT NULL,
            legs_json TEXT, PRIMARY KEY(run_ts, slate_date)) WITHOUT ROWID""")
    con.execute("ALTER TABLE push_comparisons ADD COLUMN report_age_h REAL")
    con.commit()

    comparestore.record({
        "slate_date": "2026-09-23", "report_age_h": 6.2,
        "agreed": 0, "conflict": 0, "batch_only": 9, "elixir_only": 9,
        "legs": {"agreed": []},
    })

    got = comparestore.recent(1)[0]
    assert got["report_age_h"] == 6.2, "the age landed in the wrong column"
    assert got["legs_json"].startswith("{")


# THE RUNLOG MUST WRAP THE WORK, NOT THE BOOKKEEPING.
#
# It used to wrap only the final rec.update(): the duration measured nothing,
# and a live node that would not answer killed the process before the block
# was ever entered -- so the one row built to notice a failure was never
# written at all. A job that fails silently is worse than one that fails.
def test_a_failure_in_the_work_is_recorded_as_a_failed_run(monkeypatch):
    from run import compare_push
    from shared import runlog

    def boom(_a):
        raise RuntimeError("could not reach the running board_live node")

    monkeypatch.setattr(compare_push, "_compare", boom)
    monkeypatch.setattr(compare_push, "_parse_args",
                        lambda argv=None: type("A", (), {"record": True})())

    with pytest.raises(RuntimeError):
        compare_push.main()

    last = runlog.last("push_compare")
    assert last is not None, "the failure left no runlog row at all"
    assert last["status"] != "ok"
    assert "board_live" in (last["error"] or "")


def test_a_successful_run_times_the_work_not_the_bookkeeping(monkeypatch):
    from run import compare_push
    from shared import runlog

    def slow(_a):
        import time as _t
        _t.sleep(0.05)
        return {"agreed": 3, "conflict": 0}

    monkeypatch.setattr(compare_push, "_compare", slow)
    monkeypatch.setattr(compare_push, "_parse_args",
                        lambda argv=None: type("A", (), {"record": True})())

    assert compare_push.main() == 0

    last = runlog.last("push_compare")
    assert last["status"] == "ok"
    assert last["duration_s"] >= 0.05, "the runlog is not timing the work"
    assert '"agreed": 3' in last["metrics"] or "'agreed': 3" in last["metrics"]
