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

# The questions worth asking of this archive every day live in
# agents/registry.py's ANALYST.goal -- see the note below _agent() for why this
# module no longer keeps its own copy. Read lazily so importing this module
# does not drag the registry in.
def _standing_questions() -> str:
    return _agent().goal.strip()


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


# THE BRIEFING AND THE QUESTIONS BOTH LIVE IN agents/registry.py NOW, and they
# had already drifted apart in both directions -- which is why this is a fix
# rather than tidying.
#
# This module has its own entry point (run_analyst.cmd runs `python -m
# agents.analyst`, not `python -m agents run analyst`), so it assembled its own
# system prompt by hand and inlined its own copy of the house rules. Measured
# 2026-10-12:
#
#   * the REGISTRY's goal had seven standing questions, 3,118 characters; this
#     module's had five, 1,075. "WHAT DATA IS MISSING THAT WOULD CHANGE A
#     DECISION?" had never been asked on the path that actually runs daily.
#   * this module's briefing was the richer of the two at 1,012 characters
#     against 403, because it restated HOUSE_RULES inline -- a second copy of
#     the four measured failures, free to drift from the original.
#   * NEITHER PATH GAVE THE ANALYST ITS LESSONS. agents/grader.py had 1,709
#     characters of them, including the capture-failure false positive that
#     runner._system's own docstring calls "the only part of this that has
#     demonstrably worked". The agent it worked on could not read it.
#
# runner.system_prompt is the single assembly: HOUSE_RULES, the registry
# briefing, and the lessons. The one line this module's briefing had that the
# registry's lacked was moved there rather than dropped.
def _agent():
    from agents.registry import AGENTS

    return AGENTS["analyst"]


def _briefing() -> str:
    from agents import runner

    return runner.system_prompt(_agent())

EXPECTED = (
    "A short report. Each finding on its own line, with the numbers and the "
    "sample size (legs AND distinct games) that support it. State plainly "
    "where the sample is too small to conclude anything. End with the single "
    "thing most worth a human's attention.")


def _run_cli(prompt: str) -> str:
    from agents import claude_cli

    return claude_cli.ask(f"{prompt}\n\n{EXPECTED}", system=_briefing())


def run(question: str | None = None, dry_run: bool = False) -> str:
    prompt = question or _standing_questions()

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
