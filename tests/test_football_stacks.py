"""shared/correlations.football_stacks: same-team lift by football role pair.

Measured 2026-10-15: QB x receiving 1.12-1.17 in NFL and CFB, both directions,
both halves; QB x rushing ~0.93. These tests pin the mechanics on synthetic
graded legs -- the real numbers live in docs/FINDINGS.md.
"""

from __future__ import annotations

import random

from shared import correlations, db, outcomestore  # noqa: F401 -- registers graded_legs


def _leg(pid, game, date, player, team, stat, hit):
    return (pid, game, player, stat.lower(), "NFL", player, team, stat, 0.5,
            "standard", float(hit), "espn", hit, 0, f"{date}T17:00:00Z", date,
            1.0, 2.0, None)


def _load(rows):
    con = db.connect()
    with db.write_lock:
        con.executemany("INSERT INTO graded_legs VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        con.commit()


def _season(qb_wr_together: bool, games: int = 60):
    rng = random.Random(3)
    rows = []
    for g in range(games):
        date = f"2026-{9 + g // 30:02d}-{1 + g % 28:02d}"
        qb = rng.random() < 0.5
        wr = qb if qb_wr_together and rng.random() < 0.8 else rng.random() < 0.5
        rb = rng.random() < 0.5
        gid = f"g{g}"
        rows += [_leg(f"{gid}a", gid, date, "qb", "T", "Pass Yards", int(qb)),
                 _leg(f"{gid}b", gid, date, "wr", "T", "Receiving Yards", int(wr)),
                 _leg(f"{gid}c", gid, date, "rb", "T", "Rush Yards", int(rb))]
    return rows


def test_roles():
    assert correlations.football_role("Pass Yards") == "qb"
    assert correlations.football_role("Receptions") == "receiving"
    assert correlations.football_role("Rush Attempts") == "rushing"
    assert correlations.football_role("Fantasy Score") is None


def test_a_real_stack_is_found_and_replicates():
    _load(_season(qb_wr_together=True))
    rows = {r["pair"]: r for r in correlations.football_stacks("NFL")}
    stack = rows[("qb", "receiving")]
    assert stack["games"] == 60
    assert stack["lift_over"] > 1.3 and stack["replicates_over"]
    assert stack["lift_under"] > 1.3 and stack["replicates_under"]


def test_independent_roles_do_not_claim_to_replicate():
    _load(_season(qb_wr_together=False))
    rows = {r["pair"]: r for r in correlations.football_stacks("NFL")}
    assert not (rows[("qb", "receiving")]["replicates_over"]
                and rows[("qb", "receiving")]["lift_over"] > 1.2)


def test_thin_samples_are_withheld():
    _load(_season(qb_wr_together=True, games=10))
    assert correlations.football_stacks("NFL") == []


def test_after_keeps_only_later_games():
    """The forward record must not see the games the prior was measured on."""
    rows = _season(qb_wr_together=True)            # 2026-09-01 .. 2026-10-28
    _load(rows)
    later = [r for r in rows if r[15] > "2026-09-15"]
    got = {r["pair"]: r for r in
           correlations.football_stacks("NFL", min_games=1, after="2026-09-15")}
    assert got[("qb", "receiving")]["games"] == len({r[1] for r in later})


def test_a_single_date_sample_is_kept_without_halves():
    _load([_leg("x1", "g1", "2026-10-18", "qb", "T", "Pass Yards", 1),
           _leg("x2", "g1", "2026-10-18", "wr", "T", "Receptions", 1)])
    (row,) = correlations.football_stacks("NFL", min_games=1)
    assert row["games"] == 1 and row["halves_over"] == (None, None)
    assert not row["replicates_over"] and not row["replicates_under"]


def test_forward_lists_every_prior_even_with_no_games():
    _load(_season(qb_wr_together=True, games=30))  # all in September
    out = correlations.football_forward()
    assert {(r["league"], r["pair"]) for r in out} == set(
        correlations.MEASURED_2026_10_15)
    assert all(r["games"] == 0 and r["lift_over"] is None for r in out)


def test_forward_counts_a_game_after_the_cutoff():
    _load([_leg("y1", "g9", "2026-10-19", "qb", "T", "Pass Yards", 1),
           _leg("y2", "g9", "2026-10-19", "wr", "T", "Receptions", 0),
           _leg("y3", "g8", "2026-10-12", "qb", "T", "Pass Yards", 1),
           _leg("y4", "g8", "2026-10-12", "wr", "T", "Receptions", 1)])
    nfl = {r["pair"]: r for r in correlations.football_forward()
           if r["league"] == "NFL"}
    assert nfl[("qb", "receiving")]["games"] == 1
    assert nfl[("qb", "receiving")]["measured_over"] == 1.127
