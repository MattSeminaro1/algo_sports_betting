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
  3. AN UNDER IS NOT over_hit. `over_hit` is recorded from the over's point of
     view always; reading it directly for an under yields its own complement.
  4. THE LINE IS PART OF THE KEY. The same player and stat is offered at several
     lines, and matching on stat alone settles a recommendation against a
     different offer.
"""

import json

import pytest

from shared import paperstore


@pytest.fixture(autouse=True)
def schema():
    """The import registers the table; the suite's isolated_db does the rest."""
    from shared import db, outcomestore  # noqa: F401

    db.connect()


def _leg(player="A Player", stat="hits", line=1.5, side="Over"):
    from shared.names import name_key

    return {"player": player, "key": name_key(player), "stat": stat,
            "line": line, "side": side}


def _entry(legs, **kw):
    return {"entry_id": 1, "legs_json": json.dumps(legs), **kw}


class _Row(dict):
    """A graded_legs row: over_hit and is_push, as sqlite3.Row behaves."""


def _outcome(over_hit, is_push=0):
    return _Row(over_hit=over_hit, is_push=is_push)


def _idx(*pairs):
    from shared.names import name_key

    return {(name_key(p), s.lower(), float(l)): o for p, s, l, o in pairs}


# ----------------------------------------------------------------- settlement

def test_all_legs_hit_pays_the_full_multiplier():
    legs = [_leg("A", "hits", 1.5), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.5, _outcome(1)), ("B", "hits", 1.5, _outcome(1)))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "won"
    assert r["payout"] == 3.0, "a 2-pick pays 3.0x"


def test_one_miss_loses_the_whole_entry():
    """All-must-hit. One miss ends it however well the others did."""
    legs = [_leg("A", "hits", 1.5), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.5, _outcome(1)), ("B", "hits", 1.5, _outcome(0)))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "lost" and r["payout"] == 0.0


def test_a_push_reprices_rather_than_losing():
    """THE MOST EXPENSIVE ONE TO GET WRONG. A 3-pick with one push pays the
    2-pick rung; treating it as a loss is how 37 refunds became -16.6% ROI."""
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 1.5),
            _leg("C", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0, _outcome(0, is_push=1)),
               ("B", "hits", 1.5, _outcome(1)),
               ("C", "hits", 1.5, _outcome(1)))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "won"
    assert r["pushed"] == 1
    assert r["payout"] == 3.0, "3-pick with one push pays the 2-pick rung"


def test_every_leg_pushing_returns_the_stake():
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 2.0)]
    idx = _idx(("A", "hits", 1.0, _outcome(0, is_push=1)),
               ("B", "hits", 2.0, _outcome(0, is_push=1)))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "void" and r["payout"] == 1.0


def test_a_push_alongside_a_miss_still_loses():
    legs = [_leg("A", "hits", 1.0), _leg("B", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.0, _outcome(0, is_push=1)),
               ("B", "hits", 1.5, _outcome(0)))

    assert paperstore.settle(_entry(legs), idx)["status"] == "lost"


def test_an_ungradeable_leg_makes_the_entry_UNKNOWN_not_lost():
    """Counting unknowns as losses turns a coverage gap into a losing record,
    and would make the number look worse the less of the board can be graded."""
    legs = [_leg("A", "hits", 1.5), _leg("Nobody", "hits", 1.5)]
    idx = _idx(("A", "hits", 1.5, _outcome(1)))

    r = paperstore.settle(_entry(legs), idx)

    assert r["status"] == "ungradeable"
    assert r["payout"] is None, "an unknown must not be priced at all"
    assert r["graded_legs"] == 1


# AN UNDER IS NOT over_hit. over_hit is recorded from the OVER's point of view
# always, so reading it directly for an under gives exactly the wrong answer --
# and a shadow record that is its own complement looks plausible either way.
@pytest.mark.parametrize("side,over_hit,expected", [
    ("Over", 1, "won"),
    ("Over", 0, "lost"),
    ("Under", 0, "won"),
    ("Under", 1, "lost"),
    ("MORE", 1, "won"),
    ("LESS", 1, "lost"),
])
def test_the_side_taken_decides_whether_the_leg_hit(side, over_hit, expected):
    legs = [_leg("A", "hits", 1.5, side=side)]
    idx = _idx(("A", "hits", 1.5, _outcome(over_hit)))

    assert paperstore.settle(_entry(legs), idx)["status"] == expected


def test_the_line_is_part_of_the_match_key():
    """PrizePicks offers one player and stat at several lines -- a demon at 7.5
    and a goblin at 4.5. Matching on stat alone settles the recommendation
    against a different offer, the same shape as an earlier check that matched
    on player name and reported 82% of a population that was 9% of it."""
    legs = [_leg("A", "hits", 4.5)]
    idx = _idx(("A", "hits", 7.5, _outcome(1)))       # a DIFFERENT offer

    assert paperstore.settle(_entry(legs), idx)["status"] == "ungradeable"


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
