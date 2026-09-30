"""One way to run an agent, so five agents are not five sets of bugs.

WHAT A RUN IS

    budget -> prompt -> model -> (if it wrote code) fence -> tests -> commit
                                                          \\-> revert + park

The shape is not new: run/coverage_audit.py and run/agent_daemon.py both
already refuse a dirty tree, gate the patch on the test suite, and reset when
it fails. What is new is that it is written once, so a sixth agent inherits the
gate rather than reimplementing three quarters of it.

ASKING IS NOT RUNNING, and the difference is enforced rather than documented.
`ask()` uses the SEALED profile for every agent, including the ones whose
scheduled runs may rewrite the repository. Asking the SRE why a job failed must
not be a way to get the SRE to patch something -- a question is a question, and
an agent that can answer one by editing a file has turned a read into a write.

THE ORDER OF THE GATES MATTERS. Scope is checked BEFORE the tests, because the
test suite is not an authority on remit: a patch that rewrites the payout table
can pass every test in this repo and still be exactly the change no agent is
allowed to make. Tests catch broken; the fence catches out-of-bounds.
"""

from __future__ import annotations

import datetime
import json
import sys
import time
from pathlib import Path

from agents import budget, fence
from agents.registry import HOUSE_RULES, Agent

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "agents"

EXPECTED_OUTPUT = (
    "A short report. Each finding on its own line, with the numbers and the "
    "sample size (legs AND distinct games) behind it. Say plainly where the "
    "sample is too small to conclude anything. End with the single thing most "
    "worth a human's attention.")


def _system(agent: Agent) -> str:
    return f"{HOUSE_RULES}\n\n{agent.briefing}".strip()


def _context(agent: Agent, consume: bool = True) -> str:
    """Facts injected into the prompt for sealed agents.

    A sealed agent has SQL and nothing else -- no Read, no Glob -- so it cannot
    open another agent's report. Rather than widen the fence to let the PM read
    files, the runner fetches what it needs and pastes it in. Bounded, cheap,
    and it cannot be turned into a way to read config.local.json.

    `consume=False` for a preview: reading the inbox normally moves it aside so
    it is acted on once, and a --dry-run that silently swallowed tonight's
    watchdog findings would be a preview with a destructive side effect.
    """
    parts = []
    if "reports" in agent.context:
        parts.append("=== the team's latest reports ===")
        for other in sorted(OUT_DIR.glob("*_2*.md"))[-12:]:
            body = other.read_text(encoding="utf-8", errors="replace")
            parts.append(f"\n--- {other.name} ---\n{body[:2500]}")
    if "jobs" in agent.context:
        from shared import runlog

        parts.append("\n=== job health (14d) ===")
        for s in runlog.summary(days=14.0):
            parts.append(f"{s['job']:<18} runs={s['runs']} "
                         f"failures={s['failures']} age_h={s['age_h']}")
    if "inbox" in agent.context:
        parts.append(_inbox_text(agent, consume=consume))
    return "\n".join(p for p in parts if p)


def inbox_path(agent: Agent) -> Path:
    return OUT_DIR / f"{agent.name}_inbox.json"


def _inbox_text(agent: Agent, consume: bool = True) -> str:
    """Findings handed over by another process, as prompt text.

    run/watchdog.py writes this file and then spawns `agents run sre`. A FILE
    rather than an argument so the handoff is inspectable after the fact -- "what
    was it told" is the first question anyone asks about an unattended commit --
    and so a crash between the two processes loses nothing.

    It is CONSUMED: renamed aside once read, so a second run does not act on
    findings that have already been handled, and so an `agents run sre` typed by
    hand tomorrow is not silently answering last night's alert.
    """
    p = inbox_path(agent)
    if not p.exists():
        return ""
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"\n=== inbox unreadable ({type(e).__name__}: {e}) ==="

    # The source is named rather than assumed. It read "WHAT THE WATCHDOG
    # FOUND" unconditionally, which is true for run/watchdog.py and a lie for a
    # task a human queued -- and an agent told the wrong thing about where its
    # instructions came from will weigh them wrongly.
    src = doc.get("source") or "the watchdog"
    lines = [f"\n=== DISPATCHED BY {src.upper()} at {doc.get('written_at')} ===",
             "These are the findings you were dispatched for. Work these "
             "first; the standing task above is context."]
    for f in doc.get("findings", []):
        lines.append(f"\n[{f.get('issue')}] {f.get('title')}\n"
                     f"{f.get('body', '')}")

    if consume:
        try:
            p.replace(p.with_suffix(".json.handled"))
        except OSError:
            pass
    else:
        lines.append("\n(preview: the inbox is left in place)")
    return "\n".join(lines)


