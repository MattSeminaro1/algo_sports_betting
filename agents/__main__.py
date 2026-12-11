"""The team, from one command.

    python -m agents                          # who is on the team, and state
    python -m agents status                   # same, with detail
    python -m agents ask analyst "..."        # question -- ALWAYS read-only
    python -m agents run writer               # its standing task
    python -m agents run sre --dry-run        # show the brief, call nothing
    python -m agents report pm                # the last thing it wrote

ASK IS ALWAYS READ-ONLY, for every agent, including the ones whose scheduled
runs rewrite this repository. You can ask the SRE why a job failed without that
being a way to make it patch something. `run` is the verb that lets an agent
act, and it is the one the scheduler uses.
"""

from __future__ import annotations

import argparse
import sys

from agents import runner
from agents.registry import AGENTS, get


def cmd_status(_args) -> int:
    rows = runner.status()
    print(f"{'agent':<15} {'profile':<11} {'last run':<12} {'cost':<8} "
          f"{'schedule':<26} role")
    print("-" * 110)
    for r in rows:
        age = (f"{r['age_h']:.0f}h ago" if r["age_h"] is not None
               else "never")
        state = r["status"]
        if state == "failed":
            age = f"FAILED {age}"
        cost = f"${r['cost_usd']:.2f}" if r["cost_usd"] else "-"
        print(f"{r['name']:<15} {r['profile']:<11} {age:<12} {cost:<8} "
              f"{r['schedule']:<26} {r['role']}")
        if r["error"]:
            print(f"{'':<15} └─ {r['error']}")
    print()
    from agents import budget

    print(f"budget: {budget.may_run()[1]}")
    print("traces: https://us.cloud.langfuse.com  (filter by agent name)")
    return 0


def cmd_ask(args) -> int:
    agent = get(args.agent)
    print(runner.ask(agent, " ".join(args.question), force=args.force))
    return 0


def cmd_run(args) -> int:
    agent = get(args.agent)
    r = runner.run(agent, force=args.force, dry_run=args.dry_run)
    if r.get("dry_run"):
        return 0
    if r.get("skipped"):
        return 0
    if not r.get("ok"):
        print(f"\n{args.agent}: {r.get('why')}", file=sys.stderr)
        for v in r.get("violations", []):
            print(f"  - {v}", file=sys.stderr)
        if r.get("branch"):
            print(f"  the attempt is on {r['branch']} -- read it, do not merge",
                  file=sys.stderr)
        return 1
    if r.get("commit"):
        print(f"\ncommitted {r['commit']}  ({len(r['changed'])} file(s))")
    return 0


def cmd_report(args) -> int:
    p = runner.latest_report(args.agent)
    if not p:
        print(f"{args.agent} has not written a report yet", file=sys.stderr)
        return 1
    print(p.read_text(encoding="utf-8"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="agents", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("status", help="every agent: last run, cost, state")

    a = sub.add_parser("ask", help="ask one agent a question (read-only)")
    a.add_argument("agent", choices=sorted(AGENTS))
    a.add_argument("question", nargs="+")
    a.add_argument("--force", action="store_true", help="ignore the budget cap")

    r = sub.add_parser("run", help="run an agent's standing task")
    r.add_argument("agent", choices=sorted(AGENTS))
    r.add_argument("--dry-run", action="store_true",
                   help="print the brief and the scope, call nothing")
    r.add_argument("--force", action="store_true", help="ignore the budget cap")

    p = sub.add_parser("report", help="print an agent's last report")
    p.add_argument("agent", choices=sorted(AGENTS))

    args = ap.parse_args()
    return {"status": cmd_status, "ask": cmd_ask, "run": cmd_run,
            "report": cmd_report}.get(args.cmd, cmd_status)(args)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
