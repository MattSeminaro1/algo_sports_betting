"""Paper-trade the recommender: record every entry, settle it, price the record.

    python -m run.paper --record            # today's report -> paper entries
    python -m run.paper --settle            # grade everything gradeable
    python -m run.paper                     # the P&L scoreboard
    python -m run.paper --sections          # ROI per section, worst first
    python -m run.paper --suppressed        # what the record says to stop doing

THE QUESTION THIS ANSWERS, which run/shadow.py cannot: not "did the legs land"
but "would this have made money". Those are different questions and the goblin
tier is the proof -- 67.5% of goblin legs land, the rate replicates across halves
on 339 games, and a real 3-pick containing one pays 3.5x for -41%. Any scoreboard
that reports the 67% without the 3.5x is reporting a fact and implying a
falsehood.

FORWARD, NOT BACKTESTED. Entries are recorded from the report a human was already
sent, before the games start, and settled afterwards. Nothing is tuned on it. This
archive has produced a correlation lift that backtested beautifully and replicated
at r = 0.027, so a record whose predictions were fixed before the outcomes existed
is worth more than a much larger one that was not.

WHAT IT DOES WITH THE ANSWER, and the rule is the repo's own, from
shared/alerts.py: A SIMULATION MAY ONLY EVER TURN SOMETHING OFF. `--suppressed`
names sections whose measured return is negative over enough entries, and
batch_pickem/daily.py drops them. It can never promote a section, raise a stake
or enable an alert, because "this looks profitable in the record" is precisely
the claim this project has been wrong about most often. Losing is easier to
establish than winning: a negative return over 30 entries is evidence, and a
positive one over 30 is a coin that came up heads.
"""

from __future__ import annotations

import argparse
import sys

from shared import paperstore

# Entries a section needs before its return is allowed to suppress anything.
#
# 30 because that is the floor at which a clearly losing section is separable
# from noise at this sample's variance, and because the number has to be
# reachable: at two or three entries a slate, 30 is a fortnight. A threshold
# nobody reaches is a feature that never runs.
MIN_ENTRIES_TO_SUPPRESS = 30
# And it must be losing by a MARGIN, not merely below zero. Every entry shape on
# this board has measured between -26% and -43%, so a section at -2% is not
# distinguishable from the house edge and suppressing it would be a coin flip
# dressed as a decision.
SUPPRESS_ROI_BELOW = -0.15


def suppressed_sections(days: float = 60.0) -> list[dict]:
    """Sections the measured record says to stop recommending.

    OFF ONLY. There is deliberately no counterpart that turns something on --
    see the module docstring. A section reappears here on its own the moment its
    return recovers, because nothing is written down: the suppression is derived
    from the record every time it is asked for, so it cannot outlive the evidence
    for it.
    """
    out = []
    for d in paperstore.by_section(days=days):
        if (d.get("entries", 0) >= MIN_ENTRIES_TO_SUPPRESS
                and d.get("roi") is not None
                and d["roi"] < SUPPRESS_ROI_BELOW):
            out.append(d)
    return out


def record_today(report_path=None) -> dict:
    """Read the latest batch report and record what it recommended.

    Parsed from the report rather than hooked into daily.py's `_PLAYS`, for the
    same reason run/compare_push.py parses it: the report is the artifact a human
    was actually sent. Recording the in-memory list would capture what the code
    computed, which is not always what was communicated -- and the second is what
    a paper record should be scored against.
    """
    from pathlib import Path

    from run.compare_push import parse_legs

    root = Path(__file__).resolve().parent.parent
    if report_path is None:
        reports = sorted((root / "data" / "reports").glob("daily_*.txt"))
        if not reports:
            return {"recorded": 0, "why": "no report on disk"}
        report_path = reports[-1]
    body = Path(report_path).read_text(encoding="utf-8", errors="replace")
    slate = Path(report_path).stem.replace("daily_", "")

    plays = _parse_top_plays(body, parse_legs)
    n = paperstore.record(slate, "batch", plays)
    return {"recorded": n, "found": len(plays), "slate": slate,
            "report": Path(report_path).name}


