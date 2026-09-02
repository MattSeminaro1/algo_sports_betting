"""Audit board-to-book mapping coverage, and hand the gaps to the agent.

    python -m run.map_audit                 # audit, print, enqueue if needed
    python -m run.map_audit --dry-run       # audit and print only
    python -m run.map_audit --no-probe      # skip the book probe (offline)

Runs at 8AM CT. It measures how much of the scraped board can actually be
priced, probes the books for two-sided markets that would close a gap, and --
when it finds one -- enqueues an instruction for run.agent_daemon, which
patches league_markets.py, runs the tests and pushes.

WHAT MAKES A GAP REAL
---------------------
Not "this stat is unmapped". Most unmapped stats have no two-sided market
behind them and never will: books quote touchdowns and fight outcomes as
anytime/milestone props, which are one-sided and cannot be devigged. Mapping
those would create the appearance of coverage with nothing behind it.

A gap is real only when BOTH hold:
  * the board carries enough rows for it to matter, and
  * a book returns a TWO-SIDED market whose name plausibly matches the stat.

The second is the expensive half and the reason this runs daily rather than
per-scan: market availability moves with the season, and a league with nothing
in August can have real coverage in September. CFB was exactly that.

WHY IT PROPOSES RATHER THAN PATCHES
-----------------------------------
The audit finds evidence; the agent writes code. Keeping those apart means the
audit stays a cheap, readable measurement that can run with --dry-run and be
trusted, while anything that edits the repo goes through the daemon's gate:
tests must pass or the patch is discarded. A script that both decided and
edited would have no such check.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A stat needs at least this many board rows before a mapping is worth
# proposing. Below it the work costs more than the coverage is worth, and the
# long tail of one-off props would generate noise every morning.
MIN_ROWS = 25
# Token-overlap score above which a market name is considered a plausible match
# for a stat name. 0.6 keeps "Longest Rush" -> player_longest_rush while
# rejecting "Pass Yards" -> player_pass_attempts.
MATCH_THRESHOLD = 0.6
# Words that carry no signal when matching a stat name to a market key.
_NOISE = {"player", "total", "made", "the", "of", "or", "more", "milestones"}

# Period, season and in-play leagues, which must NEVER be proposed for
# mapping. Books quote the FULL GAME, so a 17.0 first-half Pts+Rebs+Asts line
# against a full-game market is a different event worth roughly double the
# production -- mapping it would show a large edge that does not exist. This is
# the same guard `pickem_ui._price` applies at pricing time; the audit needs
# its own copy or it would spend every morning proposing exactly the mapping
# the rest of the system exists to refuse.
_PERIOD_RE = re.compile(r"(\d(?:H|Q|P)|SZN|LIVE)$")


def is_period_league(league: str) -> bool:
    return bool(_PERIOD_RE.search((league or "").upper()))


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (s or "").lower())
            if t and t not in _NOISE}


def _score(stat: str, market: str) -> float:
    """Token overlap, normalised by the smaller side.

    Normalising by the SMALLER set is deliberate: a market key carries extra
    qualifiers a stat name does not ("player_", "_yards"), and dividing by the
    union would push every real match below any usable threshold.
    """
    a, b = _tokens(stat), _tokens(market)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def board_coverage() -> dict:
    """Mapped vs unmapped board rows per league, straight from board.db."""
    from batch_pickem.league_markets import map_stat_for
    from shared import db

    rows = db.connect().execute(
        "SELECT league, stat, COUNT(*) n FROM board "
        "WHERE league IS NOT NULL GROUP BY league, stat").fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        lg = (r["league"] or "").upper()
        e = out.setdefault(lg, {"mapped": 0, "unmapped": 0, "gaps": []})
        try:
            market = map_stat_for(lg, r["stat"])
        except Exception:                       # noqa: BLE001
            market = None
        if market:
            e["mapped"] += r["n"]
        else:
            e["unmapped"] += r["n"]
            e["gaps"].append({"stat": r["stat"], "rows": r["n"]})
    for e in out.values():
        e["gaps"].sort(key=lambda g: -g["rows"])
        e["total"] = e["mapped"] + e["unmapped"]
        e["coverage"] = e["mapped"] / e["total"] if e["total"] else 0.0
    return out


def two_sided_markets(sport_key: str, books: list[str]) -> dict[str, int]:
    """Market keys a book quotes TWO-SIDED for a sport, with row counts.

    One-sided rows are excluded at the source rather than counted and filtered
    later: a market with 2,000 one-sided rows is not coverage, and reporting it
    as a candidate is how a mapping gets written against something that can
    never be devigged.
    """
    from shared.feeds.parlayapi import ParlayClient

    c = ParlayClient()
    found: collections.Counter = collections.Counter()
    for book in books:
        try:
            rows = c.props(sport_key, book)
        except Exception as e:                  # noqa: BLE001
            print(f"    {book}: {type(e).__name__}: {str(e)[:70]}")
            continue
        for r in rows:
            if r.get("over_price") is not None and r.get("under_price") is not None:
                found[r.get("market_key")] += 1
    return dict(found)


def audit(probe: bool = True) -> dict:
    from batch_pickem.league_markets import LEAGUES, NO_BOOK_REFERENCE
    from batch_pickem.match import DAILY_BOOKS

    cov = board_coverage()
    # Board league names are uppercased; the config spells some in mixed case
    # ("LoL"). Comparing them raw made LoL look unconfigured every morning,
    # which is exactly the kind of false finding that trains you to ignore the
    # report.
    skip = {k.upper() for k in NO_BOOK_REFERENCE}
    findings = []

    for lg, e in sorted(cov.items(), key=lambda x: -x[1]["unmapped"]):
        if is_period_league(lg):
            continue                            # see _PERIOD_RE
        if lg in skip:
            continue                            # already probed and rejected
        big = [g for g in e["gaps"] if g["rows"] >= MIN_ROWS]
        if not big:
            continue
        cfg = LEAGUES.get(lg)
        if not cfg:
            # Unconfigured league with real volume: worth a look, but we have
            # no sport key to probe, so it is reported rather than proposed.
            findings.append({"league": lg, "kind": "unconfigured",
                             "rows": e["unmapped"],
                             "stats": [g["stat"] for g in big[:8]]})
            continue
        if not probe:
            continue
        print(f"  probing {lg} ({cfg['sport_key']}) for "
              f"{len(big)} unmapped stat(s)…")
        markets = two_sided_markets(cfg["sport_key"], DAILY_BOOKS)
        if not markets:
            findings.append({"league": lg, "kind": "no_two_sided",
                             "rows": e["unmapped"]})
            continue
        for g in big:
            best, best_score = None, 0.0
            for m, n in markets.items():
                s = _score(g["stat"], m or "")
                if s > best_score:
                    best, best_score = (m, n), s
            if best and best_score >= MATCH_THRESHOLD:
                findings.append({
                    "league": lg, "kind": "mappable", "stat": g["stat"],
                    "rows": g["rows"], "market": best[0],
                    "market_rows": best[1], "score": round(best_score, 2)})
    return {"coverage": cov, "findings": findings}


def _instruction(res: dict) -> str | None:
    """Turn mappable findings into one precise instruction, or None."""
    m = [f for f in res["findings"] if f["kind"] == "mappable"]
    if not m:
        return None
    lines = [
        "The daily mapping audit found board stats that a book quotes "
        "two-sided but league_markets.py does not map. Add them.",
        "",
        "Each line is: league / PrizePicks stat / board rows / book market "
        "key / two-sided rows the books returned / name-match score.",
        "",
    ]
    for f in sorted(m, key=lambda x: -x["rows"]):
        lines.append(f"  {f['league']} / {f['stat']} / {f['rows']} board rows "
                     f"/ {f['market']} / {f['market_rows']} two-sided "
                     f"/ score {f['score']}")
    lines += [
        "",
        "Rules:",
        "- Edit batch_pickem/league_markets.py only.",
        "- The market key must be used EXACTLY as given. Keys differ between "
        "sports (player_receiving_yards for NCAAF vs player_reception_yds for "
        "the NFL), so do not copy one from another league's map.",
        "- These scores are a NAME match, not proof the market means the same "
        "thing. If a pairing looks wrong, leave it out and say why.",
        "- Add a test to tests/test_league_coverage.py for each stat you map.",
        "- Do not map anything not listed above, and do not remove existing "
        "mappings or None entries.",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="audit board-to-book mapping")
    ap.add_argument("--dry-run", action="store_true",
                    help="print findings, enqueue nothing")
    ap.add_argument("--no-probe", action="store_true",
                    help="skip the book probe; coverage numbers only")
    args = ap.parse_args()

    res = audit(probe=not args.no_probe)

    from batch_pickem.league_markets import NO_BOOK_REFERENCE

    known = {k.upper(): v for k, v in NO_BOOK_REFERENCE.items()}
    print("\ncoverage by league (board rows that map to a book market):")
    for lg, e in sorted(res["coverage"].items(), key=lambda x: -x[1]["total"]):
        if e["coverage"]:
            why = ""
        elif is_period_league(lg):
            why = "   period/season prop -- books quote the full game"
        elif lg in known:
            why = f"   {known[lg][:44]}"
        else:
            why = "   <- unexplained"
        print(f"  {lg:<12}{e['total']:>7} rows{e['coverage']*100:>7.1f}%{why}")
    tot = sum(e["total"] for e in res["coverage"].values())
    mp = sum(e["mapped"] for e in res["coverage"].values())
    print(f"  {'TOTAL':<12}{tot:>7} rows{(mp/tot*100 if tot else 0):>7.1f}%")

    print(f"\n{len(res['findings'])} finding(s):")
    for f in res["findings"]:
        if f["kind"] == "mappable":
            print(f"  MAPPABLE  {f['league']}/{f['stat']} ({f['rows']} rows) "
                  f"-> {f['market']} ({f['market_rows']} two-sided, "
                  f"score {f['score']})")
        elif f["kind"] == "unconfigured":
            print(f"  UNCONFIGURED  {f['league']} ({f['rows']} rows): "
                  f"{', '.join(f['stats'][:5])}")
        else:
            print(f"  NO TWO-SIDED  {f['league']} ({f['rows']} rows)")

    text = _instruction(res)
    if not text:
        print("\nnothing to patch; mapping is current.")
        return
    print("\n--- instruction for the agent ---")
    print(text)
    if args.dry_run:
        print("\n[dry run] not enqueued")
        return
    from shared import jobs
    jid = jobs.enqueue(text, source="map_audit")
    print(f"\nenqueued as job #{jid}; run.agent_daemon will patch, test and push")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
