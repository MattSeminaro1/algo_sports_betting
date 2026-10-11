"""The coverage audit ran daily for twelve days and could not report whether
it had done anything.

Every commit it produced said `[auto] coverage audit: 42.6% -> 42.6%` -- the
same number twice -- while adding 184 to 485 lines to
`batch_pickem/league_markets.py` and its tests. Two separate defects, both
measured on 2026-10-11, and neither visible from the run log:

  1. AN ADJUDICATED "NO" WAS BEING OFFERED AS OPEN WORK. A league's `stat_map`
     holds an entry mapped to None when a stat has been examined and rejected
     -- Anytime TDs has no line to price, CFB rejects Rush Attempts. Since
     `map_stat_for` returns None for that AND for a stat nobody has looked at,
     both landed in the gap list the agent is handed. 7,954 rows across 79
     stats were re-presented every morning, so the agent spent its runs
     re-arguing decisions it had written itself.

  2. THE HEADLINE NUMBER COULD NOT SHOW THE WORK. It divides by the whole
     board, and 61% of the board is in leagues `LEAGUES` does not configure at
     all (SOCCER alone is 20,548 rows). Mapping three small stats moves it by
     less than the one decimal place the commit message printed.

The fix for both is to count the three states separately and to lead with the
ROW delta, which is an integer and cannot round to invisible.
"""

import pytest

from run import coverage_audit as ca


# --------------------------------------------- adjudicated is not a gap

def _board(monkeypatch, rows, stat_maps):
    """Stand in for the `board` table and the league stat_maps."""
    class _Cur:
        def __init__(self, data):
            self._data = data

        def fetchall(self):
            return self._data

    class _Con:
        def execute(self, _sql):
            return _Cur([{"league": lg, "stat": st, "n": n}
                         for lg, st, n in rows])

    monkeypatch.setattr("shared.db.connect", lambda *a, **k: _Con())
    import batch_pickem.league_markets as lm
    monkeypatch.setattr(
        lm, "LEAGUES",
        {lg: {"stat_map": m, "sport_key": f"k_{lg.lower()}"}
         for lg, m in stat_maps.items()})

    def map_stat_for(league, stat):
        return (stat_maps.get(league) or {}).get((stat or "").strip().lower())

    monkeypatch.setattr(lm, "map_stat_for", map_stat_for)


def test_a_rejected_stat_is_not_offered_as_work(monkeypatch):
    """`anytime tds` is PRESENT and None -- examined and refused. It must not
    reappear as something to map."""
    _board(monkeypatch,
           [("NFL", "Rush Yards", 100), ("NFL", "Anytime TDs", 400),
            ("NFL", "Brand New Stat", 50)],
           {"NFL": {"rush yards": "player_rush_yds", "anytime tds": None}})

    cov = ca.board_gaps()

    assert [g["stat"] for g in cov["NFL"]["gaps"]] == ["Brand New Stat"]
    assert [g["stat"] for g in cov["NFL"]["adjudicated_stats"]] == ["Anytime TDs"]
    assert cov["NFL"]["adjudicated"] == 400


def test_the_two_kinds_of_unmapped_are_counted_apart(monkeypatch):
    _board(monkeypatch,
           [("NFL", "Rush Yards", 100), ("NFL", "Anytime TDs", 400),
            ("NFL", "Brand New Stat", 50)],
           {"NFL": {"rush yards": "player_rush_yds", "anytime tds": None}})

    e = ca.board_gaps()["NFL"]

    assert (e["mapped"], e["adjudicated"], e["total"]) == (100, 400, 550)
    # unmapped is still EVERYTHING unmapped -- adjudicated is a subset of it,
    # not a fourth bucket, or the totals stop adding up.
    assert e["unmapped"] == 450


def test_coverage_of_mappable_excludes_what_nobody_will_map(monkeypatch):
    """The honest denominator for judging a run: 100 of 150 reachable rows,
    not 100 of 550."""
    _board(monkeypatch,
           [("NFL", "Rush Yards", 100), ("NFL", "Anytime TDs", 400),
            ("NFL", "Brand New Stat", 50)],
           {"NFL": {"rush yards": "player_rush_yds", "anytime tds": None}})

    e = ca.board_gaps()["NFL"]

    assert e["coverage"] == pytest.approx(100 / 550, abs=1e-4)
    assert e["coverage_of_mappable"] == pytest.approx(100 / 150, abs=1e-4)


def test_a_league_with_no_stat_map_has_no_adjudications(monkeypatch):
    """SOCCER is 20,548 board rows and is not in LEAGUES at all. Every row is a
    genuine gap -- nothing there has been examined, so nothing is adjudicated,
    and `.get()` on a missing league must not raise."""
    _board(monkeypatch, [("SOCCER", "Shots", 6736)], {})

    e = ca.board_gaps()["SOCCER"]

    assert e["adjudicated"] == 0
    assert [g["stat"] for g in e["gaps"]] == ["Shots"]


# --------------------------------------------- the run says what it did

@pytest.mark.parametrize("before_rows,after_rows,expected", [
    (14_838, 15_764, "+926 rows mapped"),
    (14_838, 14_838, "0 new rows mapped"),
    (14_838, 14_000, "-838 rows mapped (COVERAGE WENT DOWN)"),
])
def test_the_commit_subject_leads_with_the_row_delta(before_rows, after_rows,
                                                     expected):
    """Reconstructed exactly as main() builds it. The percentage stays for
    context and the delta leads, because `git log --oneline` is where a week of
    no-op runs has to be visible."""
    gained = after_rows - before_rows
    headline = (f"+{gained} rows mapped" if gained > 0
                else "0 new rows mapped" if gained == 0
                else f"{gained} rows mapped (COVERAGE WENT DOWN)")

    assert headline == expected


def test_the_commit_message_is_built_from_the_row_delta():
    """Asserted on the source rather than by running a push: the headline has
    to reach the SUBJECT line, which is the only part `git log --oneline`
    shows, and a future edit that moves it into the body would pass every
    behavioural test here."""
    import inspect

    # The commit lives in _main; main() is the runlog wrapper around it.
    src = inspect.getsource(ca._main)
    i = src.index('"[auto] coverage audit:')

    assert "{headline}" in src[i:i + 120], \
        "the row delta left the commit subject"
    assert "rows_gained=gained" in src, "the delta never reaches the run log"


def test_a_snapshot_can_be_read_off_a_packet_without_touching_the_board():
    """The run is judged against the board the AGENT SAW, and the gate tests
    stub the packet rather than standing up a board table."""
    snap = ca._snapshot_of({"board_total_rows": 550,
                            "board_mapped_rows": 100,
                            "board_adjudicated_rows": 400})

    assert snap["mapped_rows"] == 100
    assert snap["pct"] == pytest.approx(100 / 550, abs=1e-4)
    assert snap["pct_of_mappable"] == pytest.approx(100 / 150, abs=1e-4)


def test_an_empty_packet_does_not_divide_by_zero():
    snap = ca._snapshot_of({})

    assert snap == {"pct": 0.0, "pct_of_mappable": 0.0, "mapped_rows": 0,
                    "total_rows": 0, "adjudicated_rows": 0}
