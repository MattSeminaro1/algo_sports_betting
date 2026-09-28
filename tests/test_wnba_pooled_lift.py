"""The WNBA correlation provider must pool its lifts, and must not rank by noise.

WHAT WENT WRONG. The provider took each teammate pair's OWN shrunk lift and then
`sort(key=lift, reverse=True)`, returning the top 6. On 2026-09-27 that produced
a "lift 1.66x (39 games)" pair as the report's #1 play at +87% EV.

Two things were wrong with that number and a third with the pipeline:

  * Pair-specific lifts do not replicate. Split-half reliability r = +0.027,
    measured on 4,543 MLB teammate pairs -- batch_pickem/corr_bets.py already
    acts on this finding and pools; the provider did not.
  * Sorting by it SELECTS the maximum of a noise distribution. Pooled over the
    2,102 teammate pairs on that board the lift is 0.998x, and not one pair
    reached 1.66x.
  * The "39 games" could not have come from graded history: the archive holds 34
    distinct WNBA games in total.

And separately: whole-number lines such as `Rebounds 7` carried no push rate, so
a leg that can void was priced as win-or-lose while the report claimed
"pushable legs: 0/603".
"""

import pytest

from batch_pickem import corr_providers as cp


@pytest.fixture(autouse=True)
def clear_pool_cache():
    """The pooled average is over ONE board, so it must not leak between runs."""
    cp._pooled_cache.clear()
    yield
    cp._pooled_cache.clear()


def _row(player, team, stat, line):
    return {"league": "WNBA", "player_display_name": player, "player_team": team,
            "stat_type": stat, "line_score": line, "tier": "standard"}


class FakeWNBA(cp.WNBAProvider):
    """The real provider with the network replaced by a supplied game log."""

    def __init__(self, logs):
        self._fake = logs

    def _logs(self):
        return self._fake


def _series(values):
    return {f"g{i}": v for i, v in enumerate(values)}


# ------------------------------------------------------------------ pooling

N_GAMES = 60


def _pts_log(hits: list[bool]) -> dict:
    """A game log whose PTS clears a 5.0 line exactly on the `hits` games."""
    return {f"g{i}": {"PTS": 10 if h else 0, "REB": 0, "AST": 0, "FG3M": 0,
                      "STL": 0, "BLK": 0, "TOV": 0}
            for i, h in enumerate(hits)}


def _board_with_one_extreme_pair():
    """Nine same-team pairs on one stat combination.

    Team 0's pair moved together in EVERY game -- the shape that produced the
    1.66x on 2026-09-27. The other eight are modestly correlated, so the pooled
    average clears the 1.05 floor and picks are actually returned.

    THE FIXTURE HAS TO RETURN PICKS OR THE TEST PROVES NOTHING. The first
    version of this produced a pooled lift of 1.039, everything was filtered
    out, and the assertions ran over an empty list -- so they passed with the
    bug deliberately reintroduced. Verified below by asserting the pool clears
    the floor before asserting anything about it.
    """
    logs, rows = {}, []
    a_hits = [i % 2 == 0 for i in range(N_GAMES)]          # 30 of 60
    for t in range(9):
        if t == 0:
            b_hits = list(a_hits)                           # perfect overlap
        else:
            # 30 hits, 18 of them overlapping a -> raw joint 0.30 vs 0.25
            b_hits = [(i % 2 == 0 and i < 36) or (i % 2 == 1 and i >= 37)
                      for i in range(N_GAMES)]
        logs[cp.name_key(f"A{t}")] = _pts_log(a_hits)
        logs[cp.name_key(f"B{t}")] = _pts_log(b_hits)
        rows += [_row(f"A{t}", f"T{t}", "points", 5.0),
                 _row(f"B{t}", f"T{t}", "points", 5.0)]
    return logs, rows


