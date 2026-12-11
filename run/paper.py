"""Paper-trade the recommender: record every entry, settle it, price the record.

    python -m run.paper --record            # today's report -> paper entries
    python -m run.paper --auto              # the simulated bettor, hourly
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

FORWARD, NOT BACKTESTED. Every entry is fixed before its games start and settled
afterwards, and nothing is tuned on it. This archive has produced a correlation
lift that backtested beautifully and replicated at r = 0.027, so a record whose
predictions were fixed before the outcomes existed is worth more than a much
larger one that was not.

TWO TRIGGERS, AND THEY ARE NOT SUMMED. `--record` (17:25, once) reads the report
a human was actually sent and records all of it, including the entries under
breakeven. `--auto` (hourly from 09:00) is the simulated bettor: it asks the
Elixir recommender what the live board offers right now and records only its own
+EV calls. Those rows are tagged trigger='auto' and the +EV filter makes them a
narrower and more flattering population -- see auto_place below, and
paperstore.by_trigger for reading them apart.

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

from shared import paperstore, runlog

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


def record_today(report_path=None, trigger: str = "push",
                 min_ev: float | None = None) -> dict:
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
    # THE INTRADAY RUNS ARE A BETTOR, NOT A SECOND PUSH, and conflating them
    # would recreate this repo's oldest mistake. The batch is scheduled several
    # times a day as of 2026-10-11, so that the batch recommender is sampled
    # more than once against a moving board -- it had 36 paper entries to the
    # Elixir bettor's 185, which is far too few to compare the two.
    #
    # But "the daily push" is ONE report a human was sent, and recording four
    # readings of a moving board under that name would report the maximum of
    # several draws as though it were one recommendation. That is exactly what
    # `max_by(line_edge)` did when it maximised reported edge by selecting the
    # worst-quality book. So the extra runs are tagged `auto`, the same word and
    # the same meaning as the Elixir simulated bettor: "a bot acting on every
    # +EV call", a different question from "would following the push have paid",
    # and paperstore.by_trigger keeps them apart.
    #
    # +EV ONLY, for the same reason record_elixir filters: the report ranks and
    # prints its best available entries even when it leads with "NOTHING IS +EV
    # TODAY" (2026-10-11 did), and a bettor that knowingly places a -6% entry is
    # not the bettor being measured.
    if min_ev is not None:
        plays = [p for p in plays if (p.get("ev") or 0.0) > min_ev]
    n = paperstore.record(slate, "batch", plays, trigger=trigger)
    return {"recorded": n, "found": len(plays), "slate": slate,
            "trigger": trigger, "report": Path(report_path).name}


def record_elixir(body: str | None = None, slate: str | None = None,
                  trigger: str = "push", min_ev: float | None = None) -> dict:
    """Record what the Elixir recommender would have placed.

    WHY THIS IS WORTH HAVING SEPARATELY. run/compare_push.py already records that
    the two disagreed; it never says which was right, and run/shadow.py answers
    that in LEGS. Paper-trading both sources answers it in money, which is the
    only comparison that decides anything -- and they differ structurally rather
    than by a ranking tweak: Elixir prices off live book quotes for the sports it
    streams, batch prices off a once-daily match across every league. On
    2026-09-30 the Elixir shortlist was three NHL/WNBA entries and the batch
    report was three MLB postseason ones. A leg-level comparison of those is
    mostly a comparison of which leagues each could see.

    THE OFFLINE PREVIEW, not the live node, and for compare_push's reason:
    asking the running service compares against what is DEPLOYED, which can be
    several commits behind, so a diff keeps re-measuring code already fixed. The
    offline path runs the current tree against the same board.
    """
    import subprocess
    from pathlib import Path

    from run.compare_push import BOARD_LIVE_DIR, parse_legs

    slate = slate or paperstore.today()
    if body is None:
        r = subprocess.run(
            ["cmd", "/c", "mix", "board_live.shortlist_preview"],
            cwd=str(BOARD_LIVE_DIR), capture_output=True, text=True,
            encoding="utf-8", errors="replace")
        out = r.stdout or ""
        if "TITLE:" not in out:
            return {"recorded": 0, "found": 0, "slate": slate,
                    "why": "offline preview failed; is the Elixir tree built?"}
        body = out
    plays = _parse_elixir_plays(body, parse_legs)
    found = len(plays)
    if min_ev is not None:
        # The +EV subset only, for the simulated bettor. The push trigger keeps
        # recording everything shown, including the under-breakeven entries, so
        # nothing is lost by filtering here -- the two triggers are the +EV subset
        # and the whole set.
        plays = [p for p in plays if (p.get("ev") or 0.0) > min_ev]
    n = paperstore.record(slate, "elixir", plays, trigger=trigger)
    return {"recorded": n, "found": found, "eligible": len(plays),
            "slate": slate, "report": "shortlist_preview"}


# WHAT THE SIMULATED BETTOR WILL PLACE without being asked.
#
# Only entries the recommender itself calls +EV at its own quoted breakeven. That
# is a SELECTION and has to be named as one: it measures the recommender's +EV
# calls, which is a narrower and more flattering population than everything it
# says. The daily push records both -- it shows the best available even when
# nothing clears -- so the two triggers together give the +EV subset and the whole
# set, which is more informative than either alone.
#
# Zero rather than a margin, deliberately. A threshold like +5% would be a second
# unmeasured decision on top of an EV number this project has repeatedly found
# unreliable, and the point of the record is to find out whether the +EV calls are
# real. `ev_claimed` is stored on every row, so the answer can be bucketed by
# claimed edge later without re-running anything.
AUTO_MIN_EV = 0.0


def auto_place(slate: str | None = None) -> dict:
    """Let the simulated bettor act on whatever the board offers right now.

    WHY THIS EXISTS. The daily push records three to six entries, so `edge` needs
    a fortnight to reach a sample worth reading. The board changes continuously --
    the websocket and the extension rewrite it all day -- so a recommendation at
    11am is a genuinely different recommendation from the 5pm one, and PrizePicks
    entries lock at game time, which makes it a real placeable bet rather than a
    retrospective pick.

    WHAT STOPS IT BECOMING `max_by(line_edge)` AGAIN. Sampling the same board
    twelve times and keeping what looks best is that failure exactly, so:

      * the unique index dedupes on the LEG SET, so re-sampling an unchanged
        recommendation records nothing. The count grows only when the
        recommendation itself changes.
      * these rows are tagged `trigger='auto'` and never merged into the push's
        ROI without saying so -- see paperstore.by_trigger.
      * the threshold is the recommender's own +EV claim, recorded per row, not a
        number tuned to make the record look better.

    ELIXIR ONLY, and that is not an oversight. The batch report is generated once
    a day by a scrape that opens a headed Chrome; asking it for a fresh opinion
    hourly would cost a browser session and ~24 ParlayAPI credits each time, and
    it would return almost the same answer because its inputs have not changed.
    Elixir prices off the live board, so re-asking it is both cheap and
    meaningful.
    """
    slate = slate or paperstore.today()
    r = record_elixir(slate=slate, trigger="auto", min_ev=AUTO_MIN_EV)
    return r


def _parse_elixir_plays(body: str, parse_legs) -> list[dict]:
    """The numbered entries in an Elixir push.

        #1  [LOW]  19.0% EV  |  3-leg  |  need 5.5x+   [locks in 22h28m]
          - Ryan Nugent-Hopkins Over 0.5 Points  (LOW, 1 book, confirm active)

    SECTION IS NOT IN THE TEXT, so every Elixir entry is recorded under
    "shortlist". Inventing a finer split from the leg mix would be a guess, and a
    section that means something different per source would make the by-section
    table incomparable -- the one place these numbers are meant to be read side
    by side.

    ENTRIES UNDER BREAKEVEN ARE RECORDED TOO. The push shows the best available
    even when nothing clears, tagging them [UNDER BREAKEVEN], and dropping those
    would keep only the entries the model felt good about -- a flattering
    denominator. What was shown is what gets scored.
    """
    import re

    head = re.compile(
        r"^#(?P<n>\d+)\s+\[(?P<conf>HIGH|MED|LOW)\]\s+"
        r"(?P<ev>-?[\d.]+)%\s*EV\s*\|\s*(?P<legs>\d+)-leg\s*\|\s*"
        r"need\s+(?P<be>[\d.]+)x")
    out, cur = [], None
    for raw in (body or "").splitlines():
        m = head.match(raw.strip())
        if m:
            if cur:
                out.append(cur)
            cur = {"confidence": m.group("conf"),
                   "ev": float(m.group("ev")) / 100.0,
                   "section": "shortlist",
                   "breakeven": float(m.group("be")),
                   "legs": [], "_body": []}
            continue
        # BEST SINGLE LEG is explicitly "not placeable alone" in the push, so it
        # must not be swept into the entry above it as a fourth leg.
        if raw.strip().startswith("BEST SINGLE LEG"):
            break
        if cur is not None and raw.lstrip().startswith("- "):
            cur["_body"].append(raw)
    if cur:
        out.append(cur)

    for p in out:
        p["legs"] = parse_legs("\n".join(p.pop("_body")), "elixir")
    return [p for p in out if p["legs"]]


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
                    help="record BOTH recommenders: the batch report's TOP "
                         "PLAYS and the Elixir shortlist")
    ap.add_argument("--source", choices=("batch", "elixir", "both"),
                    default="both", help="which recommender to record")
    ap.add_argument("--auto", action="store_true",
                    help="let the simulated bettor place any +EV entry the "
                         "board offers right now (Elixir only; tagged 'auto' "
                         "and never merged into the push's ROI)")
    ap.add_argument("--batch-auto", action="store_true",
                    help="record the batch report's +EV entries as the batch "
                         "simulated bettor (tagged 'auto'). Run right after an "
                         "intraday scan; the 17:25 --record keeps the one "
                         "report a human was sent under trigger 'push'")
    ap.add_argument("--calibration", action="store_true",
                    help="what each recommender claimed against what it "
                         "returned, with the sample and the unresolved bound")
    ap.add_argument("--triggers", action="store_true",
                    help="the daily push against the simulated bettor")
    ap.add_argument("--settle", action="store_true",
                    help="grade every pending entry that can be graded")
    ap.add_argument("--slate", help="one slate date, for --settle")
    ap.add_argument("--sections", action="store_true")
    ap.add_argument("--suppressed", action="store_true")
    ap.add_argument("--days", type=float, default=60.0)
    a = ap.parse_args()

    # ONLY THE THREE SCHEDULED BRANCHES GET A RUN ROW. --sections, --triggers,
    # --suppressed and the bare scoreboard are things a human types to read a
    # number; filing a run for those would put hand-typed reads into the table
    # whose whole purpose is reporting on UNATTENDED work, and turn `runs` into
    # a count of how often somebody looked.
    if a.auto:
        with runlog.track("paper_auto") as rec:
            r = auto_place()
            rec.update(found=r.get("found", 0), eligible=r.get("eligible", 0),
                       recorded=r.get("recorded", 0))
            print(f"auto: {r.get('found', 0)} play(s) offered, "
                  f"{r.get('eligible', 0)} cleared +EV, "
                  f"{r['recorded']} newly placed"
                  + (f"  [{r['why']}]" if r.get("why") else ""))
            if r.get("found") and not r.get("recorded"):
                print("  (nothing new -- the same recommendation is not a "
                      "second bet; the leg set is deduped)")
            # A `why` HERE IS THE BETTOR REFUSING, NOT BREAKING. auto_place
            # returns one when the board offers nothing it calls +EV, which is
            # the correct answer on a thin slate and must not read as a fault.
            # The two record paths below are the opposite case: theirs names an
            # input that was supposed to be there and was not.
            if r.get("why"):
                rec.update(refused=r["why"])
        return 0

    if a.batch_auto:
        # Its own run row and its own job name: the intraday scans are a
        # different cadence from the 17:25 record, and one freshness rule
        # cannot judge both -- the same argument shared/runlog.py's JOB_KIND
        # makes for paper_auto against paper_record.
        with runlog.track("paper_batch_auto") as rec:
            r = record_today(trigger="auto", min_ev=AUTO_MIN_EV)
            rec.update(found=r.get("found", 0), recorded=r.get("recorded", 0))
            print(f"batch bettor {r.get('report', '?')}: "
                  f"{r.get('found', 0)} +EV play(s), "
                  f"{r.get('recorded', 0)} newly placed"
                  + (f"  [{r['why']}]" if r.get("why") else ""))
            # A SCAN THAT OFFERED NOTHING +EV IS NOT A FAULT. 2026-10-11's
            # 11:03 report led with "NOTHING IS +EV TODAY", which is the
            # correct answer on a thin slate and must not read as a broken job.
            if not r.get("found"):
                rec.update(refused="nothing +EV on the board")
        return 0

    if a.calibration:
        rows = paperstore.calibration(days=a.days)
        if not rows:
            print("not enough settled entries yet to compare a claim against "
                  "a return")
            return 0
        print(f"{'source':8} {'trigger':8} {'n':>4} {'won':>4} {'lost':>5} "
              f"{'claimed':>9} {'returned':>9} {'gap':>9} {'unresolved':>11}")
        print("-" * 76)
        for r in rows:
            c = f"{r['claimed']*100:+.1f}%" if r["claimed"] is not None else "-"
            rl = f"{r['realized']*100:+.1f}%" if r["realized"] is not None else "-"
            g = f"{r['gap']*100:+.1f}pp" if r["gap"] is not None else "-"
            print(f"{r['source']:8} {r['trigger']:8} {r['entries']:4} "
                  f"{r['won']:4} {r['lost']:5} {c:>9} {rl:>9} {g:>9} "
                  f"{r['unresolved']:>11}")
        print()
        print(f"Slates younger than {paperstore.SETTLE_MATURITY_D} days are "
              f"excluded: a loss resolves on one known miss and a win needs "
              f"every leg, so a fresh ROI is biased down, not merely noisy.")
        print("`unresolved` entries are still ungradeable with every known leg "
              "HIT, so each can still win. A gap is evidence only once the "
              "bound excludes the claim -- see paperstore.calibration.")
        return 0

    if a.triggers:
        rows = paperstore.by_trigger(days=a.days)
        if not rows:
            print("nothing recorded yet")
            return 0
        print(f"{'trigger':<8} {'rec':>4} {'set':>4} {'grade%':>7} {'won':>4} "
              f"{'lost':>4} {'roi':>8}")
        print("-" * 44)
        for d in rows:
            roi = f"{d['roi']:+.1%}" if d.get("roi") is not None else "-"
            print(f"{d['trigger']:<8} {d.get('recorded', 0):>4} "
                  f"{d['entries']:>4} {d.get('gradeable_pct', 0):>6.0f}% "
                  f"{d.get('won', 0):>4} {d.get('lost', 0):>4} {roi:>8}")
        print()
        print("push = what a human was actually sent, including entries under")
        print("       breakeven. auto = a bot placing every +EV call it saw.")
        print("THESE ARE DIFFERENT QUESTIONS and are never summed: sampling one")
        print("board repeatedly and keeping the best is how max_by(line_edge)")
        print("maximised reported edge by selecting the worst data.")
        return 0

    if a.record:
        # BOTH BY DEFAULT. Recording only one would make the by-source table look
        # like a comparison while being a measurement of one thing.
        with runlog.track("paper_record") as rec:
            failures = []
            if a.source in ("batch", "both"):
                r = record_today()
                print(f"batch  {r.get('report', '?')}: found "
                      f"{r.get('found', 0)} play(s), recorded "
                      f"{r['recorded']} new"
                      + (f"  [{r['why']}]" if r.get("why") else ""))
                rec.update(batch_found=r.get("found", 0),
                           batch_recorded=r.get("recorded", 0))
                if r.get("why"):
                    failures.append(f"batch: {r['why']}")
            if a.source in ("elixir", "both"):
                r = record_elixir()
                print(f"elixir {r.get('report', '?')}: found "
                      f"{r.get('found', 0)} play(s), recorded "
                      f"{r['recorded']} new"
                      + (f"  [{r['why']}]" if r.get("why") else ""))
                rec.update(elixir_found=r.get("found", 0),
                           elixir_recorded=r.get("recorded", 0))
                # THE ELIXIR HALF'S `why` WAS PRINTED AND DROPPED -- only the
                # batch branch folded into the old flag. So "offline preview
                # failed; is the Elixir tree built?" left this job exiting 0 with
                # half the comparison missing, and the by-source table then
                # reads as a measurement of one recommender rather than a
                # comparison of two.
                if r.get("why"):
                    failures.append(f"elixir: {r['why']}")
            # `return 0 if ok else 0` STOOD HERE: the flag was computed, folded
            # over one of the two sources, and then discarded by a conditional
            # whose two branches are the same value. So the 17:25 job that exists
            # to capture the 17:00 report said `ok` when there was NO REPORT ON
            # DISK -- which does not mean "nothing to record", it means the 17:00
            # scan produced nothing. `fail` and not `decline`: neither `why` is a
            # precondition this job does not own, it owns reading the report it
            # is scheduled 25 minutes after.
            if failures:
                rec.fail("; ".join(failures))
                return 1
        return 0

    if a.settle:
        with runlog.track("paper_settle") as rec:
            slates = ([a.slate] if a.slate else
                      sorted({e["slate_date"] for e in paperstore.pending()}))
            if not slates:
                print("nothing pending")
                rec.update(slates=0, settled=0)
                return 0
            settled = 0
            for s in slates:
                t = paperstore.settle_slate(s)
                settled += t["settled"]
                print(f"{s}: settled {t['settled']}  won {t.get('won', 0)}  "
                      f"lost {t.get('lost', 0)}  void {t.get('void', 0)}  "
                      f"ungradeable {t.get('ungradeable', 0)}"
                      + (f"  (retried {t['retried']}, "
                         f"newly resolved {t.get('resolved', 0)})"
                         if t.get("retried") else ""))
            # `settled` AND `slates` BOTH, because zero settled over four slates
            # and zero settled over zero slates are different days and only the
            # first is worth looking at. Not a failure either way: an ungradeable
            # slate is an outcome feed that has not caught up, which this job
            # does not own and cannot hurry.
            rec.update(slates=len(slates), settled=settled)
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
        print("A FLASH LINE IS NO LONGER A REASON: settlement compares the "
              "player's actual")
        print("value, which does not depend on the line, so a 0.5 promo line "
              "grades fine.")
        print("A low grade% now means no outcome in the archive for at least "
              "one leg -- a")
        print("player ungraded that date, esports (no outcome feed at all), or "
              "a season")
        print("total that no single game can settle.")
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
