"""A daily summary of what the archive learned and whether the machine is well.

    python -m run.digest              # print it
    python -m run.digest --push       # and send it to the phone

DELIBERATELY NOT A BETTING ALERT
--------------------------------
This says what the data now shows and whether the pipeline is healthy. It never
says "place this bet" -- that is run/alerts.py, which is off until a rule
backtests. The separation matters: a digest you can trust to be boring is one
you will actually read every day, and the day it says something surprising you
will believe it.

WHAT IT LEADS WITH
------------------
Whatever is wrong, or nothing. A report that opens with the same three numbers
every morning trains you to stop opening it, and then the morning it matters
you have already stopped.
"""

from __future__ import annotations

import argparse
import datetime
import time
from pathlib import Path

from batch_pickem.payouts import IMPLIED_GOBLIN_PROB
from batch_pickem.pushes import outcome
from shared import db, identity, linestore, outcomestore, runlog

ROOT = Path(__file__).resolve().parent.parent

STALE_JOB_H = 30.0
# AN AGENT IS NOT A LATE BATCH JOB, and this digest had no way to tell the
# difference until runlog.summary started carrying `kind`. The morning push led
# with "writer last ran 3.1d ago" as its headline PROBLEM -- the writer is
# weekly, so 3.1d is healthy. f7c171e fixed the same false alarm for the Grafana
# panel by filling in runlog.JOB_KIND, and missed this because the digest
# computes staleness independently.
#
# Cadences vary from a weekly sweep to a ten-minute heartbeat, so there is no
# single freshness number for them. They are judged by their own run log and by
# check_missing_jobs in run/watchdog.py, which knows each one's expected window.
STALE_KINDS = ("batch",)


def _tiers(legs) -> dict:
    """{tier: [overs, DECIDED legs]}.

    A pushed leg produced no decision -- it voids and re-prices the entry a
    size down -- so it cannot reach the numerator and must not sit in the
    denominator either. Leaving it there biases every tier's rate downward by
    the push rate, and this figure is what the morning push leads with.
    Matches v_tier_sides and shared/boardedge.py, both of which have carried
    `is_push = 0` all along.
    """
    out: dict = {}
    for leg in legs:
        t = leg["tier"] or "standard"
        b = out.setdefault(t, [0, 0])
        r = outcome(leg["value"], leg["line"], "over")
        if r == "push":
            continue
        b[1] += 1
        if r == "win":
            b[0] += 1
    return out


AGENT_DIR = ROOT / "data" / "agents"
# Older than this and the analyst did not run last night, which is itself the
# thing to say. Set past a day so a late run is not reported as a missing one.
ANALYST_STALE_H = 30.0


def _analyst_lines() -> list[str]:
    """The analyst's closing line, or why there isn't one.

    SILENCE IS NOT A PASS. If the analyst has not run, this says so rather than
    omitting the section -- an absent section reads as "nothing found", which
    is the same mistake that let a dead daemon look healthy for eleven days.
    """
    reports = sorted(AGENT_DIR.glob("analyst_*.md"))
    if not reports:
        return ["ANALYST  no report yet (python -m agents.analyst)"]

    latest = reports[-1]
    age_h = (time.time() - latest.stat().st_mtime) / 3600.0
    if age_h > ANALYST_STALE_H:
        return [f"ANALYST  STALE -- last report {age_h / 24:.1f}d ago "
                f"({latest.name}); the daily run is not firing"]

    text = latest.read_text(encoding="utf-8", errors="replace")
    # The analyst is instructed to end with the one thing most worth attention.
    # Take the last non-empty line, stripped of the markdown emphasis it tends
    # to arrive wrapped in.
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()]
    line = tail[-1] if tail else "(empty report)"
    for mark in ("**Most worth attention:**", "**Most worth attention**:",
                 "Most worth attention:"):
        if mark in line:
            line = line.split(mark, 1)[1].strip()
            break
    line = line.replace("**", "").strip()
    return [f"ANALYST  ({age_h:.0f}h ago) {line[:400]}"]