def _parse_top_plays(body: str, parse_legs) -> list[dict]:
    """The TOP PLAYS block, one dict per entry.

    ONLY that block. The report also lists dozens of candidate pairs further
    down, and recording those would paper-trade everything the model considered
    rather than what it recommended -- a far larger and much more flattering
    denominator, since the ranked ones are the ones it believed in.
    """
    import re

    lines = body.splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if "TOP PLAYS" in l)
    except StopIteration:
        return []

    header = re.compile(
        r"^\s*\d+\.\s*\[(?P<conf>HIGH|MED|LOW)\]\s*(?P<ev>[-+][\d.]+)%\s*EV\s+"
        r"(?P<n>\d+)-leg\s*\[(?P<section>[^\]]+)\]\s*need\s*>=\s*(?P<be>[\d.]+)x")
    out, cur = [], None
    for raw in lines[start + 1:]:
        if raw.startswith("== ") and "TOP PLAYS" not in raw:
            break                      # next section of the report
        m = header.match(raw)
        if m:
            if cur:
                out.append(cur)
            cur = {"confidence": m.group("conf"),
                   "ev": float(m.group("ev")) / 100.0,
                   "section": m.group("section").strip(),
                   "breakeven": float(m.group("be")),
                   "legs": [], "_body": []}
            continue
        if cur is not None and raw.lstrip().startswith("- "):
            cur["_body"].append(raw)
    if cur:
        out.append(cur)

    for p in out:
        p["legs"] = parse_legs("\n".join(p.pop("_body")), "batch")
    # An entry whose legs could not be parsed is dropped rather than recorded
    # empty: a zero-leg entry would settle as "won" on no evidence at all.
    return [p for p in out if p["legs"]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--record", action="store_true",
                    help="read the latest report and record its TOP PLAYS")
    ap.add_argument("--settle", action="store_true",
                    help="grade every pending entry that can be graded")
    ap.add_argument("--slate", help="one slate date, for --settle")
    ap.add_argument("--sections", action="store_true")
    ap.add_argument("--suppressed", action="store_true")
    ap.add_argument("--days", type=float, default=60.0)
    a = ap.parse_args()

    if a.record:
        r = record_today()
        print(f"{r['report'] if 'report' in r else '?'}: found "
              f"{r.get('found', 0)} play(s), recorded {r['recorded']} new")
        return 0

    if a.settle:
        slates = ([a.slate] if a.slate else
                  sorted({e["slate_date"] for e in paperstore.pending()}))
        if not slates:
            print("nothing pending")
            return 0
        for s in slates:
            t = paperstore.settle_slate(s)
            print(f"{s}: settled {t['settled']}  won {t.get('won', 0)}  "
                  f"lost {t.get('lost', 0)}  void {t.get('void', 0)}  "
                  f"ungradeable {t.get('ungradeable', 0)}")
        return 0

    if a.suppressed:
        sup = suppressed_sections(a.days)
        if not sup:
            print("nothing suppressed.")
            print(f"A section needs >= {MIN_ENTRIES_TO_SUPPRESS} settled "
                  f"entries and ROI < {SUPPRESS_ROI_BELOW:+.0%}.")
            return 0
        for d in sup:
            print(f"SUPPRESSED {d['source']}/{d['section']}: "
                  f"{d['roi']:+.1%} over {d['entries']} entries")
        return 0

    if a.sections:
        rows = paperstore.by_section(days=a.days)
        if not rows:
            print("no settled entries yet")
            return 0
        print(f"{'source':<8} {'section':<14} {'rec':>4} {'set':>4} "
              f"{'grade%':>7} {'won':>4} {'lost':>4} {'roi':>8}")
        print("-" * 60)
        for d in rows:
            roi = f"{d['roi']:+.1%}" if d.get("roi") is not None else "-"
            print(f"{d['source']:<8} {str(d['section']):<14} "
                  f"{d.get('recorded', 0):>4} {d['entries']:>4} "
                  f"{d.get('gradeable_pct', 0):>6.0f}% {d.get('won', 0):>4} "
                  f"{d.get('lost', 0):>4} {roi:>8}")
        print()
        print("grade% is the share of recorded entries that could be settled "
              "AT ALL.")
        print("A promo entry bets a flash line no book offers, so graded_legs "
              "has no")
        print("counterpart and it can never settle -- so the sections with the "
              "biggest")
        print("claimed EVs are exactly the ones this record cannot see.")
        return 0

    overall = paperstore.pnl(days=a.days)
    pend = paperstore.pending()
    print(f"PAPER RECORD (last {a.days:.0f} days)")
    if not overall.get("ready"):
        print(f"  {overall.get('why')}")
    else:
        print(f"  {overall['entries']} settled entries over "
              f"{overall['slates']} slate(s)")
        print(f"  won {overall['won']}  lost {overall['lost']}  "
              f"void {overall['void']}")
        print(f"  staked {overall['staked']:.1f}u, returned "
              f"{overall['returned']:.1f}u  ->  ROI {overall['roi']:+.1%}")
    print(f"  {len(pend)} entry(ies) still pending settlement")
    print("\nA leg rate is not this number: goblin legs land 67.5% of the time "
          "and a 3-pick\ncontaining one pays 3.5x, which is -41%.")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
