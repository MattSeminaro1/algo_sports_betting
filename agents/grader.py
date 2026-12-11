"""How good are the agents, measured against something other than their word.

    python -m agents.grader                 # the scorecard
    python -m agents.grader --lessons       # what the scorecard has taught
    python -m agents.grader --json

WHY NOT ASK THE AGENT. Every agent in this repo writes a confident report, and
several have been confidently wrong: the analyst called a travel Monday a capture
failure, the writer dated a retirement a day late, the coverage audit proposed
reclassifying three leagues and was stopped by a test. A grade derived from the
report is a grade of the prose. So every measure here comes from a source the
agent does not write:

    did it run              shared/runlog.py (the runner writes it, not the agent)
    did it cost more        the CLI's own envelope, via Langfuse/LAST_COST
    did it change anything  git, after the fact
    DID THE CHANGE SURVIVE  git, days later -- reverted or still standing
    did the number move     the archive, before and after

THE SURVIVAL MEASURE IS THE ONE THAT MATTERS and the only one that needs time.
A patch that passed the tests and was reverted a day later was not a good patch;
a patch nobody has touched in a week probably was. That is a weak signal per
commit and a strong one over thirty, which is the right shape for judging an
agent rather than a change.

WHAT THIS IS NOT
----------------
It is NOT reinforcement learning, and calling it that would be a lie worth
avoiding: nothing here updates model weights. These agents run on the Claude
Code subscription through a CLI -- there is no gradient, no reward head, no
fine-tune. What it does instead is the thing that actually improved an agent in
this repo: a measured failure becomes a line in that agent's briefing, and the
next run reads it.

That loop has already run once by hand and it worked. The analyst's first report
called 2026-09-21 a silent capture failure; the prompt had asserted that a low
day MEANS a failure; three MLB games were genuinely scheduled. The prompt was
corrected to check the schedule first and the re-run found something real. This
module automates the bookkeeping of that, not the judgement in it -- a lesson is
only recorded when an oracle disagreed with the agent, never when the agent
disagreed with itself.

WHY A LESSON NEEDS AN ORACLE, spelled out because the failure mode is subtle: an
agent's own output fed back to it is an amplifier. Record "the analyst said X"
as a lesson and X becomes doctrine whether or not X was true. Record "the analyst
said X and the archive said not-X" and the correction is real. So `add_lesson`
takes evidence and the CLI refuses to write one without it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "agents"
# NEXT TO THE CODE, NOT UNDER data/. The first version put these in
# data/agents/lessons/ and they were silently gitignored -- `data/` with a
# trailing slash means git never descends, so no negation inside it can work.
# Moving them was the better fix anyway: a lesson is not derived data like a
# board or a report, it is part of what the agent IS, read into its briefing on
# every run beside HOUSE_RULES and its own brief. Unversioned, the team would
# silently relearn every mistake on a fresh checkout.
LESSON_DIR = Path(__file__).resolve().parent / "lessons"

# A commit is judged SURVIVED once it has stood this long unreverted. Two days
# rather than two hours: the same-day revert is the common case (a patch that
# breaks something noticed that evening), and anything still standing after two
# nightly runs of every job has been exercised rather than merely ignored.
SURVIVAL_H = 48.0


def _git(*args: str):
    from agents import fence

    return fence.git(*args)


def runs(agent: str, days: float = 14.0) -> list[dict]:
    """Every recorded run, newest first, with its metrics parsed."""
    from shared import db

    import time

    since = time.time() - days * 86400
    out = []
    for r in db.connect().execute(
            "SELECT run_id, started_ts, ended_ts, duration_s, status, error, "
            "metrics FROM runs WHERE job = ? AND started_ts >= ? "
            "ORDER BY run_id DESC", (agent, since)):
        d = dict(r)
        try:
            d["m"] = json.loads(d.pop("metrics") or "{}")
        except (TypeError, ValueError):
            d["m"] = {}
        out.append(d)
    return out


def commit_survived(sha: str) -> tuple[bool | None, str]:
    """Is this commit still standing? (None = too soon to say.)

    Three ways a patch stops counting as good, and the first two are the ones
    that happen:

      * REVERTED. `git revert` writes "Revert ..." naming the sha, and a hand
        revert usually says the sha too.
      * GONE from the branch entirely -- a reset, a force-push, a rebase that
        dropped it.
      * still there, but younger than SURVIVAL_H, which is not yet evidence.
    """
    if not sha:
        return None, "no commit"

    present = _git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0
    if not present:
        return False, "no longer in the branch (reset, rebase or force-push)"

    reverts = _git("log", f"--grep=Revert.*{sha[:7]}", "--oneline",
                   f"{sha}..HEAD").stdout.strip()
    if reverts:
        return False, f"reverted by {reverts.splitlines()[0]}"

    age_h = _commit_age_h(sha)
    if age_h is None:
        return None, "cannot date the commit"
    if age_h < SURVIVAL_H:
        return None, f"only {age_h:.0f}h old; {SURVIVAL_H:.0f}h needed"
    return True, f"standing {age_h / 24:.1f}d"


def _commit_age_h(sha: str) -> float | None:
    out = _git("show", "-s", "--format=%ct", sha).stdout.strip()
    try:
        import time

        return (time.time() - int(out)) / 3600.0
    except (TypeError, ValueError):
        return None


def scorecard(agent: str, days: float = 14.0) -> dict:
    """One agent's record. Counts, not adjectives."""
    rs = runs(agent, days)
    if not rs:
        return {"agent": agent, "runs": 0}

    commits = [r["m"].get("commit") for r in rs if r["m"].get("commit")]
    survived = [commit_survived(c) for c in commits]

    # CHANGING NOTHING IS NOT A FAILURE and must not be scored as one. On
    # 2026-09-29 the SRE examined four failures, found every one environmental
    # or already fixed, and changed no code -- the correct outcome, and the one
    # a naive "productivity" metric would punish into inventing a patch.
    return {
        "agent": agent,
        "runs": len(rs),
        "failed": sum(1 for r in rs if r["status"] == "failed"),
        "orphaned": sum(1 for r in rs
                        if r["status"] == "running"
                        and r["started_ts"] < _hours_ago(3)),
        "no_change": sum(1 for r in rs if r["m"].get("changed") == 0),
        "commits": len(commits),
        "self_committed": sum(1 for r in rs if r["m"].get("self_committed")),
        "rejected_scope": sum(1 for r in rs if r["m"].get("rejected") == "scope"),
        "rejected_tests": sum(1 for r in rs if r["m"].get("rejected") == "tests"),
        "survived": sum(1 for ok, _ in survived if ok is True),
        "reverted": sum(1 for ok, _ in survived if ok is False),
        "too_soon": sum(1 for ok, _ in survived if ok is None),
        "cost_usd": round(sum(float(r["m"].get("cost_usd") or 0) for r in rs), 2),
        "median_s": _median([r["duration_s"] for r in rs if r["duration_s"]]),
        "detail": [{"sha": c, "verdict": v[0], "why": v[1]}
                   for c, v in zip(commits, survived)],
    }


