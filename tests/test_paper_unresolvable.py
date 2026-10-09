"""Two things that were costing the paper archive, found together 2026-10-07.

  1. `outcomes` HOLDS ANSWERS SETTLEMENT NEVER READ. outcome_index_by_date
     builds from `graded_legs`, which is the board JOINED to the box scores --
     one row per OFFERED LINE. A prop the board stopped carrying has no row
     there even though the raw box score is on disk. Of 50 unknown legs, 5 had
     their value in `outcomes` for exactly the date the leg named, and two of
     those DECIDED their entry.

  2. `ungradeable` WAS FOREVER FOR SOME ENTRIES. It means "no outcome YET" and
     pending() retries it every pass, which is right while coverage is still
     arriving. But a leg recorded before 2026-10-06 carries no game_date, and
     only a `board` row can supply one -- and the batch prunes the board. Once
     that row is gone and the window has closed, every future pass reaches the
     same answer. 20 of 175 entries, retried forever.

THE ORDER OF THOSE TWO MATTERS, which is what the fallback tests are really
defending: retiring before the fallback existed would have buried two entries
the archive could already grade.
"""

import json

import pytest

from shared import paperstore
from shared.names import name_key


@pytest.fixture(autouse=True)
def schema():
    from shared import boardstore, db, outcomestore  # noqa: F401

    db.connect()


def _leg(player, stat="receptions", line=2.5, side="Over", game_date=None):
    leg = {"player": player, "key": name_key(player), "stat": stat,
           "line": line, "side": side}
    if game_date:
        leg["game_date"] = game_date
    return leg


def _record(legs, slate="2026-10-04", **kw):
    from shared import db

    con = db.connect()
    with con:
        cur = con.execute(
            "INSERT INTO paper_entries (placed_ts, slate_date, source, section, "
            "confidence, n_legs, breakeven, ev_claimed, stake, legs_json, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (0.0, slate, kw.get("source", "elixir"),
             kw.get("section", "shortlist"), "LOW", len(legs), 3.0, 0.1, 1.0,
             json.dumps(legs), kw.get("status", "ungradeable")))
    return cur.lastrowid


def _outcome(player_id, stat_key, value, game_id):
    from shared import db

    con = db.connect()
    with con:
        con.execute(
            "INSERT INTO outcomes (game_id, player_id, stat_key, source, value, "
            "ingest_ts) VALUES (?,?,?,?,?,?)",
            (game_id, player_id, stat_key, "espn", value, 0.0))


def _board(player, stat, start_time):
    from shared import db

    con = db.connect()
    cols = [r["name"] for r in con.execute("PRAGMA table_info(board)")]
    row = {"player": player, "stat": stat, "start_time": start_time}
    use = {k: v for k, v in row.items() if k in cols}
    names = ", ".join(use)
    marks = ", ".join("?" for _ in use)
    with con:
        con.execute("INSERT INTO board (" + names + ") VALUES (" + marks + ")",
                    tuple(use.values()))


# ------------------------------------------------- 1. the outcomes fallback

def test_a_value_only_in_outcomes_is_found():
    """Drew Wagner's 4 receptions on 2026-10-03, which graded_legs never had."""
    _outcome("cfb:drew_wagner", "receptions", 4.0,
             "cfb:2026-10-03:nittany_lions@wildcats")

    idx = paperstore.outcome_index_by_date(["2026-10-03"])

    assert idx[(name_key("Drew Wagner"), "receptions", "2026-10-03")] == 4.0


def test_the_fallback_decides_an_entry_the_archive_could_already_grade():
    """DJ Lagway threw 4 pass TDs against an Under 1.5 -- entry #98's real
    verdict, which retiring it first would have buried."""
    _outcome("cfb:dj_lagway", "pass tds", 4.0, "cfb:2026-10-04:gators@aggies")
    legs = [_leg("DJ Lagway", "pass tds", 1.5, "Under", "2026-10-04"),
            _leg("Nobody At All", "receptions", 2.5, "Under")]
    entry = {"entry_id": 1, "legs_json": json.dumps(legs)}

    r = paperstore.settle(entry, {},
                          paperstore.outcome_index_by_date(["2026-10-04"]))

    assert r["status"] == "lost", "the answer was on disk the whole time"


def test_graded_legs_wins_where_it_has_a_row():
    """Not a tie-break for its own sake: graded_legs carries the board's own
    stat spelling and has passed the pre-game guard, so it is better attested."""
    from shared import db

    con = db.connect()
    with con:
        con.execute(
            "INSERT INTO graded_legs (projection_id, game_id, player_id, "
            "stat_key, player, stat, line, value, over_hit, is_push, "
            "board_seen_ts, graded_ts, game_date) VALUES "
            "('p1', 'cfb:2026-10-03:a@b', 'cfb:drew_wagner', 'receptions', "
            "'Drew Wagner', 'Receptions', 2.5, 9.0, 1, 0, 0.0, 0.0, "
            "'2026-10-03')")
    _outcome("cfb:drew_wagner", "receptions", 4.0, "cfb:2026-10-03:a@b")

    idx = paperstore.outcome_index_by_date(["2026-10-03"])

    assert idx[(name_key("Drew Wagner"), "receptions", "2026-10-03")] == 9.0


