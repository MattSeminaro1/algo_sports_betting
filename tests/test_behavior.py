"""How the betting behaved, and the coverage trap that would fake it.

The load-bearing test here is the coverage one. `transactions` and `entries`
come from different scrapes and stop on different days, so relating them
without clipping produces a run of deposits against zero betting -- which
reads as a behaviour change at exactly the point the data ends.
"""

import pytest

from research import behavior
from shared import db


def entry(eid, ts, bet=1000, won=0, result="lost"):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO entries(
                 entry_id, result, parlay_count, sport, amount_bet_cents,
                 amount_won_cents, amount_to_win_cents, created_at, created_ts,
                 first_settled_at, settled, ingest_ts)
               VALUES(?,?,3,'MLB',?,?,6000,?,?,?,1,0)""",
            (eid, result, bet, won, _iso(ts), ts, None))
        db.connect().commit()


def settled_entry(eid, ts, lag_h):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO entries(
                 entry_id, result, parlay_count, amount_bet_cents,
                 amount_won_cents, created_at, created_ts, first_settled_at,
                 settled, ingest_ts)
               VALUES(?,'lost',3,1000,0,?,?,?,1,0)""",
            (eid, _iso(ts), ts, _iso(ts + lag_h * 3600)))
        db.connect().commit()


