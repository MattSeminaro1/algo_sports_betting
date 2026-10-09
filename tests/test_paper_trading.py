"""Paper-trading the recommender: what it would have placed, and what it paid.

WHY THIS EXISTS WHEN run/shadow.py ALREADY GRADES RECOMMENDATIONS. That module
scores LEGS and says so in its own docstring. An entry is all-must-hit, so a leg
rate does not convert to money: goblin legs land 67.5% of the time across 339
games and a real 3-pick containing one pays 3.5x, which is -41%. A scoreboard
reporting the 67% is stating a fact and implying a falsehood.

The arithmetic these tests defend, in order of how expensive getting it wrong is:

  1. A PUSH IS NOT A LOSS. It voids the leg and re-prices the entry at the rung
     for its surviving size. Counting pushes as losses is how reported ROI once
     read -16.6% when the ledger said -7.1%.
  2. AN UNGRADEABLE ENTRY IS NOT A LOSS either. It is unknown, and counting
     unknowns as losses turns a coverage gap into a fake losing record.
  3. AN UNDER IS NOT AN OVER. The side taken decides the comparison, and a side
     spelling nothing recognises must not fall through to the under branch --
     that would grade every over as its own complement.
  4. A FLASH LINE MUST GRADE. Settlement is keyed on (player, stat) and compares
     the ACTUAL VALUE, not on (player, stat, line) against a graded row. The
     first version did the latter, so an entry settled only if the board had
     carried that exact line -- and a flash sale is by definition a line no book
     offers. I wrote in shared/paperstore.py that promo "can never settle";
     it can, and the fix is that a value is a fact about the game rather than
     about the offer.
"""

import json

import pytest

from shared import paperstore
from shared.names import name_key


@pytest.fixture(autouse=True)
def schema():
    """The imports register the tables; the suite's isolated_db does the rest.

    boardstore too: paperstore._with_game_date reads `board` to stamp each leg
    with the date its game is played, and without the table registered that
    lookup silently takes its fallback in every test here.
    """
    from shared import boardstore, db, outcomestore  # noqa: F401

    db.connect()


def _leg(player="A Player", stat="hits", line=1.5, side="Over"):
    from shared.names import name_key

    return {"player": player, "key": name_key(player), "stat": stat,
            "line": line, "side": side}


def _entry(legs, **kw):
    return {"entry_id": 1, "legs_json": json.dumps(legs), **kw}


def _idx(*triples):
    """(player, stat, actual value) -> the value index settle() now takes.

    KEYED WITHOUT THE LINE, which is what makes a flash sale gradeable: the
    actual value does not depend on which line was offered. Stafford threw 327
    yards on 2026-09-22 and graded_legs carries that same 327.0 against all
    eight lines the board listed.
    """
    from shared.names import name_key

    return {(name_key(p), s.lower()): float(v) for p, s, v in triples}


# ----------------------------------------------------------------- settlement

def test_all_legs_hit_pays_the_full_multiplier():
    legs = [_leg("A", "hits", 1.5), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 2.0), ("B", "hits", 3.0))     # both clear 1.5

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "won"
    assert r["payout"] == 3.0, "a 2-pick pays 3.0x"


def test_one_miss_loses_the_whole_entry():
    """All-must-hit. One miss ends it however well the others did."""
    legs = [_leg("A", "hits", 1.5), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 2.0), ("B", "hits", 1.0))     # B missed

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "lost" and r["payout"] == 0.0


def test_a_push_reprices_rather_than_losing():
    """THE MOST EXPENSIVE ONE TO GET WRONG. A 3-pick with one push pays the
    2-pick rung; treating it as a loss is how 37 refunds became -16.6% ROI."""
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 1.5),
            _leg("C", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0),      # lands exactly on a 1.0 line -> push
               ("B", "hits", 2.0),
               ("C", "hits", 2.0))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "won"
    assert r["pushed"] == 1
    assert r["payout"] == 3.0, "3-pick with one push pays the 2-pick rung"


def test_every_leg_pushing_returns_the_stake():
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 2.0)]
    idx = _idx(("A", "hits", 1.0), ("B", "hits", 2.0))     # both land exactly

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "void" and r["payout"] == 1.0


def test_a_push_alongside_a_miss_still_loses():
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0),      # push
               ("B", "hits", 1.0))      # missed 1.5

    assert paperstore.settle(_entry(legs), idx)["status"] == "lost"


# ------------------------------------- a loss needs ONE fact, not all of them