def ask(agent: Agent, question: str, force: bool = False) -> str:
    """Put a question to an agent. ALWAYS read-only, whatever the agent is.

    See the module docstring: a question that can edit a file is not a
    question. This is the only entry point a human uses interactively, so it is
    the one that most needs to be incapable of surprising them.
    """
    from agents import claude_cli

    ok, why = budget.may_run(force)
    print(f"budget: {why}", file=sys.stderr)
    if not ok:
        raise SystemExit(1)

    prompt = question
    ctx = _context(agent)
    if ctx:
        prompt = f"{question}\n\n{ctx}"
    return claude_cli.ask(prompt, system=_system(agent),
                          trace_name=f"{agent.name}.ask")


def run(agent: Agent, force: bool = False, dry_run: bool = False) -> dict:
    """Run an agent's standing task. Returns a result dict for the caller."""
    if agent.module:
        raise SystemExit(
            f"{agent.name} has its own entry point: python -m {agent.module}")

    if dry_run:
        print(f"agent   : {agent.name} -- {agent.role}")
        print(f"profile : {agent.profile}"
              + ("  (docs-only)" if agent.docs_only else ""))
        print(f"writes  : {', '.join(agent.writes) or '(nothing)'}")
        print(f"budget  : {budget.may_run(force)[1]}")
        print(f"\n--- system ---\n{_system(agent)}")
        print(f"\n--- task ---\n{agent.goal}")
        # THE INJECTED CONTEXT TOO, not just the standing goal. For the SRE the
        # goal is the least interesting half -- what it will actually act on is
        # the watchdog inbox appended below it -- and a preview that hides the
        # input is a preview of the wrong thing. `consume=False` so looking does
        # not swallow tonight's findings.
        ctx = _context(agent, consume=False)
        if ctx:
            print(f"\n--- injected context ---\n{ctx}")
        return {"dry_run": True}

    ok, why = budget.may_run(force)
    print(f"budget: {why}", file=sys.stderr)
    if not ok:
        return {"ok": False, "why": why, "skipped": True}

    from shared import runlog

    with runlog.track(agent.name) as rec:
        result = (_run_writer(agent, rec) if agent.writes_code
                  else _run_reader(agent, rec))
    _write_report(agent, result.get("said", ""))
    return result


def _run_reader(agent: Agent, rec) -> dict:
    from agents import claude_cli

    prompt = f"{agent.goal}\n\n{EXPECTED_OUTPUT}"
    ctx = _context(agent)
    if ctx:
        prompt = f"{prompt}\n\n{ctx}"
    started = time.time()
    said = claude_cli.ask(prompt, system=_system(agent),
                          trace_name=agent.name)
    rec.update(profile="sql", chars=len(said),
               cost_usd=claude_cli.LAST_COST.get(agent.name))
    print(said)
    return {"ok": True, "said": said, "seconds": round(time.time() - started)}


