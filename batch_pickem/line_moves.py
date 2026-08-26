"""Detect PrizePicks lines that moved since the last scrape.

The board is a snapshot. The moment `batch_pickem.scrape` finishes, every line in
board_latest.jsonl starts aging, and nothing tells you when PrizePicks moves a
number before the evening run -- you find out by placing a bet at a line that
no longer exists.

ParlayAPI carries PrizePicks as a bookmaker with live prices, so a 3-credit
call gives a current read on the same board with no Chrome and no DataDome.
Measured head-to-head against a FRESH scrape (2026-08-23, MLB, 2032 shared
props): 2023 lines agreed, 9 differed -- so on a fresh board the two sources
are the same board, and a disagreement on an aged board is a real move.

  python -m batch_pickem.line_moves                  # MLB, print + save
  python -m batch_pickem.line_moves --league WNBA
  python -m batch_pickem.line_moves --matched-only   # only props we actually priced
  python -m batch_pickem.line_moves --notify         # ntfy push if anything moved

Exit code is 1 when a move hits a priced prop, so a scheduled task can act on
it. Output: data/line_moves_latest.jsonl.

Known false-positive floor (~0.4%): the feed carries ONE rung per demon/goblin
ladder while the board carries the whole ladder, so a feed line that is simply
a different rung reads as a move. Rows where the feed line falls inside the
board's ladder range are flagged `in_ladder=True` -- treat those as weak.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from shared.config import _load_local
from batch_pickem.league_markets import LEAGUES, map_stat_for
from shared.names import name_key
from shared.feeds.parlayapi import ParlayClient, normalize_market

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "data" / "board_latest.jsonl"
MATCHED = ROOT / "data" / "matched_latest.jsonl"
OUT = ROOT / "data" / "line_moves_latest.jsonl"


@dataclass
class Move:
    league: str
    player: str
    market: str
    tier: str
    board_lines: list[float]   # every rung the board has for this key
    feed_line: float           # what PrizePicks shows now
    delta: float               # feed_line - nearest board rung
    in_ladder: bool            # feed line sits inside the board's range: weak
    priced: bool               # this prop has a fair probability in matched_*
    start_time: str
    feed_age_s: float          # how old the feed's own price is

    def line(self) -> str:
        flag = " ~ladder" if self.in_ladder else ""
        star = " *PRICED*" if self.priced else ""
        return (f"{self.player[:22]:<24}{self.market:<26}{self.tier:<9}"
                f"board {str(self.board_lines):<22} now {self.feed_line:<6}"
                f"{self.delta:+.1f}{flag}{star}")


def _board_index(league: str) -> dict[tuple[str, str, str], dict]:
    """(player, market, tier) -> {lines, start_time} from the scraped board."""
    idx: dict[tuple[str, str, str], dict] = defaultdict(
        lambda: {"lines": set(), "start_time": ""})
    if not BOARD.exists():
        return {}
    with BOARD.open(encoding="utf-8") as f:
        for raw in f:
            r = json.loads(raw)
            if r.get("league") != league or r.get("line_score") is None:
                continue
            m = map_stat_for(league, r.get("stat_type"))
            if not m:
                continue
            k = (name_key(r.get("player_display_name") or ""), m,
                 r.get("tier", "standard"))
            e = idx[k]
            e["lines"].add(float(r["line_score"]))
            e["start_time"] = e["start_time"] or (r.get("start_time") or "")
    return idx


def _priced_keys() -> set[tuple[str, str, str]]:
    """Props that made it into matched_latest.jsonl -- the bettable universe."""
    if not MATCHED.exists():
        return set()
    out = set()
    with MATCHED.open(encoding="utf-8") as f:
        for raw in f:
            r = json.loads(raw)
            out.add((name_key(r.get("player") or ""), r.get("market", ""),
                     r.get("pp_tier", "standard")))
    return out


def detect(league: str = "MLB", client: ParlayClient | None = None) -> list[Move]:
    """Board vs live PrizePicks. 3 credits."""
    board = _board_index(league)
    if not board:
        raise RuntimeError(
            f"no {league} rows in {BOARD.name} -- run batch_pickem.scrape first")
    client = client or ParlayClient()
    feed = client.props(LEAGUES[league]["sport_key"], "prizepicks")
    priced = _priced_keys()
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    moves: list[Move] = []
    for r in feed:
        if (r.get("commence_time") or "") <= now:
            continue  # already underway: cannot be bet, cannot have "moved"
        line = r.get("line")
        market = normalize_market(r.get("market_key") or "", line)
        if not market or line is None:
            continue
        k = (name_key(r.get("player") or ""), market,
             r.get("odds_type", "standard"))
        entry = board.get(k)
        if not entry:
            continue  # feed-only prop: a coverage gap, not a move
        lines = sorted(entry["lines"])
        line = float(line)
        if line in entry["lines"]:
            continue
        nearest = min(lines, key=lambda x: abs(x - line))
        moves.append(Move(
            league=league,
            player=r.get("player") or "",
            market=market,
            tier=r.get("odds_type", "standard"),
            board_lines=lines,
            feed_line=line,
            delta=round(line - nearest, 2),
            in_ladder=len(lines) > 1 and lines[0] < line < lines[-1],
            priced=k in priced,
            start_time=entry["start_time"],
            feed_age_s=round(r.get("price_age_s") or 0, 0),
        ))
    # Strongest first: priced props, then real moves over ladder-rung noise,
    # then biggest delta.
    moves.sort(key=lambda m: (m.priced, not m.in_ladder, abs(m.delta)),
               reverse=True)
    return moves


def _notify(moves: list[Move], league: str) -> None:
    topic = _load_local().get("ntfy_topic")
    if not topic:
        print("no ntfy_topic in config.local.json; skipping push")
        return
    strong = [m for m in moves if m.priced and not m.in_ladder]
    if not strong:
        print("nothing strong enough to push")
        return
    body = f"{len(strong)} priced {league} line(s) moved since the scrape:\n\n"
    body += "\n".join(f"{m.player} {m.market} {m.tier}: "
                      f"{m.board_lines} -> {m.feed_line}" for m in strong[:10])
    try:
        from curl_cffi import requests as _rq
        _rq.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
                 headers={"Title": f"PrizePicks {league} lines moved",
                          "Priority": "high"}, timeout=15)
        print(f"pushed {len(strong)} moves to ntfy topic '{topic}'")
    except Exception as e:  # noqa: BLE001 -- a failed push must not fail the run
        print(f"ntfy push failed: {e}", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(description="Detect moved PrizePicks lines")
    ap.add_argument("--league", default="MLB")
    ap.add_argument("--matched-only", action="store_true",
                    help="only props that have a fair probability in matched_*")
    ap.add_argument("--notify", action="store_true", help="ntfy push on strong moves")
    args = ap.parse_args()

    age_h = ((dt.datetime.now().timestamp() - BOARD.stat().st_mtime) / 3600
             if BOARD.exists() else 0)
    moves = detect(args.league)
    if args.matched_only:
        moves = [m for m in moves if m.priced]

    strong = [m for m in moves if not m.in_ladder]
    hot = [m for m in moves if m.priced and not m.in_ladder]
    print(f"board age {age_h:.1f}h | {len(moves)} moved lines "
          f"({len(strong)} not ladder-rung noise, {len(hot)} on priced props)")
    if moves:
        print()
        for m in moves[:40]:
            print("  " + m.line())
        if len(moves) > 40:
            print(f"  ... {len(moves) - 40} more")

    with OUT.open("w", encoding="utf-8") as f:
        for m in moves:
            f.write(json.dumps(asdict(m)) + "\n")
    print(f"\nSaved -> {OUT}")

    if args.notify:
        _notify(moves, args.league)
    sys.exit(1 if hot else 0)


if __name__ == "__main__":
    main()