def test_a_known_miss_loses_the_entry_even_with_a_leg_still_UNKNOWN():
    """THE 29-ENTRY BACKFILL, 2026-10-07.

    settle() asked "are all the legs graded?" BEFORE "did any graded leg
    miss?", so an entry with one leg known missed and one leg unknown was
    reported as "cannot be graded" when it was already lost. Its own docstring
    had said "one miss ends it" the whole time.

    Measured on the archive: 29 of 73 ungradeable entries already had a missed
    leg, taking grading from 94/175 (54%) to 123/175 (70%) with no new data.
    """
    legs = [_leg("A", "hits", 1.5), _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0))      # A missed; Nobody has no outcome

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "lost", "a known miss was reported as ungradeable"
    assert r["payout"] == 0.0
    assert r["graded_legs"] == 1, "only one leg actually had an outcome"


def test_a_miss_beats_an_unknown_in_a_3_leg_too():
    """The real shape of the archive's backlog: 24 of the 29 were 3-leg
    entries with 2 of 3 known."""
    legs = [_leg("A", "hits", 1.5), _leg("B", "hits", 1.5),
            _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 3.0), ("B", "hits", 0.0))     # B missed

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "lost"
    assert r["graded_legs"] == 2


def test_a_push_and_a_miss_with_a_leg_unknown_still_loses():
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 1.5),
            _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0),      # push
               ("B", "hits", 1.0))      # missed

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "lost"
    assert r["pushed"] == 1


# THE OTHER HALF OF THE REORDER, and the one that keeps it honest: only a MISS
# may decide early. A leg that HIT tells you nothing about the unknown one, so
# those entries must stay unknown -- 44 of the 73 did.
def test_a_leg_that_HIT_does_not_decide_an_entry_with_an_unknown_leg():
    legs = [_leg("A", "hits", 1.5), _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 3.0))      # A hit; the rest is unknown

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "ungradeable"
    assert r["payout"] is None


def test_pushes_alone_with_an_unknown_leg_are_not_a_void():
    """void means the stake comes back, which requires knowing nothing LOST.
    An unknown leg can still lose, so this is not yet decided either way."""
    legs = [_leg("A", "hits", 1.0), _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0))      # push

    assert paperstore.settle(_entry(legs), idx)["status"] == "ungradeable"


def test_a_miss_from_an_AMBIGUOUS_date_is_still_a_miss():
    """An ambiguous-date leg only gets a value when _agreed_value has checked
    the verdict is identical on every candidate date -- so a miss derived that
    way is a miss on any reading of the leg, and may decide the entry."""
    legs = [_leg("A", "hits", 2.5), _leg("Nobody", "hits", 1.5)]
    # Played either day; 1 and 2 both miss Over 2.5, so the verdict agrees.
    cands = {(name_key("A"), "hits"): [1.0, 2.0]}

    r = paperstore.settle(_entry(legs), {}, None, cands)

    assert r["status"] == "lost"


def test_an_ambiguous_date_whose_verdict_DISAGREES_decides_nothing():
    legs = [_leg("A", "hits", 2.5), _leg("Nobody", "hits", 1.5)]
    # 2 misses Over 2.5 and 3 clears it: the day matters, so it stays unknown.
    cands = {(name_key("A"), "hits"): [2.0, 3.0]}

    r = paperstore.settle(_entry(legs), {}, None, cands)

    assert r["status"] == "ungradeable"
    assert r["graded_legs"] == 0


def test_an_ungradeable_leg_makes_the_entry_UNKNOWN_not_lost():
    """Counting unknowns as losses turns a coverage gap into a losing record,
    and would make the number look worse the less of the board can be graded."""
    legs = [_leg("A", "hits", 1.5), _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 2.0))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "ungradeable"
    assert r["payout"] is None, "an unknown must not be priced at all"
    assert r["graded_legs"] == 1


# AN UNDER IS NOT over_hit. over_hit is recorded from the OVER's point of view
# always, so reading it directly for an under gives exactly the wrong answer --
# and a shadow record that is its own complement looks plausible either way.
@pytest.mark.parametrize("side,value,expected", [
    ("Over", 2.0, "won"),
    ("Over", 1.0, "lost"),
    ("Under", 1.0, "won"),
    ("Under", 2.0, "lost"),
    ("MORE", 2.0, "won"),
    ("LESS", 2.0, "lost"),
    # A spelling nothing recognises must not fall through to the under branch
    # and silently grade every over as its own complement.
    ("o", 2.0, "won"),
])
def test_the_side_taken_decides_whether_the_leg_hit(side, value, expected):
    legs = [_leg("A", "hits", 1.5, side=side)]
    idx = _idx(("A", "hits", value))

    assert paperstore.settle(_entry(legs), idx)["status"] == expected


