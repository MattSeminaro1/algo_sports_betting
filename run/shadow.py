"""Grade what the two recommenders SAID, against what actually happened.

    python -m run.shadow                 # the running scoreboard
    python -m run.shadow --slate 2026-09-25
    python -m run.shadow --legs          # every graded leg, one per line
    python -m run.shadow --csv > out.csv

PAPER TRADING WITH NO PAPER. Every leg here was already recorded by
run/compare_push.py at 17:20 each day, before the games were played, and
`graded_legs` says what happened afterwards. So this is a forward-looking
record scored after the fact -- the one kind of evaluation that cannot be
overfitted, because nothing was tuned on it.

That matters more than it sounds. With 88,000 graded legs it is always
possible to find a rule that backtests beautifully and is noise: this repo
already measured pair-specific correlation lifts at split-half r = 0.027 and
watched `max_by(line_edge)` maximise a metric by selecting the worst data. A
shadow log is immune to both, because the prediction was fixed before the
outcome existed.

WHAT IT ANSWERS that the comparison series cannot. `push_comparisons` records
that the batch and the app disagreed; it never says who was right. This joins
each recorded leg to its outcome, so "Elixir found 8 legs the batch missed"
finally comes with a hit rate attached.

LEGS, NOT ENTRIES, AND THAT IS A REAL LIMIT. The log stores legs bucketed by
agreement (agreed / conflict / batch_only / elixir_only), not grouped into the
2- and 3-leg entries they came from, so no parlay P&L can be reconstructed
from it. Leg hit rate is the honest thing to compare and needs far fewer
samples to say anything; entry P&L needs compare_push to record play
composition, which it does not yet.

CLUSTERED BY GAME. Legs inside one game are not independent -- a pitcher's
strikeouts and the opposing hitters' totals move together -- so a naive
binomial interval over legs would be far too narrow. Every interval here is
clustered on game_id, the same way every other measurement in this project is.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import sys

from shared import db
from shared.names import name_key

# The buckets compare_push records, and who to credit each one to. `agreed`
# counts for BOTH sides -- it is a leg they independently reached.
SOURCES = {
    "agreed": ("batch", "elixir"),
    "conflict": (),          # handled separately: they took opposite sides
    "batch_only": ("batch",),
    "elixir_only": ("elixir",),
}


def _graded_index(con) -> dict:
    """{(player_key, stat_key, line, game_date): row} for every graded leg."""
    idx = {}
    for r in con.execute(
            "SELECT player, stat_key, line, game_date, over_hit, is_push, "
            "value, game_id, league FROM graded_legs"):
        idx[(name_key(r["player"] or ""), (r["stat_key"] or "").lower(),
             r["line"], r["game_date"])] = r
    return idx


def _won(side: str, row) -> bool | None:
    """Did THIS side land? None for a push -- a refund is not a result."""
    if row["is_push"]:
        return None
    over_hit = bool(row["over_hit"])
    return over_hit if side == "Over" else not over_hit


def collect(slate: str | None = None) -> list[dict]:
    """Every recorded leg that can be graded, one row each."""
    con = db.connect()
    idx = _graded_index(con)

    sql = "SELECT run_ts, slate_date, legs_json FROM push_comparisons"
    args: tuple = ()
    if slate:
        sql += " WHERE slate_date = ?"
        args = (slate,)
    sql += " ORDER BY run_ts"

    # ONE VERDICT PER (slate, leg, source). compare_push runs more than once
    # some days -- there are four rows for 2026-09-23 alone -- and counting a
    # leg once per run would weight a day by how often it was sampled.
    seen: set = set()
    out: list[dict] = []

    for row in con.execute(sql, args):
        try:
            buckets = json.loads(row["legs_json"] or "{}")
        except (TypeError, ValueError):
            continue

        for bucket, legs in buckets.items():
            for leg in legs or []:
                key = (name_key(leg.get("player") or ""),
                       str(leg.get("stat") or "").lower(),
                       leg.get("line"), row["slate_date"])
                graded = idx.get(key)

                # A conflict is the one case where the two took OPPOSITE
                # sides, so it scores once for each of them, differently.
                if bucket == "conflict":
                    pairs = [("batch", leg.get("side")),
                             ("elixir", leg.get("elixir_side"))]
                else:
                    pairs = [(s, leg.get("side")) for s in SOURCES.get(bucket, ())]

                for source, side in pairs:
                    if not side:
                        continue
                    ident = (row["slate_date"], key, source, side)
                    if ident in seen:
                        continue
                    seen.add(ident)
                    out.append({
                        "slate": row["slate_date"],
                        "source": source,
                        "bucket": bucket,
                        "player": leg.get("player"),
                        "stat": leg.get("stat"),
                        "line": leg.get("line"),
                        "side": side,
                        "graded": graded is not None,
                        "won": _won(side, graded) if graded else None,
                        "actual": graded["value"] if graded else None,
                        "game_id": graded["game_id"] if graded else None,
                        "league": graded["league"] if graded else None,
                    })
    return out


def _rate(rows: list[dict]) -> tuple[float, float, int, int]:
    """(hit rate, 95% half-width, n legs, n games), clustered on game."""
    scored = [r for r in rows if r["won"] is not None]
    if not scored:
        return (float("nan"), float("nan"), 0, 0)

    by_game = collections.defaultdict(list)
    for r in scored:
        by_game[r["game_id"]].append(1 if r["won"] else 0)

    means = [sum(v) / len(v) for v in by_game.values()]
    g = len(means)
    rate = sum(1 for r in scored if r["won"]) / len(scored)
    if g < 3:
        return (rate, float("nan"), len(scored), g)
    m = sum(means) / g
    var = sum((x - m) ** 2 for x in means) / (g - 1)
    return (rate, 1.96 * math.sqrt(var / g), len(scored), g)


def report(rows: list[dict]) -> None:
    total = len(rows)
    graded = [r for r in rows if r["graded"]]
    scored = [r for r in graded if r["won"] is not None]
    pushes = len(graded) - len(scored)

    print(f"recorded legs {total:4}   graded {len(graded):4}   "
          f"scored {len(scored):4}   pushes {pushes}")
    if total and not graded:
        print("\nnothing is gradeable yet -- outcomes arrive the morning after "
              "the slate, via settle_outcomes and settle_espn.")
        return
    if not scored:
        return

    print(f"\n{'source':9}{'legs':>6}{'games':>7}{'hit rate':>10}{'+/-':>8}   "
          f"needs 0.550 for a 3-pick, 0.577 for a 2-pick")
    for src in ("batch", "elixir"):
        sel = [r for r in scored if r["source"] == src]
        if not sel:
            continue
        rate, hw, n, g = _rate(sel)
        flag = ""
        if not math.isnan(hw):
            if rate - hw > 0.55:
                flag = "   <- clears a 3-pick"
            elif rate + hw < 0.50:
                flag = "   <- worse than a coin flip"
        print(f"{src:9}{n:>6}{g:>7}{rate:>10.3f}{hw:>8.3f}{flag}")

    # WHERE THEY DIFFERED is the whole point of the series: "Elixir found 8
    # legs the batch missed" only means something once those legs are scored.
    print(f"\n{'bucket':14}{'source':9}{'legs':>6}{'games':>7}{'hit rate':>10}")
    for bucket in ("agreed", "conflict", "batch_only", "elixir_only"):
        for src in ("batch", "elixir"):
            sel = [r for r in scored
                   if r["bucket"] == bucket and r["source"] == src]
            if not sel:
                continue
            rate, _hw, n, g = _rate(sel)
            print(f"{bucket:14}{src:9}{n:>6}{g:>7}{rate:>10.3f}")

    ungraded = [r for r in rows if not r["graded"]]
    if ungraded:
        by_slate = collections.Counter(r["slate"] for r in ungraded)
        print(f"\nnot gradeable: {len(ungraded)} leg(s) "
              f"{dict(sorted(by_slate.items()))}")
        print("  a leg is ungradeable when its league has no outcome feed "
              "(only MLB, NFL, CFB, NBA, WNBA and NHL are covered) or its "
              "game has not settled yet.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--slate", help="one YYYY-MM-DD")
    ap.add_argument("--legs", action="store_true", help="print every leg")
    ap.add_argument("--csv", action="store_true")
    a = ap.parse_args()

    rows = collect(a.slate)

    if a.csv:
        w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0].keys())) \
            if rows else None
        if w:
            w.writeheader()
            w.writerows(rows)
        return 0

    if a.legs:
        print(f"{'slate':12}{'source':8}{'bucket':13}{'player':22}"
              f"{'pick':26}{'result':>8}{'actual':>8}")
        for r in sorted(rows, key=lambda x: (x["slate"], x["source"])):
            pick = f"{r['side']} {r['line']} {r['stat']}"
            res = "-" if r["won"] is None else ("WON" if r["won"] else "lost")
            if r["graded"] and r["won"] is None:
                res = "push"
            print(f"{r['slate']:12}{r['source']:8}{r['bucket']:13}"
                  f"{str(r['player'])[:21]:22}{pick[:25]:26}{res:>8}"
                  f"{'' if r['actual'] is None else r['actual']:>8}")
        print()

    report(rows)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