def build(days: float = 1.0) -> tuple[str, str]:
    """(title, body). Title carries the headline so the lock screen is enough."""
    legs = outcomestore.graded_legs(limit=2_000_000)
    tiers = _tiers(legs)
    jobs = runlog.summary(days=14.0)
    # The threshold is runlog.ORPHAN_MIN_AGE_S, not a literal 3 * 3600 repeated
    # here, in run/watchdog.py and in the Grafana panel. It already is three
    # hours; naming it is what stops the next change to one of them from
    # leaving the other two behind.
    orphans = runlog.orphans()

    # --- what is wrong, if anything ---
    problems = []
    for j in jobs:
        if (j.get("kind", "batch") in STALE_KINDS
                and j["age_h"] is not None and j["age_h"] > STALE_JOB_H):
            problems.append(f"{j['job']} last ran {j['age_h'] / 24:.1f}d ago")
        last = runlog.last(j["job"]) or {}
        if last.get("status") == "failed":
            problems.append(f"{j['job']} FAILED: "
                            f"{(last.get('error') or '')[:80]}")
        # A DECLINE IS NOT A FAILURE AND IS NOT OK. Without this branch the
        # morning push reports a job that ran and refused as healthy, which is
        # the half of runlog's third status that costs something -- see
        # runlog.Run.decline. Named separately so the line reads as "it chose
        # not to", not as a crash.
        elif last.get("status") == runlog.DECLINED:
            problems.append(f"{j['job']} DECLINED: "
                            f"{(last.get('error') or '')[:80]}")
    if orphans:
        problems.append(f"{len(orphans)} run(s) killed mid-flight")
    conflicts = identity.stats()["conflicts"]
    if conflicts:
        problems.append(f"{conflicts} unresolved identit(y/ies)")

    try:
        from batch_pickem import daily
        if not daily._board_fresh():
            # The FILE is stale -- but the live bridge (the browser
            # extension riding a real PrizePicks tab) refreshes the `board`
            # DB table continuously whenever someone is browsing, and the
            # file check cannot see that. Leading with "STALE" while the
            # bridge has genuinely kept the board current all morning is
            # exactly the false alarm this digest exists to not be.
            from shared import boardstore
            live_age = boardstore.live_age_h()
            if live_age is None or live_age > daily.MAX_BOARD_AGE_H:
                age_str = daily._board_age_str()
                if live_age is not None:
                    age_str += f", bridge {live_age:.1f}h"
                problems.insert(0, f"board is STALE ({age_str})")
    except Exception:  # noqa: BLE001
        pass

    L = []
    if problems:
        L.append("!! " + "; ".join(problems[:4]))
        L.append("")

    # --- what the archive says ---
    L.append(f"ARCHIVE  {len(legs):,} graded legs")
    for tier in ("standard", "goblin", "demon"):
        b = tiers.get(tier)
        if not b or not b[1]:
            continue
        rate = b[0] / b[1]
        null = {"standard": 0.50, "goblin": IMPLIED_GOBLIN_PROB}.get(tier)
        tail = f" (vs {null:.0%})" if null else ""
        L.append(f"  {tier:<9} {rate:5.1%} over  n={b[1]:,}{tail}")

    ls = linestore.stats()
    L.append(f"  closing lines {ls['lines']:,} ({ls['line_matched']:,} matched)")

    # --- did the machine work ---
    L.append("")
    L.append("JOBS (14d)")
    for j in sorted(jobs, key=lambda x: x["job"]):
        state = "ok"
        last_status = (runlog.last(j["job"]) or {}).get("status")
        if last_status == "failed":
            state = "FAILED"
        elif last_status == runlog.DECLINED:
            state = "DECLINED"
        elif (j.get("kind", "batch") in STALE_KINDS
              and j["age_h"] is not None and j["age_h"] > STALE_JOB_H):
            state = "LATE"
        # Width 8, for DECLINED. At 7 that one state pushed its own row a
        # column right of every other line in the block.
        L.append(f"  {j['job']:<17} {state:<8} {j['runs']}x  "
                 f"last {j['age_h']:.0f}h  p50 {(j['p50_s'] or 0):.1f}s")
    if not jobs:
        L.append("  nothing has run")

    # --- how much of the board the live path reached yesterday ---
    #
    # REPORTED, NOT ALERTED, and that distinction is the whole point. The
    # scrape upserts every row as source="scrape" at 17:00, so coverage is a
    # sawtooth: ~0% right after the scrape, rebuilding through the evening as
    # the extension and the websocket deltas re-touch rows. Any threshold on
    # the LEVEL would fire daily at 17:01.
    #
    # It is also not a fault when it stays low -- the extension only captures
    # while a PrizePicks tab is open, and not opening one is a choice, not a
    # breakage. So this is a line in the morning digest rather than a push:
    # the number, the leagues it reached, and what the cheapest improvement
    # would have been.
    try:
        from shared import metrics

        peak = max((v for _t, v in metrics.series("board_live_pct", hours=24.0)),
                   default=None)
        if peak is not None:
            leagues = metrics.latest().get("board_live_leagues")
            L.append("")
            L.append(f"LIVE BOARD  peak {peak:.0f}% of rows re-touched in 24h"
                     + (f", {leagues:.0f} league(s) reached" if leagues else ""))
            # One /projections fetch converts a whole league at once, so the
            # biggest single un-reached league is the cheapest real gain --
            # naming it turns "coverage is low" into one click.
            row = db.connect().execute(
                "SELECT league, COUNT(*) - SUM(CASE WHEN source='live' THEN 1 ELSE 0 END) gap "
                "FROM board GROUP BY league ORDER BY gap DESC LIMIT 1").fetchone()
            total = db.connect().execute("SELECT COUNT(*) n FROM board").fetchone()["n"]
            if row and row["gap"] and total:
                L.append(f"            biggest gap: {row['league']} "
                         f"({row['gap']:,} rows, +{100 * row['gap'] / total:.0f} pts "
                         f"if you open that league once)")
    except Exception:  # noqa: BLE001 -- a reporting line must never fail the digest
        pass

    # --- is anything ready to alert on ---
    try:
        from shared import alerts
        ready = [n for n, b in alerts.backtest().items() if b.get("ready")]
        L.append("")
        L.append(f"ALERTS   {'ENABLED' if alerts.enabled() else 'off'}; "
                 f"{len(ready)} rule(s) backtest as ready")
    except Exception:  # noqa: BLE001
        pass

    # --- what the recommendations would have PAID ---
    #
    # The one number in this report that is about money rather than about
    # whether the machine ran. It is deliberately next to the tier hit rates
    # above and deliberately not the same thing: goblin legs land 65.9% and a
    # 3-pick containing one pays 3.5x, which loses. A leg rate and a return are
    # different questions and printing them adjacent is the honest way to show
    # it.
    try:
        from shared import paperstore

        pnl = paperstore.pnl(days=60.0)
        L.append("")
        if pnl.get("ready"):
            L.append(f"PAPER    {pnl['entries']} settled entries, "
                     f"{pnl['won']}W/{pnl['lost']}L/{pnl['void']}V  ->  "
                     f"ROI {pnl['roi']:+.1%}")
        else:
            L.append(f"PAPER    {pnl.get('why', 'no settled entries yet')}")
        # HOW MUCH OF THE BOARD THIS CAN SEE AT ALL, because the sections it
        # cannot grade are the ones with the biggest claimed EVs -- a promo entry
        # bets a flash line no book offers, so graded_legs has no counterpart.
        # BOTH RECOMMENDERS, so the morning push carries the comparison rather
        # than one number that silently belongs to whichever source happens to
        # have settled entries.
        for d in paperstore.by_source(days=60.0):
            roi = (f"{d['roi']:+.1%}" if d.get("roi") is not None
                   else f"nothing settled of {d.get('recorded', 0)}")
            L.append(f"         {d['source']:<7} {roi}")
        blind = [d for d in paperstore.by_section(days=60.0)
                 if d.get("gradeable_pct", 0) == 0 and d.get("recorded", 0)]
        if blind:
            L.append("         unmeasurable: "
                     + ", ".join(f"{d['section']} ({d['recorded']})"
                                 for d in blind))
    except Exception:  # noqa: BLE001 -- a reporting line must never fail the digest
        pass

    # --- what the analyst found overnight ---
    #
    # THE ANALYST WROTE TO data/agents/*.md AND NOBODY EVER OPENED IT. A daily
    # report nobody reads is worse than no report: it costs a run and creates
    # the belief that the data is being watched. The digest is already the one
    # thing read every morning, so the finding goes where the attention is.
    #
    # Only the closing line -- the analyst is told to end with the single thing
    # most worth a human's attention, and pasting the whole report here would
    # bury the pipeline status this digest exists for.
    try:
        L.append("")
        L.extend(_analyst_lines())
    except Exception:  # noqa: BLE001 -- never fail the digest over a report
        pass

    head = problems[0] if problems else f"{len(legs):,} legs, all green"
    title = f"algo {datetime.date.today():%b %d}: {head}"
    return title, "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--push", action="store_true", help="send to ntfy")
    a = ap.parse_args()

    with runlog.track("digest") as run:
        title, body = build()
        run.metric("pushed", bool(a.push))
    print(title)
    print()
    print(body)
    if a.push:
        from shared import notify
        notify.push(title=title, body=body)
        print("\n(pushed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