# A FLASH LINE IS GRADEABLE, which I claimed on 2026-09-30 it could never be.
#
# The first version matched (player, stat, LINE) against a graded_legs row and
# read its `over_hit`, so an entry settled only if the board had carried that
# exact line -- and a flash sale's whole point is a line no book offers. I wrote
# that promo "can never settle". Wrong: the actual VALUE does not depend on the
# line, so taking the value and computing the hit here grades any line at all.
def test_a_flash_line_the_board_never_offered_still_grades():
    """Stafford threw 327 yards; a flash sale at 0.5 is a win, and no book ever
    quoted 0.5 passing yards."""
    legs = [_leg("Matthew Stafford", "pass yards", 0.5)]
    idx = _idx(("Matthew Stafford", "pass yards", 327.0))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "won"
    assert r["graded_legs"] == 1


def test_grading_by_value_cannot_settle_against_a_different_offer():
    """The line match existed to stop an entry settling against ANOTHER offer's
    over_hit, which is line-dependent. A value is a fact about the game rather
    than about the offer, so that failure mode cannot occur -- the same value
    grades the 4.5 and the 7.5 line to different answers, correctly."""
    idx = _idx(("A", "hits", 5.0))

    lo = paperstore.settle(_entry([_leg("A", "hits", 4.5)]), idx)
    hi = paperstore.settle(_entry([_leg("A", "hits", 7.5)]), idx)

    assert lo["status"] == "won", "5 hits clears a 4.5 line"
    assert hi["status"] == "lost", "5 hits does not clear a 7.5 line"


# --------------------------------------------------------------- the record

def test_recording_the_same_report_twice_adds_nothing():
    """The 17:20 job and a hand re-run are one recommendation, not two; double
    counting would inflate every rate by however often the job happened to run."""
    plays = [{"section": "edge", "confidence": "MED", "ev": 0.1,
              "breakeven": 3.2, "legs": [_leg("A"), _leg("B")]}]

    first = paperstore.record("2026-09-30", "batch", plays)
    second = paperstore.record("2026-09-30", "batch", plays)

    assert first == 1
    assert second == 0, "the same entry was recorded twice"


def test_an_entry_with_no_legs_is_not_recorded():
    """A zero-leg entry would settle as 'won' on no evidence at all."""
    assert paperstore.record("2026-09-30", "batch",
                             [{"section": "edge", "legs": []}]) == 0


def test_pnl_excludes_ungradeable_from_both_sides():
    """Not counted as losses -- see the settle test. Including them would reward
    narrow coverage with a flattering number."""
    from shared import db

    paperstore.record("2026-09-30", "batch", [
        {"section": "edge", "legs": [_leg("W")], "ev": 0, "breakeven": 3},
        {"section": "edge", "legs": [_leg("L")], "ev": 0, "breakeven": 3},
        {"section": "edge", "legs": [_leg("U")], "ev": 0, "breakeven": 3}])
    ids = [r[0] for r in db.connect().execute(
        "SELECT entry_id FROM paper_entries ORDER BY entry_id")]
    paperstore.apply_settlement(ids[0], {"status": "won", "graded_legs": 1,
                                         "pushed": 0, "payout": 3.0})
    paperstore.apply_settlement(ids[1], {"status": "lost", "graded_legs": 1,
                                         "pushed": 0, "payout": 0.0})
    paperstore.apply_settlement(ids[2], {"status": "ungradeable",
                                         "graded_legs": 0, "pushed": 0,
                                         "payout": None})

    p = paperstore.pnl()

    assert p["entries"] == 2, "an ungradeable entry entered the denominator"
    assert p["roi"] == 0.5, "1 staked returning 3 against 1 losing is +50%"


def test_pnl_reports_not_ready_below_the_minimum():
    assert paperstore.pnl(min_entries=10)["ready"] is False


# -------------------------------------------------------- the feedback, OFF only

def test_suppression_needs_enough_entries(monkeypatch):
    """A losing section over three entries is a losing week, not evidence."""
    from run import paper

    monkeypatch.setattr(paperstore, "by_section",
                        lambda days=60.0: [{"source": "batch", "section": "edge",
                                            "entries": 5, "roi": -0.9}])

    assert paper.suppressed_sections() == []


def test_suppression_needs_a_MARGIN_not_merely_a_loss(monkeypatch):
    """Every entry shape on this board measures -26% to -43%, so a section at
    -2% is not distinguishable from the house edge."""
    from run import paper

    monkeypatch.setattr(paperstore, "by_section",
                        lambda days=60.0: [{"source": "batch", "section": "edge",
                                            "entries": 100, "roi": -0.02}])

    assert paper.suppressed_sections() == []


def test_a_clearly_losing_section_with_a_real_sample_is_suppressed(monkeypatch):
    from run import paper

    monkeypatch.setattr(paperstore, "by_section",
                        lambda days=60.0: [{"source": "batch", "section": "promo",
                                            "entries": 60, "roi": -0.35}])

    sup = paper.suppressed_sections()

    assert [d["section"] for d in sup] == ["promo"]


