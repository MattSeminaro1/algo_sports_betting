"""Whether an agent may run right now, given what the team has already spent.

THE SCARCE RESOURCE IS NOT MONEY. These agents run on the Claude Code
subscription, so `total_cost_usd` in the CLI envelope is notional -- the
envelope says `"costBasis": "list"`, meaning "what this would have cost at API
prices". Nobody is billed for it.

What IS scarce is the session quota, and it is shared with the human who owns
the box. On 2026-09-26 a single analyst run hit

    You've hit your session limit -- resets 6pm (America/Chicago)

which is a Pro plan limit, not a rate limit. Five agents firing unattended can
therefore lock their owner out of their own editor, and the failure is
particularly unpleasant because it happens at the moment the human sits down to
work rather than at the moment the agents misbehave.

The quota itself is not readable from here. Two proxies are:

  * ACCUMULATED NOTIONAL COST, summed from the run log. Not a bill -- a measure
    of how much model time the team has taken today.
  * A RECENT RATE LIMIT. If any agent was throttled in the last while, the
    right response is to stop sending, not to retry into it. This is the more
    reliable signal of the two, because it is the quota speaking directly.

Both are advisory by design: `--force` overrides, because a human at a keyboard
asking for something specific is a better judge than a daily cap. The cap
exists to stop unattended runs piling up, not to argue with the operator.
"""

from __future__ import annotations

import datetime
import json
import time

# MEASURED, NOT ESTIMATED, and the first measurement was thirty times the
# estimate. A sealed agent reading SQL is cheap; an agent that reads the
# REPOSITORY is not, because the codebase goes into context:
#
#     analyst (sealed, standing questions)   ~$0.14   15 turns   ~110s
#     analyst --ask (one question)           ~$0.01    2 turns    ~18s
#     writer (privileged, repo-wide pass)     $5.83   many turns  ~25min
#
# The cap was $6 on the guess that a privileged run cost ~$0.20. The writer's
# first real run spent $5.83 and would have blocked every other agent for the
# rest of the day.
#
# $25 is four repo-reading agents plus the cheap ones, with room for one to go
# wrong. THE NUMBER IS STILL NOT A BILL -- these run on the subscription. What
# it stands in for is session quota, and the honest reading of $5.83 per
# repo-wide run is that FOUR WRITE AGENTS ON A DAILY SCHEDULE WILL COMPETE WITH
# THEIR OWNER for a Pro plan's 5-hour window. Staggering them (see the
# schedules in agents/registry.py) matters more than the cap does.
DAILY_CAP_USD = 25.0

# How long to stay quiet after being throttled. Pro session windows reset on a
# clock rather than a sliding window, so this is a back-off, not a wait for the
# exact reset -- the next scheduled run will find out whether it cleared.
RATE_LIMIT_QUIET_MIN = 45.0


def _rows(since_ts: float) -> list[dict]:
    from shared import db

    return [dict(r) for r in db.connect().execute(
        "SELECT job, status, error, metrics, started_ts FROM runs "
        "WHERE started_ts >= ? ORDER BY started_ts DESC", (since_ts,))]


def spent_today() -> float:
    """Notional dollars the agents have taken since local midnight."""
    midnight = datetime.datetime.now().replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    total = 0.0
    for r in _rows(midnight):
        try:
            m = json.loads(r["metrics"] or "{}")
        except (TypeError, ValueError):
            continue
        total += float(m.get("cost_usd") or 0.0)
    return round(total, 4)


def recent_rate_limit() -> float | None:
    """Minutes since an agent was last throttled, or None."""
    since = time.time() - RATE_LIMIT_QUIET_MIN * 60
    for r in _rows(since):
        if r["status"] == "failed" and "rate limited" in (r["error"] or ""):
            return round((time.time() - r["started_ts"]) / 60.0, 1)
    return None


def may_run(force: bool = False) -> tuple[bool, str]:
    """(allowed, why). The `why` is printed either way -- a run that proceeds
    should still say what it is spending against."""
    spent = spent_today()
    throttled = recent_rate_limit()

    if force:
        return True, f"forced (${spent:.2f} spent today)"
    if throttled is not None:
        return False, (
            f"an agent was rate limited {throttled:.0f} min ago; holding off "
            f"for {RATE_LIMIT_QUIET_MIN:.0f} min so unattended runs do not eat "
            f"the session quota you need. Override with --force.")
    if spent >= DAILY_CAP_USD:
        return False, (
            f"the team has taken ${spent:.2f} of model time today, over the "
            f"${DAILY_CAP_USD:.2f} soft cap. This is notional, not a bill -- "
            f"the cap is here to catch an agent looping. Override with "
            f"--force.")
    return True, f"${spent:.2f} of ${DAILY_CAP_USD:.2f} notional used today"