def test_one_extreme_pair_cannot_set_its_own_lift():
    """THE WHOLE POINT. A pair that moved together every game must not be
    priced on that fact -- it is priced on the average of its stat
    combination, which is what replicates."""
    logs, rows = _board_with_one_extreme_pair()
    prov = FakeWNBA(logs)

    pooled, n_pairs = prov._pooled_lift(logs, rows, "points", "points")
    assert pooled > 1.05, "fixture produces no picks; the test would be vacuous"
    assert n_pairs >= cp.MIN_POOLED_PAIRS

    picks = prov.top_pairs(rows, "2026-09-28")
    assert picks, "fixture produces no picks; the test would be vacuous"

    # Every pair of this combination is priced at the SAME pooled lift...
    assert len({p.lift for p in picks}) == 1, \
        "pairs were priced at their own lifts, not the pooled one"
    # ...and that price is well below what the extreme pair measured alone.
    extreme = max(p.measured_lift for p in picks)
    assert extreme > pooled + 0.2, "fixture's extreme pair is not extreme"
    assert picks[0].lift == pooled


def test_ranking_does_not_select_the_luckiest_pair():
    """`sort(key=lift, reverse=True)` on a per-pair lift put the maximum of a
    noise distribution at the top of the report. With pooling, the top pick's
    price must not be the extreme pair's own measurement."""
    logs, rows = _board_with_one_extreme_pair()

    picks = FakeWNBA(logs).top_pairs(rows, "2026-09-28")

    assert picks
    # No pick anywhere is priced at the board's most extreme per-pair
    # measurement. The fixture's extreme pair measures ~1.667x, which is what
    # the report printed on 2026-09-27.
    worst = max(p.measured_lift for p in picks)
    assert all(p.lift < worst for p in picks), \
        "a pick was priced at the most extreme per-pair lift on the board"


def test_the_pairs_own_measurement_is_kept_for_display_only():
    """Reported so the gap against the pooled value is visible, never priced --
    the same thing corr_bets.py does for MLB team stacks."""
    assert "measured_lift" in cp.PairPick.__dataclass_fields__
    assert "measured_n" in cp.PairPick.__dataclass_fields__


def test_too_few_pairs_prices_as_independent():
    """Below the floor the honest lift is 1.0x -- priced independent rather
    than a number derived from three pairs."""
    logs = {
        cp.name_key("A"): {f"g{i}": {"PTS": 10, "REB": 0, "AST": 0, "FG3M": 0,
                                     "STL": 0, "BLK": 0, "TOV": 0}
                           for i in range(20)},
        cp.name_key("B"): {f"g{i}": {"PTS": 10, "REB": 0, "AST": 0, "FG3M": 0,
                                     "STL": 0, "BLK": 0, "TOV": 0}
                           for i in range(20)},
    }
    prov = FakeWNBA(logs)
    rows = [_row("A", "T", "points", 5.0), _row("B", "T", "points", 5.0)]

    lift, n = prov._pooled_lift(logs, rows, "points", "points")

    assert lift == 1.0, "a lift was invented from one pair"
    assert n < cp.MIN_POOLED_PAIRS


def test_a_pooled_lift_at_one_returns_no_picks():
    """What the real board does: pooled ~1.0x means there is no edge to find,
    and returning nothing is the correct output rather than a failure."""
    logs = {}
    rows = []
    for t in range(12):
        # Deliberately anti-correlated: one hits when the other does not.
        logs[cp.name_key(f"A{t}")] = {
            f"g{i}": {"PTS": 10 if i % 2 == 0 else 0, "REB": 0, "AST": 0,
                      "FG3M": 0, "STL": 0, "BLK": 0, "TOV": 0}
            for i in range(20)}
        logs[cp.name_key(f"B{t}")] = {
            f"g{i}": {"PTS": 0 if i % 2 == 0 else 10, "REB": 0, "AST": 0,
                      "FG3M": 0, "STL": 0, "BLK": 0, "TOV": 0}
            for i in range(20)}
        rows += [_row(f"A{t}", f"T{t}", "points", 5.0),
                 _row(f"B{t}", f"T{t}", "points", 5.0)]

    picks = FakeWNBA(logs).top_pairs(rows, "2026-09-28")

    assert picks == [], "a negative pooled lift still produced picks"