def test_a_WINNING_section_is_never_promoted(monkeypatch):
    """THE RULE, as a test. shared/alerts.py: a simulation may only ever turn
    something OFF. There is deliberately no function that turns anything on, and
    a profitable section must not appear in the suppression list either."""
    from run import paper

    monkeypatch.setattr(paperstore, "by_section",
                        lambda days=60.0: [{"source": "batch", "section": "edge",
                                            "entries": 500, "roi": +0.9}])

    assert paper.suppressed_sections() == []
    assert not [n for n in dir(paper)
                if "promote" in n or "enable" in n or "boost" in n], \
        "something that turns a section ON was added; see the module docstring"


def test_the_recommender_drops_a_suppressed_section_and_says_why(monkeypatch):
    """A play vanishing with no reason is indistinguishable from the model not
    finding one, and this report's design is that an absence explains itself."""
    import batch_pickem.daily as d
    from run import paper

    class P:
        def __init__(self, section):
            self.section = section
            self.players = []
            self.locks_in_min = None

    monkeypatch.setattr(paper, "suppressed_sections",
                        lambda days=60.0: [{"source": "batch",
                                            "section": "promo", "roi": -0.4,
                                            "entries": 40}])
    d._PLAYS.clear()
    d._PLAYS.extend([P("edge"), P("promo")])
    d._DROPS.clear()

    d._apply_paper_suppression()

    assert [p.section for p in d._PLAYS] == ["edge"]
    assert any("suppressed" in k for k in d._DROPS.get("reasons", {}))


def test_an_unreadable_record_suppresses_nothing(monkeypatch):
    """Failing closed here would silently empty the report."""
    import batch_pickem.daily as d
    from run import paper

    def boom(days=60.0):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(paper, "suppressed_sections", boom)

    class P:
        section = "edge"
        players: list = []
        locks_in_min = None

    d._PLAYS.clear()
    d._PLAYS.append(P())

    d._apply_paper_suppression()

    assert len(d._PLAYS) == 1


# ------------------------------------------- the simulated bettor (trigger=auto)

def test_the_simulated_bettor_is_recorded_separately_from_the_push():
    """THE DISTINCTION THAT STOPS THIS BECOMING max_by(line_edge). Sampling one
    board repeatedly and keeping what looks best is that failure exactly; the two
    triggers answer different questions and are never summed."""
    plays = [{"section": "edge", "confidence": "MED", "ev": 0.2,
              "breakeven": 3.2, "legs": [_leg("A"), _leg("B")]}]
    other = [{"section": "edge", "confidence": "MED", "ev": 0.2,
              "breakeven": 3.2, "legs": [_leg("C"), _leg("D")]}]

    paperstore.record("2026-09-30", "elixir", plays, trigger="push")
    paperstore.record("2026-09-30", "elixir", other, trigger="auto")

    triggers = {d["trigger"]: d for d in paperstore.by_trigger()}

    assert triggers["push"]["recorded"] == 1
    assert triggers["auto"]["recorded"] == 1


def test_resampling_an_unchanged_recommendation_places_nothing():
    """The property that makes hourly sampling honest rather than inflationary:
    the same leg set is one bet however often it is offered."""
    plays = [{"section": "edge", "confidence": "MED", "ev": 0.2,
              "breakeven": 3.2, "legs": [_leg("A"), _leg("B")]}]

    first = paperstore.record("2026-09-30", "elixir", plays, trigger="auto")
    again = paperstore.record("2026-09-30", "elixir", plays, trigger="auto")

    assert first == 1
    assert again == 0, "re-sampling the same board recorded a second bet"


def test_the_bettor_only_places_what_the_recommender_calls_positive_ev(monkeypatch):
    from run import paper

    body = """
TITLE: whatever
#1  [MED]  12.0% EV  |  2-leg  |  need 3.00x+
  - Good Player Over 1.5 Hits  (HIGH, 3 books)
  - Second Player Over 0.5 Hits  (HIGH, 3 books)

#2  [LOW]  -8.0% EV  |  2-leg  |  need 3.00x+   [UNDER BREAKEVEN]
  - Bad Player Under 2.5 Hits  (LOW, 1 book)
  - Other Player Under 1.5 Hits  (LOW, 1 book)
"""
    r = paper.record_elixir(body=body, slate="2026-09-30", trigger="auto",
                            min_ev=0.0)

    assert r["found"] == 2, "both entries were parsed"
    assert r["eligible"] == 1, "only the +EV entry is placeable"
    assert r["recorded"] == 1