def _hours_ago(h: float) -> float:
    import time

    return time.time() - h * 3600


def _median(xs: list[float]) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    return round(xs[len(xs) // 2], 1) if xs else None


# ------------------------------------------------------------------ lessons

def lesson_path(agent: str) -> Path:
    return LESSON_DIR / f"{agent}.md"


def lessons(agent: str) -> str:
    p = lesson_path(agent)
    return p.read_text(encoding="utf-8") if p.exists() else ""


def add_lesson(agent: str, claim: str, oracle: str, correction: str) -> Path:
    """Record that an agent was wrong, and what the check said instead.

    EVIDENCE IS REQUIRED, not encouraged. `oracle` is what a source the agent
    does not write said -- a query result, a git fact, a schedule. Without it
    this becomes a way to teach an agent its own mistakes as doctrine, which is
    worse than teaching it nothing: an unverified correction is indistinguishable
    from a verified one once it is in the briefing.
    """
    if not (claim.strip() and oracle.strip() and correction.strip()):
        raise ValueError("a lesson needs the claim, the oracle and the "
                         "correction; an unverified lesson is doctrine")
    LESSON_DIR.mkdir(parents=True, exist_ok=True)
    p = lesson_path(agent)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d")
    entry = (f"\n## {stamp}\n\n"
             f"**It said:** {claim.strip()}\n\n"
             f"**The check said:** {oracle.strip()}\n\n"
             f"**So:** {correction.strip()}\n")
    header = ("" if p.exists() else
              f"# What {agent} has been wrong about\n\n"
              f"Appended by agents/grader.py when an ORACLE disagreed with the "
              f"agent -- never when the agent disagreed with itself. Injected "
              f"into its briefing, so it is read before the next run.\n")
    with p.open("a", encoding="utf-8") as fh:
        fh.write(header + entry)
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=float, default=14.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--lessons", action="store_true",
                    help="print each agent's recorded corrections")
    ap.add_argument("--agent", help="just this one")
    a = ap.parse_args()

    from agents.registry import AGENTS

    names = [a.agent] if a.agent else sorted(AGENTS)

    if a.lessons:
        for n in names:
            body = lessons(n)
            print(f"\n{'=' * 60}\n{n}\n{'=' * 60}")
            print(body.strip() or "  (nothing recorded)")
        return 0

    cards = [scorecard(n, a.days) for n in names]
    if a.json:
        print(json.dumps(cards, indent=2))
        return 0

    print(f"{'agent':<15} {'runs':>4} {'fail':>4} {'none':>4} {'cmt':>4} "
          f"{'self':>4} {'rej':>4} {'kept':>4} {'rev':>4} {'$':>7}  median")
    print("-" * 78)
    for c in cards:
        if not c.get("runs"):
            print(f"{c['agent']:<15} {'never run':>4}")
            continue
        print(f"{c['agent']:<15} {c['runs']:>4} {c['failed']:>4} "
              f"{c['no_change']:>4} {c['commits']:>4} {c['self_committed']:>4} "
              f"{c['rejected_scope'] + c['rejected_tests']:>4} "
              f"{c['survived']:>4} {c['reverted']:>4} "
              f"{c['cost_usd']:>7.2f}  "
              f"{(str(c['median_s']) + 's') if c['median_s'] else '-'}")
        for d in c["detail"]:
            if d["verdict"] is False:
                print(f"{'':<15} └─ {d['sha']} NOT KEPT: {d['why']}")

    print("\nnone = ran and correctly changed nothing, which is not a failure.")
    print("self = committed its own work; gated anyway since 2026-09-29.")
    print("kept/rev = commits still standing / undone after "
          f"{SURVIVAL_H:.0f}h.")
    print("\nlessons: python -m agents.grader --lessons")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