def test_the_cache_is_keyed_on_the_stat_combination_both_ways_round():
    """points+rebounds and rebounds+points are one combination, not two."""
    logs = {}
    rows = []
    for t in range(10):
        logs[cp.name_key(f"A{t}")] = {
            f"g{i}": {"PTS": 10, "REB": 4, "AST": 0, "FG3M": 0, "STL": 0,
                      "BLK": 0, "TOV": 0} for i in range(20)}
        logs[cp.name_key(f"B{t}")] = {
            f"g{i}": {"PTS": 10, "REB": 4, "AST": 0, "FG3M": 0, "STL": 0,
                      "BLK": 0, "TOV": 0} for i in range(20)}
        rows += [_row(f"A{t}", f"T{t}", "points", 5.0),
                 _row(f"B{t}", f"T{t}", "rebounds", 2.0)]

    prov = FakeWNBA(logs)
    forward = prov._pooled_lift(logs, rows, "points", "rebounds")
    backward = prov._pooled_lift(logs, rows, "rebounds", "points")

    assert forward == backward


# --------------------------------------------------------------------- push

@pytest.mark.parametrize("line,expected_nonzero", [
    (7.0, True),     # whole number: can land exactly
    (7.5, False),    # half point: cannot
])
def test_only_whole_number_lines_carry_a_push_rate(line, expected_nonzero):
    prov = FakeWNBA({})
    series = _series([7, 7, 8, 6, 7, 9, 5, 7])

    rate = prov._push_rate(series, line, "rebounds")

    assert (rate > 0) is expected_nonzero


def test_the_push_rate_is_measured_not_assumed():
    """The provider is already holding the series it took the lift from, so
    there is no reason to fall back to a board median here."""
    prov = FakeWNBA({})
    series = _series([7, 7, 1, 1])      # lands on 7 exactly half the time

    assert prov._push_rate(series, 7.0, "rebounds") == 0.5


def test_a_pushable_pair_is_flagged():
    logs = {}
    rows = []
    for t in range(10):
        # REB lands exactly on 7 often, so a 7.0 line pushes.
        logs[cp.name_key(f"A{t}")] = {
            f"g{i}": {"PTS": 0, "REB": 7 if i % 2 else 12, "AST": 0,
                      "FG3M": 0, "STL": 0, "BLK": 0, "TOV": 0}
            for i in range(20)}
        logs[cp.name_key(f"B{t}")] = {
            f"g{i}": {"PTS": 0, "REB": 7 if i % 2 else 12, "AST": 0,
                      "FG3M": 0, "STL": 0, "BLK": 0, "TOV": 0}
            for i in range(20)}
        rows += [_row(f"A{t}", f"T{t}", "rebounds", 7.0),
                 _row(f"B{t}", f"T{t}", "rebounds", 7.0)]

    prov = FakeWNBA(logs)
    # Checked on the field directly: whether any pick survives the lift floor
    # depends on the fixture's correlation, and the push rate is the assertion.
    assert prov._push_rate(prov._series(logs, "A0", "rebounds"), 7.0,
                           "rebounds") > 0


def test_pushable_is_true_when_either_leg_can_push():
    assert cp.PairPick("WNBA", "same-team", 1.1, 9, 0.27, "a", "b", "T",
                       a_push=0.1).pushable
    assert cp.PairPick("WNBA", "same-team", 1.1, 9, 0.27, "a", "b", "T",
                       b_push=0.1).pushable
    assert not cp.PairPick("WNBA", "same-team", 1.1, 9, 0.27, "a", "b",
                           "T").pushable