def test_the_push_records_the_under_breakeven_entries_too(monkeypatch):
    """The bettor filters; the push must not. Recording only what the model felt
    good about would be a flattering denominator."""
    from run import paper

    body = """
TITLE: whatever
#1  [LOW]  -8.0% EV  |  2-leg  |  need 3.00x+   [UNDER BREAKEVEN]
  - Bad Player Under 2.5 Hits  (LOW, 1 book)
  - Other Player Under 1.5 Hits  (LOW, 1 book)
"""
    r = paper.record_elixir(body=body, slate="2026-09-30")

    assert r["recorded"] == 1, "an under-breakeven entry was dropped from the push"


def test_the_best_single_leg_is_not_swept_into_an_entry():
    """The push prints it as explicitly not placeable alone."""
    from run import paper
    from run.compare_push import parse_legs

    body = """
#1  [MED]  12.0% EV  |  2-leg  |  need 3.00x+
  - First Player Over 1.5 Hits  (HIGH, 3 books)
  - Second Player Over 0.5 Hits  (HIGH, 3 books)

BEST SINGLE LEG (not placeable alone)
  - Third Player Over 2.5 Hits
"""
    plays = paper._parse_elixir_plays(body, parse_legs)

    assert len(plays) == 1
    assert len(plays[0]["legs"]) == 2, "the single leg became a third leg"


# ------------------------------------------- ungradeable is NOT YET, not NEVER

def test_an_ungradeable_entry_is_retried_on_the_next_pass():
    """THE BUG THIS CLOSES. `pending()` matched `status IS NULL` only, and the
    settle job runs at 11:05 while the simulated bettor places from 09:00 -- so
    every auto entry on TODAY's slate was settled before its games were played,
    marked ungradeable, and never looked at again. Nine were buried that way on
    2026-09-30 before anyone noticed.

    settle_espn and backfill widen coverage every day, so ungradeable means "the
    archive holds no outcome for at least one leg YET".
    """
    from shared import db

    paperstore.record("2026-09-30", "elixir", [
        {"section": "edge", "legs": [_leg("Later Player")], "ev": 0.1,
         "breakeven": 3.0}])
    entry_id = db.connect().execute(
        "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
    ).fetchone()[0]
    paperstore.apply_settlement(entry_id, {"status": "ungradeable",
                                           "graded_legs": 0, "pushed": 0,
                                           "payout": None})

    still_waiting = [e["entry_id"] for e in paperstore.pending("2026-09-30")]

    assert entry_id in still_waiting, \
        "an ungradeable entry was buried and will never be graded"


def test_a_real_verdict_is_never_revisited():
    """won/lost/void ARE verdicts. Re-grading them would let a later coverage
    change silently rewrite a settled result, and the ROI would move under a
    record whose whole value is that it was fixed before the outcome."""
    from shared import db

    paperstore.record("2026-09-30", "elixir", [
        {"section": "edge", "legs": [_leg("Done Player")], "ev": 0.1,
         "breakeven": 3.0}])
    entry_id = db.connect().execute(
        "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
    ).fetchone()[0]

    for verdict in ("won", "lost", "void"):
        paperstore.apply_settlement(entry_id, {"status": verdict,
                                               "graded_legs": 1, "pushed": 0,
                                               "payout": 3.0})
        waiting = [e["entry_id"] for e in paperstore.pending("2026-09-30")]
        assert entry_id not in waiting, f"a {verdict} entry was re-graded"


def test_the_retry_can_be_turned_off():
    """So a caller that wants only never-graded entries can still ask."""
    from shared import db

    paperstore.record("2026-09-30", "elixir", [
        {"section": "edge", "legs": [_leg("Off Player")], "ev": 0.1,
         "breakeven": 3.0}])
    entry_id = db.connect().execute(
        "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
    ).fetchone()[0]
    paperstore.apply_settlement(entry_id, {"status": "ungradeable",
                                           "graded_legs": 0, "pushed": 0,
                                           "payout": None})

    ids = [e["entry_id"]
           for e in paperstore.pending("2026-09-30", retry_ungradeable=False)]

    assert entry_id not in ids


def test_settle_slate_reports_what_the_retry_resolved():
    """A slate can sit at 0 resolved for a day and then settle in full once
    settle_espn has run, so the tally has to distinguish "looked at again" from
    "got an answer" -- otherwise a retry pass reads as progress when it is not."""
    from shared import db

    paperstore.record("2026-09-30", "elixir", [
        {"section": "edge", "legs": [_leg("Winner", "hits", 1.5)], "ev": 0.1,
         "breakeven": 3.0}])
    entry_id = db.connect().execute(
        "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
    ).fetchone()[0]
    paperstore.apply_settlement(entry_id, {"status": "ungradeable",
                                           "graded_legs": 0, "pushed": 0,
                                           "payout": None})

    # The outcome has arrived since the first pass.
    from shared.names import name_key
    import shared.paperstore as ps

    real = ps.outcome_index
    ps.outcome_index = lambda d: {(name_key("Winner"), "hits"): 2.0}
    try:
        t = paperstore.settle_slate("2026-09-30")
    finally:
        ps.outcome_index = real

    assert t["retried"] >= 1, "the retry was not counted"
    assert t["resolved"] >= 1, "a now-gradeable entry was not resolved"