def test_two_leagues_one_name_two_answers_grades_neither():
    """player_id carries a league prefix and a leg's name does not, so the same
    name can exist twice. Nothing in the leg chooses, so neither is used."""
    _outcome("nfl:alex_smith", "receptions", 2.0, "nfl:2026-10-04:a@b")
    _outcome("cfb:alex_smith", "receptions", 9.0, "cfb:2026-10-04:c@d")

    idx = paperstore.outcome_index_by_date(["2026-10-04"])

    assert (name_key("Alex Smith"), "receptions", "2026-10-04") not in idx


def test_a_date_the_caller_did_not_ask_for_is_never_mixed_in():
    _outcome("cfb:drew_wagner", "receptions", 4.0, "cfb:2026-10-03:a@b")

    idx = paperstore.outcome_index_by_date(["2026-10-04"])

    assert idx == {}, "an outcome from another day leaked into the index"


# --------------------------------------- 2. retiring what cannot be graded

def test_an_entry_whose_leg_can_never_be_dated_is_retired():
    eid = _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
                  slate="2026-09-24")

    r = paperstore.retire_unresolvable(today="2026-10-07")

    assert r["retired"] == 1
    assert [e["entry_id"] for e in r["entries"]] == [eid]


def test_a_retired_entry_stops_being_retried():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")
    paperstore.retire_unresolvable(today="2026-10-07")

    assert paperstore.pending() == [], "a retired entry came back as pending"


def test_reopen_puts_them_all_back():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")
    paperstore.retire_unresolvable(today="2026-10-07")

    assert paperstore.reopen_unresolvable() == 1
    assert len(paperstore.pending()) == 1, "reopen did not restore the retry"


# THE DISTINCTION THE CRITERION TURNS ON. board_game_date returns None for
# "absent" AND for "ambiguous", and only the first can never be fixed.
def test_a_leg_the_board_still_lists_is_NOT_retired():
    _board("Josh Lowe", "Total Bases", "2026-09-25T18:00:00Z")
    _record([_leg("Josh Lowe", "Total Bases", 1.5, "Over")], slate="2026-09-24")

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_an_AMBIGUOUS_leg_is_not_retired_either():
    """Two candidate dates is one discriminator short of gradeable, not a dead
    end -- verdict invariance already rescues some of them."""
    _board("Josh Lowe", "Total Bases", "2026-09-24T18:00:00Z")
    _board("Josh Lowe", "Total Bases", "2026-09-25T18:00:00Z")
    _record([_leg("Josh Lowe", "Total Bases", 1.5, "Over")], slate="2026-09-24")

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_an_entry_inside_the_date_window_is_left_alone():
    """A board row for it may still arrive. Retiring here would bury an entry
    whose date was about to become available."""
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-10-07")

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_a_dated_leg_with_no_outcome_is_NOT_retired():
    """Retirement is about an UNDATABLE leg, not an ungraded one. A dated leg is
    waiting on coverage, which still arrives daily."""
    _record([_leg("Someone Real", "receptions", 2.5, "Over", "2026-09-24")],
            slate="2026-09-24")

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_a_real_verdict_is_never_retired():
    # The leg differs per status only because (slate, source, section,
    # legs_json) is UNIQUE -- that is record_today's dedupe, not a detail here.
    for st, who in (("won", "A One"), ("lost", "B Two"), ("void", "C Three")):
        _record([_leg(who, "receptions", 4.5, "Under")],
                slate="2026-09-24", status=st)

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_retiring_is_idempotent():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")
    paperstore.retire_unresolvable(today="2026-10-07")

    assert paperstore.retire_unresolvable(today="2026-10-07")["retired"] == 0


def test_a_dry_run_writes_nothing():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")

    r = paperstore.retire_unresolvable(today="2026-10-07", dry_run=True)

    assert r["retired"] == 1 and r["dry_run"]
    assert len(paperstore.pending()) == 1, "a dry run changed the archive"


# A RETIRED ENTRY MUST STILL COUNT AGAINST COVERAGE. This is the whole reason
# the rows are kept rather than deleted: grade% exists to stop an unmeasurable
# section reading as a fine one, and deleting would drive it to 100%.
def test_a_retired_entry_still_counts_as_recorded_and_not_as_settled():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")
    paperstore.retire_unresolvable(today="2026-10-07")

    rows = {(d["source"], d["section"]): d for d in paperstore.by_section()}
    d = rows[("elixir", "shortlist")]

    assert d["recorded"] == 1, "the entry vanished from the denominator"
    assert d["gradeable_pct"] == 0.0, "an unresolvable entry counted as graded"


def test_a_retired_entry_is_not_in_the_return():
    _record([_leg("Luther Burden", "receptions", 4.5, "Under")],
            slate="2026-09-24")
    paperstore.retire_unresolvable(today="2026-10-07")

    assert paperstore.pnl()["entries"] == 0, "it was priced as a result"
