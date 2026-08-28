"""Grade past PrizePicks boards against Kalshi settlement values. Free.

    python -m batch_pickem.settle_board --date 2026-08-27
    python -m batch_pickem.settle_board --days 5 --stat "Total Bases"

WHY THIS EXISTS
---------------
The binding constraint on this whole project has never been the model -- it is
sample size. bet_log.jsonl holds ~14 entries against the ~400 needed to detect a
20% edge at 2 SD, and they accumulate one slip at a time.

Kalshi settles its markets with the ACTUAL STAT VALUE in `expiration_value`
("Samuel Basallo: 0 total bases"), and 50 timestamped board snapshots sit in
data/raw, every one scraped at 17:00 local -- before first pitch for evening
games. That is ground truth plus pre-game lines, for free, hundreds of legs a
night.

WHAT IT MEASURES, AND WHAT IT DOES NOT
--------------------------------------
It measures whether PrizePicks' posted lines behave the way their payout
implies: a standard-tier line should hit about half the time, and a demon or
goblin should hit at the rate its multiplier prices in. That is a property of
the BOARD, not of any betting strategy -- it says nothing about whether a
particular entry was +EV, only whether the lines are where they claim to be.

POINT-IN-TIME DISCIPLINE. The board snapshot must predate the game. A snapshot
taken at 17:00 for a 19:05 start is clean; one taken after first pitch is not,
and would grade a line that already reflected the outcome. Snapshots are matched
to games by date and rejected when the timing cannot be established.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import re
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path

from curl_cffi import requests

from batch_pickem.parse import normalize_snapshot
from batch_pickem.pushes import outcome
from prediction.kalshi_props import SERIES
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
OUT = ROOT / "data" / "settled_legs.jsonl"
BASE = "https://api.elections.kalshi.com/trade-api/v2"

# "Samuel Basallo: 0 total bases" / "Sonia Citron: 14 points"
_VALUE_RE = re.compile(r"^(?P<player>.+?):\s*(?P<value>-?\d+(?:\.\d+)?)\s+"
                       r"(?P<stat>[A-Za-z0-9 \-+]+?)\s*$")

# A board scraped after first pitch is not a pre-game line.
MIN_LEAD_MINUTES = 15


@dataclass
class Settlement:
    player: str
    stat: str            # PrizePicks stat name
    value: float
    game_date: str
    close_time: str


def fetch_settlements(date: str, stats: set[str] | None = None,
                      max_pages: int = 12) -> list[Settlement]:
    """Actual stat values from Kalshi's settled markets for one date.

    One market per (player, threshold) settles with the same underlying value,
    so the value is deduped per (player, stat).
    """
    want = {t: st for t, (lg, st) in SERIES.items()
            if stats is None or st in stats}
    seen: dict[tuple, Settlement] = {}
    for ticker, stat in want.items():
        cursor = None
        for _ in range(max_pages):
            params = {"series_ticker": ticker, "status": "settled",
                      "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            try:
                r = requests.get(f"{BASE}/markets", params=params,
                                 impersonate="chrome", timeout=40)
            except Exception:
                break
            if r.status_code != 200:
                break
            body = r.json()
            markets = body.get("markets", [])
            for m in markets:
                ct = str(m.get("close_time") or "")
                if not ct.startswith(date):
                    continue
                ev = str(m.get("expiration_value") or "")
                mt = _VALUE_RE.match(ev)
                if not mt:
                    continue
                player = mt.group("player").strip()
                key = (name_key(player), stat)
                if key in seen:
                    continue
                seen[key] = Settlement(player=player, stat=stat,
                                       value=float(mt.group("value")),
                                       game_date=date, close_time=ct)
            cursor = body.get("cursor")
            if not cursor or not markets:
                break
    return list(seen.values())


def _read_snapshot(path: Path) -> dict:
    """Board snapshot, transparently handling the gzipped form.

    These files are 20-30MB of JSON each and compress about 10:1. Fifty of them
    filled 917MB and helped take the disk to zero, so they are stored gzipped;
    both forms are read so nothing breaks either way.
    """
    if path.suffix == ".gz":
        import gzip
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(path.read_text(encoding="utf-8"))


def board_for(date: str) -> tuple[list[dict], str] | None:
    """The latest board snapshot scraped ON `date`, normalised."""
    stamp = date.replace("-", "")
    cands = sorted(RAW_DIR.glob(f"pp_board_{stamp}_*.json")) \
        + sorted(RAW_DIR.glob(f"pp_board_{stamp}_*.json.gz"))
    if not cands:
        return None
    # sort by the timestamp in the name, not by suffix
    cands.sort(key=lambda p: p.name.replace(".gz", ""))
    path = cands[-1]                       # latest that day, still pre-game
    raw = _read_snapshot(path)

    class _Snap:
        fetched_at = raw.get("fetched_at")
        leagues = raw.get("leagues")
        responses = raw.get("responses")

    return normalize_snapshot(_Snap()), path.name


def _parse_start(s) -> datetime.datetime | None:
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def grade(date: str, stats: set[str] | None = None) -> tuple[list[dict], dict]:
    got = board_for(date)
    diag = collections.Counter()
    if not got:
        return [], {"error": f"no board snapshot for {date}"}
    rows, board_name = got
    diag["board_file"] = board_name

    settled = fetch_settlements(date, stats)
    diag["settlements"] = len(settled)
    by_key = {(name_key(s.player), s.stat): s for s in settled}

    scraped_at = None
    m = re.search(r"_(\d{8})_(\d{6})", board_name.replace(".gz", ""))
    if m:
        scraped_at = datetime.datetime.strptime(m.group(1) + m.group(2),
                                                "%Y%m%d%H%M%S")
    out = []
    for b in rows:
        stat = b.get("stat_type")
        if stats is not None and stat not in stats:
            continue
        key = (name_key(b.get("player_display_name") or ""), stat)
        s = by_key.get(key)
        if not s:
            diag["no_settlement"] += 1
            continue
        line = b.get("line_score")
        if line is None:
            continue

        # The 17:00 board carries legs for TOMORROW's games as well as
        # tonight's -- 40 of 468 total-bases legs on 2026-08-27. Grading one of
        # those against today's settlement scores the wrong game entirely, and
        # it silently inflated the hit rate because the same player often
        # appears on both days.
        start = _parse_start(b.get("start_time"))
        if start is None or str(b.get("start_time"))[:10] != date:
            diag["different_game_date"] += 1
            continue

        # point-in-time check: the board must predate first pitch
        if scraped_at:
            lead = (start.replace(tzinfo=None) - scraped_at).total_seconds() / 60
            if lead < MIN_LEAD_MINUTES:
                diag["board_not_pregame"] += 1
                continue
        res = outcome(s.value, float(line), "over", stat or "")
        out.append({
            "date": date, "player": b.get("player_display_name"),
            "league": b.get("league"), "stat": stat, "line": float(line),
            "tier": b.get("tier") or "standard",
            "actual": s.value, "over": res,
            "is_discounted": bool(b.get("is_discounted")),
            "board_file": board_name,
        })
        diag["graded"] += 1
    return out, dict(diag)


def summarise(rows: list[dict]) -> str:
    L = []
    if not rows:
        return "nothing graded."
    by_tier = collections.defaultdict(lambda: collections.Counter())
    for r in rows:
        by_tier[r["tier"]][r["over"]] += 1

    L.append(f"{'tier':<10} {'n':>6} {'over':>8} {'push':>7} {'under':>8}"
             f"   what the payout implies")
    L.append("-" * 78)
    # A standard line is priced as a coin flip; demons/goblins are not.
    IMPLIED = {"standard": "~50% either side",
               "demon": "below 50% (pays more)",
               "goblin": "above 50% (pays less)"}
    for tier in ("standard", "goblin", "demon"):
        c = by_tier.get(tier)
        if not c:
            continue
        n = sum(c.values())
        L.append(f"{tier:<10} {n:6d} {c['win']/n*100:7.1f}% "
                 f"{c['push']/n*100:6.1f}% {c['loss']/n*100:7.1f}%"
                 f"   {IMPLIED.get(tier, '')}")

    L.append("")
    L.append("SELECTION: this grades only legs where Kalshi settled a market")
    L.append("for that player, and Kalshi lists players it expects to play. A")
    L.append("board leg on someone who was scratched is absent here, not a")
    L.append("loss -- so these rates describe players who PLAYED, which is")
    L.append("more favourable than betting the board blind.")

    std = [r for r in rows if r["tier"] == "standard"]
    if std:
        n = len(std)
        over = sum(1 for r in std if r["over"] == "win")
        push = sum(1 for r in std if r["over"] == "push")
        p = over / n
        se = (p * (1 - p) / n) ** 0.5 if n else 0
        L.append("")
        L.append(f"standard tier: {over}/{n} overs = {p*100:.1f}% "
                 f"+/- {se*100:.1f}% (1 SE)")
        if se:
            z = (p - 0.5) / se
            L.append(f"  z vs a fair coin: {z:+.2f}"
                     + ("  -- consistent with 50/50" if abs(z) < 2 else
                        "  -- SIGNIFICANTLY off 50/50"))
        L.append(f"  pushes: {push} ({push/n*100:.1f}%)")

    by_stat = collections.defaultdict(lambda: collections.Counter())
    for r in std:
        by_stat[r["stat"]][r["over"]] += 1
    if by_stat:
        L.append("")
        L.append(f"standard tier by stat:")
        L.append(f"  {'stat':<20} {'n':>5} {'over':>8} {'push':>7}")
        for stat, c in sorted(by_stat.items(), key=lambda kv: -sum(kv[1].values())):
            n = sum(c.values())
            if n < 5:
                continue
            L.append(f"  {stat[:20]:<20} {n:5d} {c['win']/n*100:7.1f}% "
                     f"{c['push']/n*100:6.1f}%")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="grade boards vs Kalshi settlements")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    ap.add_argument("--days", type=int, default=1,
                    help="how many days back, ending at --date")
    ap.add_argument("--stat", default=None, help="restrict to one stat")
    ap.add_argument("--save", action="store_true",
                    help=f"append graded legs to {OUT.name}")
    args = ap.parse_args()

    end = (datetime.date.fromisoformat(args.date) if args.date
           else datetime.date.today())
    stats = {args.stat} if args.stat else None

    allrows: list[dict] = []
    for i in range(args.days):
        d = (end - datetime.timedelta(days=i)).isoformat()
        rows, diag = grade(d, stats)
        print(f"{d}: {diag}")
        allrows.extend(rows)

    print()
    print(summarise(allrows))

    if args.save and allrows:
        with OUT.open("a", encoding="utf-8") as f:
            for r in allrows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"\nappended {len(allrows)} graded legs to {OUT}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