def _run_writer(agent: Agent, rec) -> dict:
    """Let the agent change the repo, then decide whether to keep it."""
    from agents import claude_cli

    # A DIRTY TREE IS A REFUSAL, not something to work around. Otherwise an
    # unattended commit sweeps up whatever a human left half-finished, and the
    # revert path would throw that away too.
    if fence.git("status", "--porcelain").stdout.strip():
        why = "working tree is dirty; refusing to patch on top of it"
        rec.update(refused=why)
        return {"ok": False, "why": why}

    # No `head = git rev-parse HEAD` here. It was assigned and never read --
    # the vestige of a guard that would have compared the end state against the
    # start, which the SRE agent pointed out on its first live run. It cannot be
    # revived as written: HEAD does not move during a run, so diffing against it
    # is exactly what changed_paths() already does, and it still cannot tell the
    # agent's edits from a human's. The real answer is a git worktree per run,
    # which is a design change rather than a line.
    prompt = f"{agent.goal}\n\n{EXPECTED_OUTPUT}"
    # CONTEXT GOES TO WRITE AGENTS TOO. It did not: only _run_reader assembled
    # it, so the SRE -- the one agent the whole watchdog handoff exists for, and
    # a writer -- received its standing goal and never the findings it was
    # dispatched about. The dispatch looked correct from the outside, the inbox
    # file was written, and nothing ever read it.
    ctx = _context(agent)
    if ctx:
        prompt = f"{prompt}\n\n{ctx}"

    ok_call, said = claude_cli.ask_privileged(
        prompt, trace_name=agent.name, timeout=25 * 60)
    rec.update(profile="write", cost_usd=claude_cli.LAST_COST.get(agent.name))
    print(said)

    changed = fence.changed_paths()
    if not changed:
        # Not a failure. "I looked and there was nothing to fix" is the correct
        # outcome most days, and an agent that felt obliged to produce a diff
        # every run would be actively dangerous.
        rec.update(changed=0)
        return {"ok": ok_call, "said": said, "changed": [],
                "why": "no change was needed"}

    violations = fence.check_scope(changed, agent.writes)
    if agent.docs_only and not violations:
        violations = fence.check_docs_only(changed)
    if violations:
        # NOTHING IS MOVED OR REVERTED HERE, deliberately.
        #
        # Refusing to START on a dirty tree leaves a twenty-five minute window,
        # and a file that becomes dirty inside it is indistinguishable from the
        # agent's own work -- no snapshot taken before the run can see an edit
        # made during it. That nearly cost three files while this feature was
        # being built: they would have been scope-checked as the agent's, found
        # outside its remit, and committed to a rejection branch.
        #
        # An out-of-scope path is precisely the one most likely to belong to
        # somebody else, so the safe action is none. The changes stay in the
        # working tree, which is the most visible place they could possibly be,
        # and the dirty tree then blocks the next agent run -- a fail-safe that
        # forces a human to look rather than a cleanup that hides the question.
        rec.update(changed=len(changed), rejected="scope",
                   violations=len(violations))
        print("REJECTED (out of scope). The working tree is UNTOUCHED -- these "
              "files may not all be the agent's:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return {"ok": False, "said": said, "why": "went outside its scope",
                "violations": violations, "branch": None}

    ok_tests, test_out = _run_tests()
    if not ok_tests:
        branch = _park(agent, "tests failed", changed)
        rec.update(changed=len(changed), rejected="tests")
        return {"ok": False, "said": said, "why": "the test suite failed",
                "tests": test_out, "branch": branch}

    sha = _commit(agent, changed, said)
    rec.update(changed=len(changed), commit=sha)
    return {"ok": True, "said": said, "changed": changed, "commit": sha}


def _park(agent: Agent, reason: str, paths: list[str]) -> str:
    """Preserve the rejected work and restore ONLY the files it touched.

    `paths` is passed explicitly rather than recomputed inside fence.park,
    because by the time park runs the answer must be the set the gates
    actually judged -- not whatever the tree looks like a moment later.
    """
    branch = (f"agent-rejected/{agent.name}-"
              f"{datetime.datetime.now():%Y%m%d-%H%M%S}")
    fence.park(branch, f"{agent.name}: {reason}", paths)
    print(f"REJECTED ({reason}); parked on {branch}", file=sys.stderr)
    return branch


def _run_tests(timeout: int = 900) -> tuple[bool, str]:
    """The gate. A MISSING suite is not a pass.

    Returning ok when pytest is absent would mean deleting tests/ silently
    restores no-gate behaviour, which is the failure this exists to prevent.
    """
    import subprocess

    exe = str(ROOT / ".venv" / "Scripts" / "python.exe")
    try:
        p = subprocess.run([exe, "-m", "pytest", "tests/", "-q", "--no-header"],
                           cwd=ROOT, capture_output=True, text=True,
                           timeout=timeout)
    except FileNotFoundError:
        return False, "python not found; cannot run tests"
    except subprocess.TimeoutExpired:
        return False, f"tests timed out after {timeout // 60} min"
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode == 5:
        return False, "no tests were collected -- refusing to commit blind"
    return p.returncode == 0, "\n".join(out.splitlines()[-20:])