# ------------------------------- the leg's own game date, not the slate's

class TestALegIsGradedByItsOwnGameDate:
    """THE LARGEST REASON THE PAPER ARCHIVE WAS UNREADABLE.

    Settlement looked outcomes up by the SLATE date -- the day the entry was
    recorded -- but the board carries future-week postings, so a Saturday entry
    routinely holds a Sunday NFL leg. Measured 2026-10-06: Sam LaPorta's 8
    receptions sat in graded_legs dated 2026-10-05 against an entry recorded on
    the 3rd, and the lookup only ever asked about the 3rd. 132 of 177 entries
    were ungradeable, 105 of their legs in exactly this state with the outcome
    already in the archive.
    """

    def _graded(self, player, stat, game_date, value):
        """One graded_legs row. The NOT NULL columns are filled with stand-ins:
        this test is about which DATE the lookup asks for, and the identity
        columns play no part in it."""
        from shared import db
        with db.write_lock:
            db.connect().execute(
                "INSERT OR REPLACE INTO graded_legs"
                "(projection_id, game_id, player_id, stat_key, player, stat, "
                " game_date, value, line, over_hit, is_push, board_seen_ts, "
                " graded_ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{player}-{stat}-{game_date}", f"g-{game_date}",
                 f"p-{player}", stat.lower(), player, stat, game_date,
                 value, 0.5, 1, 0, 0.0, 0.0))
            db.connect().commit()

    def test_a_leg_played_after_the_slate_is_still_graded(self):
        from shared import db

        self._graded("Sunday Receiver", "Receptions", "2026-10-05", 8.0)
        paperstore.record("2026-10-03", "batch", [{
            "section": "edge", "ev": 0.1, "breakeven": 3.0,
            "legs": [{"player": "Sunday Receiver", "key": name_key("Sunday Receiver"),
                      "stat": "receptions", "line": 4.5, "side": "Over",
                      "game_date": "2026-10-05"}]}])
        entry_id = db.connect().execute(
            "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
        ).fetchone()[0]

        paperstore.settle_slate("2026-10-03")

        st = db.connect().execute(
            "SELECT status FROM paper_entries WHERE entry_id=?", (entry_id,)
        ).fetchone()[0]
        assert st == "won", \
            "a leg whose game fell after the slate was not graded"

    def test_the_slate_date_still_works_for_a_leg_without_one(self):
        """Every entry recorded before game_date was stamped has only the slate,
        and those must keep settling exactly as they did."""
        from shared import db

        self._graded("Sameday Hitter", "Hits", "2026-10-03", 2.0)
        paperstore.record("2026-10-03", "batch", [{
            "section": "edge", "ev": 0.1, "breakeven": 3.0,
            "legs": [{"player": "Sameday Hitter", "key": name_key("Sameday Hitter"),
                      "stat": "hits", "line": 0.5, "side": "Over"}]}])
        entry_id = db.connect().execute(
            "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
        ).fetchone()[0]

        paperstore.settle_slate("2026-10-03")

        st = db.connect().execute(
            "SELECT status FROM paper_entries WHERE entry_id=?", (entry_id,)
        ).fetchone()[0]
        assert st == "won"

    def test_the_wrong_days_box_score_is_never_used(self):
        """THE FAILURE A WINDOW SEARCH WOULD HAVE CAUSED. An MLB regular appears
        on nearly every date, so scanning forward for any match would grade a
        leg against another day's game. The date is part of the index key
        precisely so that cannot happen: a leg naming a day with no outcome
        stays ungradeable rather than borrowing a neighbour's."""
        from shared import db

        self._graded("Daily Regular", "Hits", "2026-10-04", 3.0)
        paperstore.record("2026-10-03", "batch", [{
            "section": "edge", "ev": 0.1, "breakeven": 3.0,
            "legs": [{"player": "Daily Regular", "key": name_key("Daily Regular"),
                      "stat": "hits", "line": 0.5, "side": "Over",
                      "game_date": "2026-10-03"}]}])
        entry_id = db.connect().execute(
            "SELECT entry_id FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
        ).fetchone()[0]

        paperstore.settle_slate("2026-10-03")

        st = db.connect().execute(
            "SELECT status FROM paper_entries WHERE entry_id=?", (entry_id,)
        ).fetchone()[0]
        assert st == "ungradeable", \
            "a leg was graded against a different day's box score"

    def test_the_index_keeps_the_date_in_its_key(self):
        """Merging days into a plain (player, stat) index is the bug above,
        waiting to be reintroduced by anyone who finds the three-tuple awkward."""
        self._graded("Twoday Player", "Hits", "2026-10-03", 1.0)
        self._graded("Twoday Player", "Hits", "2026-10-04", 4.0)

        idx = paperstore.outcome_index_by_date({"2026-10-03", "2026-10-04"})

        assert idx[(name_key("Twoday Player"), "hits", "2026-10-03")] == 1.0
        assert idx[(name_key("Twoday Player"), "hits", "2026-10-04")] == 4.0

    def test_recording_stamps_the_game_date_from_the_board(self):
        """parse_legs reads the PUSH TEXT, which carries no per-leg date. The
        board still holds the row at record time, which is the only moment the
        date can be recovered -- the batch prunes the board every run."""
        import json

        from shared import db

        with db.write_lock:
            db.connect().execute(
                "INSERT OR REPLACE INTO board"
                "(projection_id, player, stat, line, start_time, league) "
                "VALUES(?,?,?,?,?,?)",
                ("pd-1", "Boarded Player", "Receptions", 4.5,
                 "2026-10-05T17:00:00Z", "NFL"))
            db.connect().commit()

        paperstore.record("2026-10-03", "batch", [{
            "section": "edge", "ev": 0.1, "breakeven": 3.0,
            "legs": [{"player": "Boarded Player", "key": name_key("Boarded Player"),
                      "stat": "Receptions", "line": 4.5, "side": "Over"}]}])

        legs = json.loads(db.connect().execute(
            "SELECT legs_json FROM paper_entries ORDER BY entry_id DESC LIMIT 1"
        ).fetchone()[0])

        assert legs[0]["game_date"] == "2026-10-05", \
            "the game date was not resolved from the board"


