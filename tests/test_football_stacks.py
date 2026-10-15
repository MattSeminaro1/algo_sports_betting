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
