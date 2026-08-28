"""Scan the PrizePicks board against Kalshi. Zero API cost.

    python -m batch_pickem.free_scan                     # Total Bases
    python -m batch_pickem.free_scan --stat "Points"
    python -m batch_pickem.free_scan --all               # every covered stat

Both inputs are free: the board comes from PrizePicks' own API (the same
scrape daily.py already runs) and the prices come from Kalshi's public
endpoint. No ParlayAPI credits are spent, so this can run as often as needed.

WHY TOTAL BASES FIRST. It is the widest overlap Kalshi offers -- 90+ tight
markets against a stat PrizePicks posts constantly -- so it exercises the whole
path (join, exact-side rule, push, EV) on real data before any of it is trusted
elsewhere. Adding a stat is one line in kalshi_props.SERIES.

WHAT A POSITIVE RESULT WOULD MEAN, AND WHAT IT WOULD NOT. Kalshi is one venue.
A single-source disagreement is the shape of every false signal this project
has produced -- a broken quote, a stale market, a settled game. The scan
therefore reports its own disqualifiers next to each edge rather than beneath
them, and refuses to rank anything it cannot date.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from batch_pickem.payouts import POWER_MULT
from batch_pickem.pushes import LegProbs, entry_ev, is_pushable
from prediction.kalshi_props import SERIES, fetch_series
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "data" / "board_latest.jsonl"

# A board older than this describes games that have already started or ended.
MAX_BOARD_AGE_H = 8.0
# Kalshi mid at or past these carries no information about a line.
EXTREME_HI, EXTREME_LO = 0.95, 0.05
# Minimum 24h contracts before a quote is treated as a price rather than a
# posting. A 1c spread on zero volume is a market maker's placeholder.
MIN_VOLUME = 50.0


@dataclass
class Edge:
    player: str
    league: str
    stat: str
    pp_line: float
    side: str
    prob: float          # unconditional P(this side hits)
    push: float
    kalshi_line: float
    volume: float
    spread_c: float
    close_date: str

    @property
    def conditional(self) -> float:
        live = 1.0 - self.push
        return self.prob / live if live > 1e-9 else 0.0

    def ev(self, n_legs: int) -> float:
        mult = POWER_MULT.get(n_legs, 0.0)
        lp = LegProbs(self.prob, self.push,
                      max(0.0, 1.0 - self.prob - self.push))
        return entry_ev([lp] * n_legs)["ev"]


def board_age_hours() -> float | None:
    if not BOARD.exists():
        return None
    mt = datetime.datetime.fromtimestamp(BOARD.stat().st_mtime)
    return (datetime.datetime.now() - mt).total_seconds() / 3600.0


def load_board(stats: set[str]) -> list[dict]:
    if not BOARD.exists():
        return []
    out = []
    for line in BOARD.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        b = json.loads(line)
        if (b.get("tier") or "standard") != "standard":
            continue
        if b.get("stat_type") not in stats or b.get("line_score") is None:
            continue
        out.append(b)
    return out


def scan(stats: set[str], min_volume: float = MIN_VOLUME) -> tuple[list[Edge], dict]:
    """Join board legs to Kalshi quotes. Returns (edges, diagnostics)."""
    from batch_pickem.pushes import exact_side_prob

    # Kalshi rungs: (player_key, stat) -> {line: (mid, quote)}
    rungs: dict[tuple, dict] = {}
    for tick, (lg, st) in SERIES.items():
        if st not in stats:
            continue
        for q in fetch_series(tick):
            if q.mid >= EXTREME_HI or q.mid <= EXTREME_LO:
                continue
            rungs.setdefault((name_key(q.player), st), {})[q.line] = q

    board = load_board(stats)
    diag = collections.Counter()
    diag["board_legs"] = len(board)
    diag["kalshi_players"] = len(rungs)

    edges: list[Edge] = []
    for b in board:
        key = (name_key(b.get("player_display_name") or ""), b.get("stat_type"))
        have = rungs.get(key)
        if not have:
            diag["no_kalshi_market"] += 1
            continue
        pp_line = float(b["line_score"])

        # push, when two straddling rungs pin it exactly
        push = 0.0
        lo, hi = pp_line - 0.5, pp_line + 0.5
        if is_pushable(pp_line, b.get("stat_type") or "") \
                and lo in have and hi in have:
            push = max(0.0, have[lo].mid - have[hi].mid)

        priced = False
        for side in ("over", "under"):
            for bl in sorted(have, key=lambda x: abs(x - pp_line)):
                p = exact_side_prob(pp_line, side, bl, have[bl].mid,
                                    b.get("stat_type") or "")
                if p is None:
                    continue
                q = have[bl]
                if q.volume < min_volume:
                    diag["thin_volume"] += 1
                    break
                edges.append(Edge(
                    player=b.get("player_display_name") or "",
                    league=b.get("league") or "", stat=b.get("stat_type") or "",
                    pp_line=pp_line, side=side, prob=p, push=push,
                    kalshi_line=bl, volume=q.volume, spread_c=q.spread_c,
                    close_date=q.close_date))
                priced = True
                break
        if not priced:
            diag["no_rung_prices_this_line"] += 1
    return edges, diag


def report(edges: list[Edge], diag: dict, n_legs: int, top: int) -> str:
    L: list[str] = []
    age = board_age_hours()
    if age is None:
        return "no board on disk -- run `python -m batch_pickem.scrape` first."
    L.append(f"board: {BOARD.name}, {age:.1f}h old")
    if age > MAX_BOARD_AGE_H:
        L.append(f"  ** STALE. These lines are for games that have already "
                 f"started or finished. Re-scrape before trusting anything "
                 f"below; nothing here is actionable. **")
    L.append("")
    L.append(f"board legs in scope        : {diag.get('board_legs', 0)}")
    L.append(f"players Kalshi quotes      : {diag.get('kalshi_players', 0)}")
    L.append(f"no Kalshi market           : {diag.get('no_kalshi_market', 0)}")
    L.append(f"no rung prices that line   : {diag.get('no_rung_prices_this_line', 0)}")
    L.append(f"rejected, thin volume      : {diag.get('thin_volume', 0)}")
    L.append(f"PRICED                     : {len(edges)}")

    bar = (1.0 / POWER_MULT[n_legs]) ** (1.0 / n_legs)
    L.append("")
    L.append(f"per-leg bar for a {n_legs}-pick at {POWER_MULT[n_legs]:g}x: "
             f"{bar*100:.2f}% (conditional on a decision)")

    if not edges:
        L.append("\nnothing priced. Kalshi covers "
                 f"{sorted({s for _, s in SERIES.values()})}, and only where it "
                 "quotes a rung at or beside the PrizePicks line.")
        return "\n".join(L)

    clears = [e for e in edges if e.conditional > bar]
    L.append(f"legs clearing it alone: {len(clears)}/{len(edges)}")
    L.append("")
    edges.sort(key=lambda e: -e.conditional)
    L.append(f"{'player':<22} {'stat':<13} {'line':>5} {'side':>5} "
             f"{'P(hit)':>8} {'push':>6} {'vol':>7} {'close':<11} {'EV':>8}")
    L.append("-" * 96)
    for e in edges[:top]:
        L.append(f"{e.player[:22]:<22} {e.stat[:13]:<13} {e.pp_line:5g} "
                 f"{e.side:>5} {e.conditional*100:7.1f}% "
                 f"{e.push*100:5.1f}% {e.volume:7.0f} {e.close_date:<11} "
                 f"{e.ev(n_legs)*100:+7.1f}%")

    if clears:
        L.append("")
        L.append("BEFORE TRUSTING ANY OF THESE:")
        L.append("  * Kalshi is ONE venue. A single-source disagreement is the")
        L.append("    shape of every false signal this project has produced.")
        L.append("  * Check the close date matches the game you are betting.")
        L.append("  * Confirm against a book before staking (the paid path).")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="free board-vs-Kalshi scan")
    ap.add_argument("--stat", default="Total Bases",
                    help="PrizePicks stat name (default: Total Bases)")
    ap.add_argument("--all", action="store_true",
                    help="every stat Kalshi covers")
    ap.add_argument("--legs", type=int, default=3, help="entry size to price")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--min-volume", type=float, default=MIN_VOLUME)
    args = ap.parse_args()

    covered = {s for _, s in SERIES.values()}
    stats = covered if args.all else {args.stat}
    unknown = stats - covered
    if unknown:
        print(f"Kalshi does not price {sorted(unknown)}.")
        print(f"It covers: {sorted(covered)}")
        return
    edges, diag = scan(stats, args.min_volume)
    print(report(edges, diag, args.legs, args.top))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