class TestAnAmbiguousLegGradesOnlyWhenTheVerdictCannotDiffer:
    """The last 38 legs, and the one safe question to ask about them.

    Their date stayed ambiguous: the board shows the player on two or three
    dates inside the window and nothing in the stored leg chooses between them.
    Measured 2026-10-06: 15 of the 38 come out the same whichever game it was,
    6 genuinely disagree, and 17 have a candidate date with no outcome at all.

    If a player's stat was 2 on Saturday and 3 on Sunday and the leg is Over
    0.5, it hit either way -- refusing there discards a settled result for
    nothing. At Over 2.5 the two days disagree and the leg must stay
    ungradeable, because a guess writes a wrong verdict into the one record
    whose whole worth is that the prediction was fixed before the outcome.
    """

    def _leg(self, line, side="Over"):
        return {"player": "Ambiguous Hitter", "key": name_key("Ambiguous Hitter"),
                "stat": "hits", "line": line, "side": side}

    def _candidates(self, *values):
        return {(name_key("Ambiguous Hitter"), "hits"): list(values)}

    def test_agreeing_dates_grade(self):
        """2 and 3 are both over 0.5."""
        v = paperstore._agreed_value(self._leg(0.5), self._candidates(2.0, 3.0))

        assert v in (2.0, 3.0)

    def test_disagreeing_dates_refuse(self):
        """2 misses Over 2.5 and 3 hits it. Nothing in the leg says which day."""
        assert paperstore._agreed_value(
            self._leg(2.5), self._candidates(2.0, 3.0)) is None

    def test_it_agrees_on_a_miss_too(self):
        """Invariance cuts both ways -- 0 and 1 both miss Over 1.5, and a
        settled LOSS is as much a result as a settled win."""
        v = paperstore._agreed_value(self._leg(1.5), self._candidates(0.0, 1.0))

        assert v in (0.0, 1.0)

    def test_a_single_candidate_is_not_this_path(self):
        """One date is not ambiguous; the exact lookup already handled it, and
        answering here would grade a leg whose date merely went unstamped."""
        assert paperstore._agreed_value(
            self._leg(0.5), self._candidates(2.0)) is None

    def test_no_candidates_refuses(self):
        assert paperstore._agreed_value(self._leg(0.5), {}) is None
        assert paperstore._agreed_value(self._leg(0.5), None) is None

    def test_the_side_is_respected(self):
        """Under 2.5 against 2 and 3 disagrees exactly where Over does."""
        assert paperstore._agreed_value(
            self._leg(2.5, "Under"), self._candidates(2.0, 3.0)) is None
        v = paperstore._agreed_value(self._leg(9.5, "Under"),
                                     self._candidates(2.0, 3.0))
        assert v in (2.0, 3.0)


# ------------------------------------------- the scheduled runs are VISIBLE
#
# All three paper tasks were registered in Task Scheduler and absent from
# v_job_health entirely, because nothing here called runlog.track -- the same
# hole `daily` was in until 2026-10-02, found the same way (23 scheduled tasks,
# 22 job names in the run log). run/digest.py reads paperstore's P&L every
# morning, which shows a NUMBER, and a number that stops moving because
# --settle died looks exactly like a number that stops moving because nothing
# graded that day.


