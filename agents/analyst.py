"""The data analyst: reads the archive, reports what it finds, changes nothing.

    python -m agents.analyst                      # today's standing questions
    python -m agents.analyst --ask "..."          # one question
    python -m agents.analyst --dry-run            # show the setup, call nothing

WHY THIS ONE FIRST. It is the only agent whose worst case is a wrong sentence
in a file. It has no write path -- see agents/tools.py, where the fence is a
keyword allowlist over a `mode=ro` SQLite handle rather than an instruction --
so it can be given wide latitude to look wherever it likes.

ONE BACKEND. It drives the Claude Code installation already on this box
through agents/claude_cli.py: no second API key, no per-token cost, and a
stronger model than the free tier of anything else.

THE CREWAI BACKEND WAS REMOVED 2026-10-11, and it had already stopped being
runnable. It was kept "so this is not locked to one vendor's CLI", which reads
well until you check it: `agent_api_key` was unset, `litellm` was not installed
in the venv, so `--backend crew` died on import rather than falling back. A
fallback that cannot execute is not a fallback, it is 12 MB of dependency and a
second code path to keep in sync with the one that runs.

It also could not have matched the sandbox. agents/claude_cli.py pins
`--tools ""`, `--strict-mcp-config`, `--restricted` and
`--permission-prompts none`; CrewAI's equivalent was the tool list alone, and
agents/mcp_server.py records an early adversarial run reading
config.local.json through a Bash call no rule had approved. If a second vendor
is ever wanted, the thing to port is that sandbox, not this code.

The archive is still reached through the three tools in agents/tools.py, now
over MCP only -- one fence rather than two to keep in sync.

WHAT IT IS TOLD NOT TO DO, and why each one is here rather than assumed:

  * Legs inside one game are not independent. This project has measured that
    repeatedly; a rate over 500 legs from 3 games is a sample of 3.
  * Don't join `board` to `outcomes` by hand. `v_graded_legs` carries the
    lookahead guard; the hand join silently includes lines read after first
    pitch and inflates everything.
  * Say the sample size and say when it is too small. On 2026-09-26 the shadow
    log read 0.571 against 0.611 and BOTH intervals spanned breakeven in both
    directions -- reporting that as "Elixir is better" would be the exact
    failure this repo keeps finding.
  * Never recommend enabling anything. A simulation here may only ever turn
    something OFF. run/alerts.py has worked this way since long before agents.

TRACED TO LANGFUSE when keys are present, and silently not when they are
absent -- the analyst has to be runnable on a box with no observability set
up, or the first thing anyone does is skip it.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

from shared.config import get_langfuse_keys

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "agents"

# The questions worth asking of this archive every day. Deliberately about
# WHETHER THE MACHINE IS HONEST rather than about finding an edge: every real
# finding this project has produced came from distrusting a number, not from
# searching for a winner.
STANDING_QUESTIONS = """
1. Is the graded archive growing? Compare legs captured per game_date over the
   last 10 days. Where a day is far below its neighbours, CHECK THE SCHEDULE
   BEFORE CONCLUDING ANYTHING: count rows in `games` for that date and compare
   legs-per-game, because real slates vary enormously -- MLB Mondays and
   Thursdays are travel days and 2026-09-21 genuinely had three games league
   wide. A capture failure shows up as legs-per-game collapsing, not as fewer
   games. If `games` is also low, the question moves to whether the SCHEDULE
   sync was short, and a light day is the likelier answer.
2. Is any scheduled job failing, slow, or ABSENT from v_job_health entirely?
3. In v_tier_sides, does any tier and takeable side clear 0.550 (what a 3-pick
   needs) with its interval clear of it, counting GAMES not legs?
4. In v_calibration, is the book's devigged probability still tracking the
   outcome, or has it drifted?
5. Anything in the data that looks wrong rather than merely unprofitable --
   a rate that is impossible, a count that collapsed, a column of nulls.
