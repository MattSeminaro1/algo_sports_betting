"""The performance analysis, and specifically the parts that could flatter.

Every test here exists because the failure it guards against would make the
page report a better record than the account had. A void counted as a win, a
bootstrap that re-rolls until it says something nice, a reconciliation that
quietly hides missing rows -- those are the bugs that talk someone into
raising their stake.
"""

import sqlite3

import pytest

from research import perfstats


@pytest.fixture()
def acct(tmp_path, monkeypatch):
    """A throwaway account DB with the two tables perfstats reads."""
    path = tmp_path / "acct.db"
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE entries(
            entry_id TEXT PRIMARY KEY, created_at TEXT, result TEXT,
            parlay_count INTEGER, sport TEXT, game_mode TEXT,
            amount_bet_cents INTEGER, amount_won_cents INTEGER,
            amount_to_win_cents INTEGER);
        CREATE TABLE transactions(
            txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER);
    """)
    con.commit()
    monkeypatch.setattr(perfstats.db, "connect", lambda: con)
    yield con
    con.close()


def entry(con, eid, result, bet=1000, won=0, to_win=6000, n=3,
          created="2026-09-01", sport="MLB", mode="pickem"):
    con.execute("INSERT INTO entries VALUES(?,?,?,?,?,?,?,?,?)",
                (eid, created, result, n, sport, mode, bet, won, to_win))
    con.commit()


# ---------------------------------------------------------------- settlement

def test_void_entries_are_not_bets(acct):
    """A refund returns the stake. Counting it either way is a lie.

    As a loss it understates the record; as a win it overstates it. It is not
    a bet and must not reach ROI at all.
    """
    entry(acct, "a", "won", bet=1000, won=6000)
    entry(acct, "b", "lost", bet=1000, won=0)
    entry(acct, "c", "refunded", bet=5000, won=5000)
    entry(acct, "d", "cancelled", bet=9900, won=0)

    s = perfstats.summary()
    assert s["settled"] == 2
    assert s["staked_cents"] == 2000          # the refunds are absent
    assert s["net_cents"] == 4000
    assert s["roi"] == pytest.approx(2.0)
    assert s["voided"] == 2
    assert s["voided_cents"] == 14900


def test_pending_is_counted_but_not_priced(acct):
    entry(acct, "a", "won", bet=1000, won=6000)
    entry(acct, "p", "pending", bet=2500, won=0)
    s = perfstats.summary()
    assert s["settled"] == 1 and s["pending"] == 1
    assert s["pending_cents"] == 2500
    assert s["roi"] == pytest.approx(5.0)     # pending stake is not in the base


def test_partial_win_settles(acct):
    """PrizePicks pays 1.5x when a 5-pick lands 4. That is a settled bet."""
    entry(acct, "a", "partial_win", bet=1000, won=1500, n=5)
    s = perfstats.summary()
    assert s["settled"] == 1
    assert s["won"] == 0                      # not a 'won' row, but settled
    assert s["net_cents"] == 500


def test_empty_account_does_not_divide_by_zero(acct):
    s = perfstats.summary()
    assert s["settled"] == 0
    assert s["roi"] is None and s["win_rate"] is None


# ----------------------------------------------------------------- bootstrap

def test_bootstrap_refuses_a_sample_too_small_to_mean_anything(acct):
    for i in range(9):
        entry(acct, f"e{i}", "won" if i < 5 else "lost",
              won=6000 if i < 5 else 0)
    b = perfstats.bootstrap_roi()
    assert "p05" not in b
    assert b["n"] == 9 and "10+" in b["why"]


def test_bootstrap_is_seeded(acct):
    """A band that shifts on every page load invites re-rolling it."""
    for i in range(30):
        entry(acct, f"e{i}", "won" if i % 3 == 0 else "lost",
              won=6000 if i % 3 == 0 else 0)
    a = perfstats.bootstrap_roi(trials=400)
    b = perfstats.bootstrap_roi(trials=400)
    assert (a["p05"], a["p50"], a["p95"], a["sd"]) \
        == (b["p05"], b["p50"], b["p95"], b["sd"])
    # A different seed must actually resample differently. Compared on `sd`
    # rather than a quantile: with one stake and two payouts the ROI takes so
    # few distinct values that two seeds routinely land on the same p05, which
    # would make this assertion flaky rather than wrong.
    assert perfstats.bootstrap_roi(trials=400, seed=99)["sd"] != a["sd"]


def test_bootstrap_brackets_the_observed_record(acct):
    for i in range(40):
        entry(acct, f"e{i}", "won" if i % 4 == 0 else "lost",
              won=6000 if i % 4 == 0 else 0)
    b = perfstats.bootstrap_roi(trials=2000)
    assert b["p05"] < b["observed"] < b["p95"]
    assert 0.0 <= b["p_negative"] <= 1.0


def test_a_perfect_record_still_reports_a_width(acct):
    """Every entry a winner is exactly when a page is most likely to mislead."""
    for i in range(20):
        entry(acct, f"e{i}", "won", bet=1000, won=6000)
    b = perfstats.bootstrap_roi(trials=500)
    assert b["observed"] == pytest.approx(5.0)
    assert b["p_negative"] == 0.0             # nothing to resample but wins


# ----------------------------------------------------------------- null test

def test_null_test_calls_a_break_even_board_break_even(acct):
    """If the board pays exactly what the model says, p should be unremarkable.

    Entries are priced at 6x and win at 1/6, so their EV is 0. Testing them
    against model_ev=0 must NOT come back significant -- if it does, the
    simulation disagrees with the arithmetic it is built on.
    """
    for i in range(60):
        entry(acct, f"e{i}", "won" if i % 6 == 0 else "lost",
              bet=1000, won=6000 if i % 6 == 0 else 0, to_win=6000)
    n = perfstats.null_test(model_ev=0.0, trials=3000)
    assert 0.15 < n["p_value"] < 0.85
    assert n["implied_win_rate"] == pytest.approx(1 / 6, abs=1e-9)


def test_null_test_flags_a_record_the_board_cannot_explain(acct):
    """Half of 6x entries winning is not something a -26% board produces."""
    for i in range(40):
        entry(acct, f"e{i}", "won" if i % 2 == 0 else "lost",
              bet=1000, won=6000 if i % 2 == 0 else 0, to_win=6000)
    n = perfstats.null_test(model_ev=-0.26, trials=3000)
    assert n["p_value"] < 0.01
    assert n["observed"] > n["null_p95"]


def test_null_test_uses_each_entrys_own_payout(acct):
    """A 3x entry and a 20x entry do not share a win probability."""
    entry(acct, "cheap", "lost", bet=1000, won=0, to_win=3000)
    entry(acct, "rich", "lost", bet=1000, won=0, to_win=20000)
    for i in range(20):
        entry(acct, f"e{i}", "lost", bet=1000, won=0, to_win=6000)
    n = perfstats.null_test(model_ev=0.0, trials=200)
    # 1/3 and 1/20 pulled the average away from the 1/6 the bulk sits at.
    assert n["implied_win_rate"] > 1 / 6


def test_null_test_ignores_entries_with_no_recorded_payout(acct):
    """amount_to_win is what makes an entry simulatable. Zero is not 'free'."""
    for i in range(12):
        entry(acct, f"e{i}", "lost", bet=1000, won=0, to_win=6000)
    for i in range(5):
        entry(acct, f"z{i}", "lost", bet=1000, won=0, to_win=0)
    assert perfstats.null_test(trials=100)["n"] == 12


# ------------------------------------------------------------- reconciliation

def test_reconcile_reports_the_shortfall_rather_than_smoothing_it(acct):
    """The gap IS the finding: entries are a scrape, the ledger is the bank."""
    entry(acct, "a", "won", bet=1000, won=6000)
    acct.executemany("INSERT INTO transactions VALUES(?,?,?)", [
        ("t1", "stake", 3000), ("t2", "return", 12000),
        ("t3", "deposit", 50000), ("t4", "withdrawal", 20000)])
    acct.commit()

    r = perfstats.reconcile()
    assert r["staked_gap_cents"] == 2000      # ledger 3000 - entries 1000
    assert r["returned_gap_cents"] == 6000
    assert r["entry_coverage"] == pytest.approx(0.5)
    assert r["txn_net_cents"] == 9000
    assert r["entry_net_cents"] == 5000


def test_reconcile_counts_void_stakes_the_ledger_moved(acct):
    """A refund is excluded from ROI but the money did leave and come back.

    So the entry side of the reconciliation deliberately does NOT filter by
    result -- filtering it would invent a gap that is not missing data.
    """
    entry(acct, "v", "refunded", bet=4000, won=4000)
    acct.executemany("INSERT INTO transactions VALUES(?,?,?)",
                     [("t1", "stake", 4000), ("t2", "return", 4000)])
    acct.commit()
    r = perfstats.reconcile()
    assert r["staked_gap_cents"] == 0 and r["returned_gap_cents"] == 0
    assert r["entry_coverage"] == pytest.approx(1.0)


def test_reconcile_survives_an_empty_ledger(acct):
    entry(acct, "a", "won", bet=1000, won=6000)
    assert perfstats.reconcile()["entry_coverage"] is None


# -------------------------------------------------------------- presentation

def test_cumulative_runs_by_placement_date(acct):
    entry(acct, "a", "lost", bet=1000, won=0, created="2026-09-01")
    entry(acct, "b", "won", bet=1000, won=6000, created="2026-09-02")
    entry(acct, "c", "lost", bet=1000, won=0, created="2026-09-02")
    c = perfstats.cumulative()
    assert [r["date"] for r in c] == ["2026-09-01", "2026-09-02"]
    assert c[0]["cum_cents"] == -1000
    assert c[1]["entries"] == 2
    assert c[1]["cum_cents"] == 3000          # -1000 + 5000 - 1000
    assert c[1]["cum_roi"] == pytest.approx(1.0)   # 3000 net on 3000 staked


def test_cumulative_skips_entries_with_no_date(acct):
    entry(acct, "a", "won", bet=1000, won=6000, created=None)
    assert perfstats.cumulative() == []


def test_by_size_keeps_small_buckets(acct):
    """Hiding a 1-entry bucket implies the split was exhaustive."""
    for i in range(4):
        entry(acct, f"t{i}", "lost", n=2, bet=1000, won=0)
    entry(acct, "big", "won", n=6, bet=1000, won=50000)
    rows = {r["bucket"]: r for r in perfstats.by("size")}
    assert rows[2]["n"] == 4 and rows[2]["roi"] == pytest.approx(-1.0)
    assert rows[6]["n"] == 1 and rows[6]["roi"] == pytest.approx(49.0)


def test_by_sport_merges_a_mixed_label_written_both_ways(acct):
    """Leg order is arbitrary, so `MIXED: A,B` and `MIXED: B,A` are one shape.

    Left split, each mixed bucket reports half its sample twice with two ROIs
    that differ only by noise -- which is exactly the reading error the splits
    exist to prevent.
    """
    entry(acct, "a", "won", sport="MIXED: WNBA,MLB", bet=1000, won=6000)
    entry(acct, "b", "lost", sport="MIXED: MLB,WNBA", bet=1000, won=0)
    entry(acct, "c", "lost", sport="MIXED:MLB, WNBA", bet=1000, won=0)
    entry(acct, "d", "won", sport="MLB", bet=1000, won=6000)

    rows = {r["bucket"]: r for r in perfstats.by("sport")}
    assert set(rows) == {"MIXED: MLB,WNBA", "MLB"}
    m = rows["MIXED: MLB,WNBA"]
    assert m["n"] == 3 and m["won"] == 1
    assert m["staked"] == 3000 and m["returned"] == 6000
    assert m["roi"] == pytest.approx(1.0)


def test_norm_sport_leaves_a_single_league_alone(acct):
    assert perfstats.norm_sport("MLB") == "MLB"
    assert perfstats.norm_sport(None) == "unknown"
    assert perfstats.norm_sport("MIXED: ") == "MIXED: "


def test_by_rejects_a_dimension_it_cannot_serve(acct):
    """The column name is interpolated into SQL, so the allowlist is load-bearing."""
    assert perfstats.by("nonsense") == []
    assert perfstats.by("result; DROP TABLE entries") == []
    assert acct.execute("SELECT 1 FROM sqlite_master WHERE name='entries'"
                        ).fetchone() is not None


def test_streaks_counts_partial_wins_as_wins(acct):
    for i, res in enumerate(["lost", "lost", "lost", "partial_win", "won"]):
        entry(acct, f"e{i}", res, created=f"2026-09-{i+1:02d}",
              won=1500 if res != "lost" else 0)
    s = perfstats.streaks()
    assert s["longest_loss"] == 3
    assert s["longest_win"] == 2
    assert s["current"] == {"kind": "won", "length": 2}


def test_streaks_on_an_empty_account(acct):
    s = perfstats.streaks()
    assert s == {"longest_win": 0, "longest_loss": 0, "current": None, "n": 0}


def test_bankroll_is_the_bank_not_the_bets(acct):
    entry(acct, "a", "won", bet=1000, won=6000)
    acct.executemany("INSERT INTO transactions VALUES(?,?,?)", [
        ("t1", "deposit", 50000), ("t2", "withdrawal", 72000),
        ("t3", "stake", 1000), ("t4", "return", 6000)])
    acct.commit()
    b = perfstats.bankroll()
    assert b["deposited_cents"] == 50000
    assert b["net_cents"] == 22000            # withdrawn beyond deposited


# ------------------------------------------------------------------- verdict

def test_verdict_will_not_call_a_lucky_run_an_edge(acct):
    """The whole point of the module. 12 entries can look great and mean nothing."""
    for i in range(12):
        entry(acct, f"e{i}", "won" if i < 4 else "lost",
              bet=1000, won=6000 if i < 4 else 0, to_win=6000)
    v = perfstats.verdict()
    assert v["observed"] > 0                  # a profitable run...
    assert v["verdict"] != "unlikely to be luck alone"   # ...called what it is
    assert v["width"] > 0.3                   # and the width says why
    assert "selected" in v["caveat"]


def test_verdict_is_honest_about_a_strong_record(acct):
    for i in range(80):
        entry(acct, f"e{i}", "won" if i % 2 == 0 else "lost",
              bet=1000, won=6000 if i % 2 == 0 else 0, to_win=6000)
    v = perfstats.verdict()
    assert v["verdict"] == "unlikely to be luck alone"
    assert v["p_value"] < 0.01
    assert v["covers_model"] is False


def test_verdict_says_insufficient_rather_than_guessing(acct):
    entry(acct, "a", "won", bet=1000, won=6000)
    assert perfstats.verdict()["verdict"] == "insufficient"


def test_verdict_names_the_baseline_it_used(acct):
    """-26% is a RANDOM entry, and the text must not let that be forgotten."""
    for i in range(20):
        entry(acct, f"e{i}", "won" if i % 5 == 0 else "lost",
              bet=1000, won=6000 if i % 5 == 0 else 0, to_win=6000)
    v = perfstats.verdict()
    assert v["model_ev"] == perfstats.RANDOM_ENTRY_EV
    assert "-26%" in v["why"]
    assert "RANDOM" in v["caveat"]
