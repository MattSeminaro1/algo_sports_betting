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

from batch_pickem.payouts import IMPLIED_GOBLIN_PROB
from batch_pickem.pushes import outcome
from shared import identity, linestore, outcomestore, runlog

STALE_JOB_H = 30.0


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


def build(days: float = 1.0) -> tuple[str, str]:
    """(title, body). Title carries the headline so the lock screen is enough."""
    legs = outcomestore.graded_legs(limit=2_000_000)
    tiers = _tiers(legs)
    jobs = runlog.summary(days=14.0)
    orphans = runlog.orphans(min_age_s=3 * 3600)

    # --- what is wrong, if anything ---
    problems = []
    for j in jobs:
        if j["age_h"] is not None and j["age_h"] > STALE_JOB_H:
            problems.append(f"{j['job']} last ran {j['age_h'] / 24:.1f}d ago")
        last = runlog.last(j["job"]) or {}
        if last.get("status") == "failed":
            problems.append(f"{j['job']} FAILED: "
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
        if (runlog.last(j["job"]) or {}).get("status") == "failed":
            state = "FAILED"
        elif j["age_h"] is not None and j["age_h"] > STALE_JOB_H:
            state = "LATE"
        L.append(f"  {j['job']:<17} {state:<7} {j['runs']}x  "
                 f"last {j['age_h']:.0f}h  p50 {(j['p50_s'] or 0):.1f}s")
    if not jobs:
        L.append("  nothing has run")

    # --- is anything ready to alert on ---
    try:
        from shared import alerts
        ready = [n for n, b in alerts.backtest().items() if b.get("ready")]
        L.append("")
        L.append(f"ALERTS   {'ENABLED' if alerts.enabled() else 'off'}; "
                 f"{len(ready)} rule(s) backtest as ready")
    except Exception:  # noqa: BLE001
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