def deposit(tid, ts, cents=2000):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO transactions(
                 txn_id, kind, amount_cents, created_at, ts, ingest_ts)
               VALUES(?,'deposit',?,?,?,0)""", (tid, cents, _iso(ts), ts))
        db.connect().commit()


def _iso(ts):
    import datetime
    return datetime.datetime.fromtimestamp(
        ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


BASE = 1_780_000_000.0
H = 3600.0


# ------------------------------------------------------------- the coverage trap

def test_deposits_past_the_last_entry_are_excluded_not_counted_as_zero():
    """The artifact this module exists to avoid.

    Transactions run past entries. Left in, every recent deposit reports zero
    prior betting and the page shows a sudden run of funding with no bets --
    a scrape gap wearing the costume of a behaviour change.
    """
    entry("e1", BASE)
    deposit("d1", BASE + 1 * H)        # inside coverage
    deposit("d2", BASE + 100 * H)      # past the last entry
    deposit("d3", BASE + 200 * H)

    d = behavior.deposit_context()
    assert len(d["deposits"]) == 1
    assert d["dropped_beyond_coverage"] == 2
    assert "scrape gap" in d["note"]


def test_coverage_reports_the_lag_between_the_two_sources():
    entry("e1", BASE)
    deposit("d1", BASE + 49 * H)
    cov = behavior.coverage()
    assert cov["ok"] is True
    assert cov["lag_h"] == pytest.approx(49.0)
    assert "49h before" in cov["why"]


def test_coverage_is_honest_when_a_side_is_empty():
    entry("e1", BASE)
    cov = behavior.coverage()
    assert cov["ok"] is False
    assert cov["transactions"] == 0


def test_nothing_is_dropped_when_the_sources_line_up():
    entry("e1", BASE)
    entry("e2", BASE + 100 * H)
    deposit("d1", BASE + 50 * H)
    d = behavior.deposit_context()
    assert d["dropped_beyond_coverage"] == 0
    assert d["note"] == ""


# ------------------------------------------------------------------- staking

def test_rising_stakes_after_a_loss_are_named():
    # loss, then a big bet; win, then a small one.
    entry("a", BASE + 1 * H, bet=1000, won=0)          # loss
    entry("b", BASE + 2 * H, bet=5000, won=30000)      # big bet, wins
    entry("c", BASE + 3 * H, bet=1000, won=0)          # small bet after a win
    entry("d", BASE + 4 * H, bet=5000, won=0)          # big bet after a loss
    s = behavior.staking()
    assert s["after_loss"]["mean_cents"] > s["after_win"]["mean_cents"]
    assert s["pattern"] == "stakes rise after a loss"


def test_falling_stakes_after_a_loss_are_named_too():
    entry("a", BASE + 1 * H, bet=5000, won=0)
    entry("b", BASE + 2 * H, bet=1000, won=6000)
    entry("c", BASE + 3 * H, bet=5000, won=0)
    entry("d", BASE + 4 * H, bet=1000, won=0)
    s = behavior.staking()
    assert s["pattern"] == "stakes fall after a loss"


def test_a_flat_staker_is_not_accused_of_a_pattern():
    for i in range(10):
        entry(f"e{i}", BASE + i * H, bet=1000,
              won=6000 if i % 2 == 0 else 0)
    s = behavior.staking()
    assert s["pattern"] == "stake is flat regardless of the previous result"
    assert s["diff_cents"] == 0


def test_the_first_entry_has_no_previous_result():
    entry("only", BASE, bet=1000)
    s = behavior.staking()
    assert s["n"] == 1
    assert s["after_win"] is None and s["after_loss"] is None


def test_a_partial_win_that_lost_money_counts_as_a_loss():
    """`won > bet` is the test, not the result label.

    A partial_win returning less than the stake is money lost, and calling it
    a win would put the following entry in the wrong bucket.
    """
    entry("a", BASE + 1 * H, bet=5000, won=1500, result="partial_win")
    entry("b", BASE + 2 * H, bet=3000, won=0)
    s = behavior.staking()
    assert s["after_loss"]["n"] == 1 and s["after_win"] is None


# ------------------------------------------------------------ the null baseline

def test_a_share_is_reported_against_the_rate_it_would_hit_anyway():
    """47% of deposits after a loss means nothing without the base rate."""
    for i in range(40):
        entry(f"e{i}", BASE + i * H, bet=1000, won=6000 if i % 2 else 0)
    for i in range(30):
        deposit(f"d{i}", BASE + (i + 0.5) * H)
    d = behavior.deposit_context()
    assert d["baseline_losing_share"] is not None
    assert d["verdict"] and "baseline" in d["verdict"]


def test_a_small_sample_refuses_to_call_it():
    for i in range(6):
        entry(f"e{i}", BASE + i * H, bet=1000, won=0)
    for i in range(3):
        deposit(f"d{i}", BASE + (i + 0.5) * H)
    d = behavior.deposit_context()
    assert "too few" in d["verdict"]


# ------------------------------------------------------------------- funding

def test_funding_describes_the_operating_mode():
    for i in range(10):
        deposit(f"d{i}", BASE + i * 24 * H, cents=1000 * (i + 1))
    f = behavior.funding()
    assert f["n"] == 10
    assert f["total_cents"] == sum(1000 * (i + 1) for i in range(10))
    assert f["min_cents"] == 1000 and f["max_cents"] == 10000
    assert f["span_days"] == pytest.approx(9.0, abs=0.1)


def test_funding_on_an_empty_ledger():
    assert behavior.funding() == {"n": 0}


# ---------------------------------------------------------------- settle lag

def test_settle_lag_uses_first_settled_not_last_touched():
    settled_entry("a", BASE, lag_h=4)
    settled_entry("b", BASE + H, lag_h=6)
    settled_entry("c", BASE + 2 * H, lag_h=30)
    lag = behavior.settle_lag()
    assert lag["n"] == 3
    assert lag["median_h"] == pytest.approx(6.0, abs=0.1)
    assert lag["max_h"] == pytest.approx(30.0, abs=0.1)


def test_a_negative_lag_is_dropped_rather_than_averaged_in():
    """Settled before placed is a clock artifact, not a fast payout."""
    settled_entry("good", BASE, lag_h=4)
    settled_entry("bad", BASE + H, lag_h=-10)
    assert behavior.settle_lag()["n"] == 1


def test_settle_lag_with_nothing_settled():
    assert behavior.settle_lag() == {"n": 0}