""".strip()


def _langfuse():
    """Tracing handler, or None. Absence must never be fatal."""
    public, secret, host = get_langfuse_keys()
    if not (public and secret):
        return None
    try:
        from langfuse import Langfuse

        return Langfuse(public_key=public, secret_key=secret, host=host)
    except Exception as e:  # noqa: BLE001 -- observability must not break work
        print(f"langfuse unavailable, continuing untraced: {e}", file=sys.stderr)
        return None


# The backstory belongs to the analyst. It was shared between the two backends
# deliberately, so the sceptical briefing could not become whichever one was
# edited last; with CrewAI gone there is one reader and the same reason to keep
# it in one place.
BRIEFING = (
    "You are a betting data analyst auditing an archive that has repeatedly "
    "fooled its own authors. A ranking rule once maximised reported edge by "
    "selecting the worst-quality book. The payout table said 3-picks paid "
    "6.0x while the app actually quoted 5.5x, so every EV was overstated. "
    "Reported ROI read -16.6% because 37 refunds were counted as total losses "
    "when the real figure was -7.1%. Correlation lifts for specific player "
    "pairs looked strong and replicated at r=0.027.\n\n"
    "So you are sceptical by default. You count DISTINCT GAMES, not legs, "
    "because legs inside one game move together -- 500 legs from 3 games is a "
    "sample of 3. You quote the sample size with every rate and you say when "
    "it is too small to mean anything; that is a finding, not a failure. You "
    "prefer the v_ views because they carry the lookahead guard, and you never "
    "join board to outcomes by hand. You never recommend switching anything "
    "ON; you may recommend switching something OFF.\n\n"
    "Your tools are read-only by construction. Do not ask for more.")

EXPECTED = (
    "A short report. Each finding on its own line, with the numbers and the "
    "sample size (legs AND distinct games) that support it. State plainly "
    "where the sample is too small to conclude anything. End with the single "
    "thing most worth a human's attention.")


def _run_cli(prompt: str) -> str:
    from agents import claude_cli

    return claude_cli.ask(f"{prompt}\n\n{EXPECTED}", system=BRIEFING)


def run(question: str | None = None, dry_run: bool = False) -> str:
    prompt = question or STANDING_QUESTIONS

    if dry_run:
        _dry_run(prompt)
        return ""

    # RECORDED IN THE RUN LOG, because "did the analyst run last night" has to
    # be answerable from the same place as every other job. Langfuse holds what
    # it thought and what it cost; v_job_health holds whether it ran at all,
    # and those are different questions -- a run that never started leaves no
    # trace in Langfuse by definition.
    #
    # An --ask is a person at a keyboard and is not recorded: it would make the
    # log claim a daily cadence the schedule does not have, and mixing the two
    # is how a job looks healthy because somebody ran it by hand on the day it
    # failed.
    if question:
        result = _ask(prompt)
        print(result)
        return _write_report(prompt, result)

    from shared import runlog

    with runlog.track("analyst") as rec:
        result = _ask(prompt)
        # `backend` stayed in the run log after CrewAI was removed: the rows
        # written before 2026-10-11 carry "cli" or "crew" and a column that
        # silently stops being written reads as missing data rather than a
        # retired choice.
        rec.update(backend="cli", chars=len(result))
    print(result)
    return _write_report(prompt, result)


def _ask(prompt: str) -> str:
    return _run_cli(prompt)


def _dry_run(prompt: str) -> None:
    from agents import claude_cli

    cli = claude_cli.find_cli()
    print(f"claude  : {cli or 'NOT FOUND'}")
    print(f"tools   : {', '.join(claude_cli.TOOLS)}")
    print("sandbox : --tools '' (no Bash/Read/Glob/WebFetch), "
          "--strict-mcp-config, --restricted, --permission-prompts none")
    p, _s, host = get_langfuse_keys()
    print(f"langfuse: {'configured -> ' + host if p else 'not configured'}")
    print(f"\nwould ask:\n{prompt}")


def _write_report(prompt: str, result: str) -> str:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OUT_DIR / f"analyst_{stamp}.md"
    path.write_text(f"# Analyst report {stamp}\n\n## Asked\n\n{prompt}\n\n"
                    f"## Found\n\n{result}\n", encoding="utf-8")
    print(f"\nwritten to {path}")
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ask", help="one question instead of the standing set")
    ap.add_argument("--dry-run", action="store_true",
                    help="show the configuration and the prompt, call nothing")
    a = ap.parse_args()
    run(question=a.ask, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