def _commit(agent: Agent, changed: list[str], said: str) -> str:
    fence.git("add", "-A")
    fence.git("commit", "-m",
              f"[{agent.name}] {said.splitlines()[0][:60] if said else 'changes'}"
              f"\n\n{said[:3000]}\n\n"
              f"Decided unattended by the {agent.name} agent. "
              f"NOT REVIEWED BY A HUMAN.\n"
              f"Scope-checked by agents/fence.py; full test suite green.\n"
              f"Files: {', '.join(changed[:20])}")
    sha = fence.git("rev-parse", "--short", "HEAD").stdout.strip()
    push = fence.git("push", "origin", "HEAD")
    print(f"committed {sha}; push "
          f"{'ok' if push.returncode == 0 else 'FAILED'}", file=sys.stderr)
    _notify_if_pricing(agent, sha, changed)
    return sha


def _notify_if_pricing(agent: Agent, sha: str, changed: list[str]) -> None:
    """Page the operator when an agent changes what a bet is WORTH.

    THIS IS WHAT REPLACED THE FENCE. Those files were refused outright until
    2026-09-29; now they are allowed and this is the only check left, because
    the test suite genuinely cannot evaluate them -- a wrong payout multiplier
    or devig rule passes every test in the repo and shows up weeks later as a
    drifting EV nobody can date.

    So the commit id goes to the phone the same way run/coverage_audit.py's
    does, and for the same reason: a human reading the diff is the working
    check, and they only read it if they are told it exists. Silence would mean
    the boundary was removed and nothing took its place.
    """
    hits = fence.pricing_touched(changed)
    if not hits:
        return
    body = (f"{agent.name} changed what a bet is worth.\n\n"
            + "\n".join(f"  {h}" for h in hits)
            + f"\n\ncommit {sha}, already pushed to main. The test suite CANNOT "
              f"check these files -- that is why they were fenced until today. "
              f"Read the diff:\n  git show {sha}")
    try:
        from shared import notify

        notify.push(f"PRICING CHANGED by {agent.name}  [{sha}]", body,
                    priority="high", tags="warning")
    except Exception as e:  # noqa: BLE001 -- never fail a good commit over this
        # LOUD on stderr, because a swallowed notification here means a pricing
        # change landed and nobody was told, which is the whole failure this
        # function exists to prevent.
        print(f"WARNING: pricing changed in {sha} and the push FAILED "
              f"({type(e).__name__}: {e}) -- review it by hand: {hits}",
              file=sys.stderr)


def _write_report(agent: Agent, said: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OUT_DIR / f"{agent.name}_{stamp}.md"
    path.write_text(f"# {agent.name} -- {stamp}\n\n{said}\n", encoding="utf-8")
    print(f"\nwritten to {path}", file=sys.stderr)
    return path


def latest_report(name: str) -> Path | None:
    reports = sorted(OUT_DIR.glob(f"{name}_2*.md"))
    return reports[-1] if reports else None


def status() -> list[dict]:
    """One row per agent: did it run, when, what did it cost, what happened."""
    from shared import runlog

    from agents.registry import AGENTS

    out = []
    for name, agent in sorted(AGENTS.items()):
        last = runlog.last(name) or {}
        try:
            metrics = json.loads(last.get("metrics") or "{}")
        except (TypeError, ValueError):
            metrics = {}
        rep = latest_report(name)
        out.append({
            "name": name,
            "role": agent.role,
            "profile": ("write/docs" if agent.docs_only
                        else agent.profile),
            "schedule": agent.schedule,
            "status": last.get("status") or "never run",
            "age_h": (round((time.time() - last["started_ts"]) / 3600, 1)
                      if last.get("started_ts") else None),
            "cost_usd": metrics.get("cost_usd"),
            "error": (last.get("error") or "")[:80],
            "report": rep.name if rep else None,
        })
    return out