def _runs(job):
    from shared import db, runlog  # noqa: F401 -- registers `runs`

    return [dict(r) for r in db.connect().execute(
        "SELECT job, status, error, metrics FROM runs WHERE job = ?", (job,))]


def _main(argv, monkeypatch):
    import sys

    from run import paper

    monkeypatch.setattr(sys, "argv", ["paper", *argv])
    return paper.main()


def test_the_hourly_bettor_opens_a_run_row(monkeypatch):
    from run import paper

    monkeypatch.setattr(paper, "auto_place",
                        lambda: {"found": 4, "eligible": 1, "recorded": 1})

    assert _main(["--auto"], monkeypatch) == 0
    rows = _runs("paper_auto")
    assert len(rows) == 1 and rows[0]["status"] == "ok"
    assert '"recorded": 1' in rows[0]["metrics"]


def test_a_bettor_that_placed_nothing_is_not_a_failure(monkeypatch):
    """auto_place returns a `why` when the board offers nothing it calls +EV.

    That is the correct answer on a thin slate, so it must not read as a fault
    on a table whose `failures` column decides whether anyone goes looking.
    """
    from run import paper

    monkeypatch.setattr(paper, "auto_place",
                        lambda: {"found": 0, "eligible": 0, "recorded": 0,
                                 "why": "nothing cleared +EV"})

    assert _main(["--auto"], monkeypatch) == 0
    assert _runs("paper_auto")[0]["status"] == "ok"


def test_settling_records_the_slates_it_looked_at(monkeypatch):
    from run import paper

    monkeypatch.setattr(paperstore, "pending",
                        lambda: [{"slate_date": "2026-10-06"}])
    monkeypatch.setattr(paperstore, "settle_slate",
                        lambda s: {"settled": 3, "won": 1, "lost": 2})

    assert _main(["--settle"], monkeypatch) == 0
    rows = _runs("paper_settle")
    assert len(rows) == 1 and rows[0]["status"] == "ok"
    assert '"slates": 1' in rows[0]["metrics"]
    assert '"settled": 3' in rows[0]["metrics"]


def test_a_missing_report_fails_the_record_run(monkeypatch):
    """`return 0 if ok else 0` stood here: both branches were the same value.

    So the 17:25 job that exists to capture the 17:00 report said `ok` when
    there was NO REPORT ON DISK -- which does not mean "nothing to record", it
    means the 17:00 scan produced nothing.
    """
    from run import paper

    monkeypatch.setattr(paper, "record_today",
                        lambda: {"recorded": 0, "why": "no report on disk"})
    monkeypatch.setattr(paper, "record_elixir",
                        lambda: {"recorded": 2, "found": 2})

    assert _main(["--record"], monkeypatch) == 1
    rows = _runs("paper_record")
    assert len(rows) == 1 and rows[0]["status"] == "failed"
    assert "no report on disk" in rows[0]["error"]


def test_the_elixir_half_failing_also_fails_the_run(monkeypatch):
    """Only the batch branch folded into the old flag, so a failed offline
    preview left the job exiting 0 with half the comparison missing."""
    from run import paper

    monkeypatch.setattr(paper, "record_today",
                        lambda: {"recorded": 2, "found": 2})
    monkeypatch.setattr(paper, "record_elixir",
                        lambda: {"recorded": 0, "found": 0,
                                 "why": "offline preview failed"})

    assert _main(["--record"], monkeypatch) == 1
    rows = _runs("paper_record")
    assert rows[0]["status"] == "failed"
    assert "offline preview failed" in rows[0]["error"]


def test_both_halves_working_is_a_clean_run(monkeypatch):
    from run import paper

    monkeypatch.setattr(paper, "record_today",
                        lambda: {"recorded": 1, "found": 3})
    monkeypatch.setattr(paper, "record_elixir",
                        lambda: {"recorded": 2, "found": 2})

    assert _main(["--record"], monkeypatch) == 0
    assert _runs("paper_record")[0]["status"] == "ok"


def test_reading_the_scoreboard_files_no_run(monkeypatch):
    """A hand-typed read must not appear in the table that reports on
    unattended work, or `runs` becomes a count of how often somebody looked."""
    _main(["--sections"], monkeypatch)

    from shared import db, runlog  # noqa: F401 -- registers `runs`

    assert db.connect().execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_each_scheduled_paper_job_is_classified(monkeypatch):
    """A job name with no JOB_KIND entry is silently filed as a batch job --
    see the comment there. These three ARE batch; the point is that the
    classification is declared rather than defaulted."""
    from shared import runlog

    for job in ("paper_auto", "paper_record", "paper_settle"):
        assert runlog.JOB_KIND.get(job) == "batch", job

