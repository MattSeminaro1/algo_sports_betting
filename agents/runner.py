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

# How long a write-profile agent gets before the CLI call is killed.
#
# WAS 25 MINUTES, HARDCODED AT THE CALL SITE, AND IT KILLED FINISHED WORK.
# Measured over every recorded run to 2026-10-06:
#
#     agent       runs   p50 ok   slowest ok   timeouts
#     sre           15      723s        1290s          1  <- killed at 1503s
#     streaming      9      782s         979s          0
#     writer         2     1093s        1093s          0
#
# 1290s of successful work against a 1500s ceiling is 14% of headroom on a job
# whose runtime is set by how much an LLM decides to read. run/coverage_audit.py
# hit exactly this and moved to 45 minutes; the comment above DECIDE_TIMEOUT_S
# there has the full argument, including the sharpest part of it -- a kill that
# lands during wrap-up reports `failed` over a commit that is already on main,
# which is the worst shape a false failure can take.
#
# Same value as that constant, for the same reasons and so the two cannot drift:
# ~1.7x the observed ceiling, so a merely slow run finishes, while a genuinely
# hung one still dies. _run_tests() adds up to 900s after this returns and the
# scheduled tasks carry a two-hour ExecutionTimeLimit, so the pair has to stay
# clear of that -- past it Windows kills the process with NO run-log row at all,
# which is strictly less diagnosable than a traced timeout. Pinned by a test.
WRITE_TIMEOUT_S = 45 * 60

EXPECTED_OUTPUT = (
    "A short report. Each finding on its own line, with the numbers and the "
    "sample size (legs AND distinct games) behind it. Say plainly where the "
    "sample is too small to conclude anything. End with the single thing most "
    "worth a human's attention.")


def _system(agent: Agent) -> str:
    """The agent's standing identity: house rules, its brief, and its own
    measured mistakes.

    LESSONS GO IN THE BRIEFING, not in optional context, and every agent gets
    them. They are a record of where an ORACLE disagreed with this agent -- see
    agents/grader.py -- so there is no agent for which reading them is not worth
    the tokens, and no reason to make it opt-in and then forget to opt one in.

    This is the whole of the "learning": a measured failure becomes a line the
    next run reads. It is in-context, not a weight update, and the distinction
    matters -- nothing here is reinforcement learning and calling it that would
    misrepresent what happens. It is also the only part of this that has
    demonstrably worked: the analyst's capture-failure false positive was fixed
    exactly this way, by hand, and the re-run found something real.
    """
    from agents import grader

    parts = [HOUSE_RULES, agent.briefing]
    if agent.writes:
        parts.append(_scope_text(agent))
    learned = grader.lessons(agent.name).strip()
    if learned:
        parts.append(
            "WHERE YOU HAVE BEEN WRONG BEFORE. Each of these is a claim you "
            "made that a source you do not write contradicted. Read them as "
            "your own history, not as general advice:\n\n" + learned)
    return "\n\n".join(p for p in parts if p).strip()


#: Public name for _system, because agents/analyst.py has its own entry point
#: and was assembling a DIFFERENT system prompt by hand -- see that module's
#: note. One assembly, so "every agent gets the house rules and its lessons" is
#: true of every path rather than of this one.
system_prompt = _system


def _scope_text(agent: Agent) -> str:
    """The agent's own allowlist, in its briefing.

    IT COULD NOT SEE THE FENCE IT WAS JUDGED BY. agents/fence.py checks every
    path AFTER the run and reverts the patch whole if any is outside
    `agent.writes` -- and nothing in the prompt ever named those globs, so the
    agent was guessing at a boundary it had no way to read. In the 14 days to
    2026-10-07, 7 of 16 `sre` runs were rejected here; the two whose paths
    survive were out of scope on markdown alone, which is exactly the mistake a
    visible allowlist prevents.

    DENY_ALWAYS is listed separately and as absolute, because it outranks the
    agent's own scope and a reader who sees only `writes` would conclude the
    opposite -- `tests/**` looks like it covers everything under tests.
    """
    from agents import fence

    allowed = "\n".join(f"  {g}" for g in agent.writes)
    denied = "\n".join(f"  {g}" for g in fence.DENY_ALWAYS)
    return (
        "THE PATHS YOU MAY CHANGE. Every file you touch is checked against "
        "this list after you stop, and if any one of them is outside it your "
        "ENTIRE patch is reverted and parked on a branch -- including the "
        "parts that were in scope. A fix you cannot land is worth less than a "
        "smaller fix you can.\n\n"
        f"{allowed}\n\n"
        "Nothing else. Note what these globs do NOT cover: a directory of "
        "tests under `tests/**` is not the same as tests that live beside the "
        "code they cover, and a glob naming `lib/` does not reach that "
        "project's `test/`. If the change you want needs a path that is not "
        "listed, say so in your report and stop -- that reaches a human, "
        "which a rejected patch does not.\n\n"
        "NEVER, whatever the list above says:\n"
        f"{denied}")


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
    if "paper" in agent.context:
        parts.append(_paper_text())
    if "inbox" in agent.context:
        parts.append(_inbox_text(agent, consume=consume))
    return "\n".join(p for p in parts if p)


def _paper_text() -> str:
    """The forward record: what each recommender claimed against what it paid.

    THE ONLY ORACLE FOR A PRICING DECISION this project has. agents/fence.py
    keeps agents out of pricing, devigging, payouts, tiers and correlation on
    the stated grounds that those have no oracle -- "a wrong change looks
    exactly like an improvement". A forward paper record is the thing that could
    eventually change that, because every entry was fixed before its games.

    IT ARRIVES WITH ITS LIMITS ATTACHED, which is the point of pasting the
    unresolved count and the maturity window beside every row. The headline gap
    looks damning and is NOT yet conclusive: the still-ungradeable entries are
    disproportionately winners, because an all-must-hit entry is lost on its
    first known miss and won only when every leg has an outcome. An agent handed
    the gap without the caveat would "fix" a model against a number biased by
    its own grading order.
    """
    from shared import paperstore

    try:
        rows = paperstore.calibration()
    except Exception as e:                      # noqa: BLE001
        return f"\n=== paper record === unavailable: {type(e).__name__}: {e}"
    if not rows:
        return ("\n=== paper record === not enough settled entries yet to "
                "compare what was claimed against what was returned")

    out = ["\n=== the forward paper record: claimed EV vs what it returned ===",
           "Every entry was fixed BEFORE its games, so this is not a backtest. "
           "Read the two caveats under the table before acting on it.",
           f"{'source':8} {'trigger':8} {'n':>4} {'claimed':>9} "
           f"{'returned':>9} {'gap':>9} {'unresolved':>11}"]
    for r in rows:
        claimed = f"{r['claimed']*100:+.1f}%" if r["claimed"] is not None else "-"
        real = f"{r['realized']*100:+.1f}%" if r["realized"] is not None else "-"
        gap = f"{r['gap']*100:+.1f}pp" if r["gap"] is not None else "-"
        out.append(f"{r['source']:8} {r['trigger']:8} {r['entries']:4} "
                   f"{claimed:>9} {real:>9} {gap:>9} {r['unresolved']:>11}")
    out.append(
        "\nTWO THINGS THIS TABLE CANNOT TELL YOU YET.\n"
        "  1. `unresolved` is not noise, it is a BIAS. Those entries are still "
        "ungradeable and every known leg in them hit, so each can still win. "
        "Because a loss resolves on one known miss and a win needs every leg, "
        "the settled set fills with losses first -- measured win rate rose "
        "6.9% -> 10.5% -> 11.9% -> 16.1% by slate age on 2026-10-11. These "
        f"rows already exclude slates younger than {rows[0]['maturity_d']} "
        "days for that reason, and a residual remains.\n"
        "  2. A gap is EVIDENCE only when the interval excludes the claim. On "
        "2026-10-11 shortlist's bound was [-43.2%, +58.7%] against a claim of "
        "+16.5% -- an interval that CONTAINS it. So this is a reason to collect "
        "more, not yet a licence to change how anything is priced.")
    return "\n".join(out)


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


# A SCOPE REJECTION GETS ONE SECOND ATTEMPT, and only the second one.
#
# The agent cannot see the fence until it has hit it: check_scope runs after
# the model stops, so the first it learns of a violation is that its whole
# patch was reverted. In the 14 days to 2026-10-07 that cost 7 of 16 `sre` runs
# and ~$5 each, and the rejections were overwhelmingly narrow -- markdown under
# docs/, or an Elixir test beside the code it covers -- the kind of thing a
# sentence naming the offending path fixes. Telling it which paths were refused
# and asking again is cheaper than a human doing it tomorrow.
#
# BOUNDED AT EXACTLY ONE, for three reasons that each cap it independently:
#
#   * quota. agents/budget.py is blunt that the scarce resource is the session
#     limit shared with the human who owns this box, and a retry doubles a
#     run's share of it at 06:00-08:00.
#   * wall clock. The scheduled tasks carry a two-hour ExecutionTimeLimit, and
#     past it Windows kills the process with NO run-log row at all. 45 + 22.5
#     minutes of model time plus two test runs of up to 15 fits; a third
#     attempt does not, which is why RETRY_TIMEOUT_S is half.
#   * a second rejection is evidence the hint did not help, and the right
#     answer then is a human, not a third guess.
#
# NOT ATTEMPTED AFTER A FAILED CALL. A timeout or a session limit leaves no
# useful hint and retrying into a rate limit is precisely what budget.py exists
# to stop.
RETRY_TIMEOUT_S = WRITE_TIMEOUT_S // 2


def _retry_hint(violations: list[str], agent: Agent) -> str:
    return (
        "YOUR PREVIOUS ATTEMPT THIS RUN WAS REVERTED, and this is the retry.\n\n"
        "Every file you changed was discarded because these paths are outside "
        "the scope you are allowed to write:\n\n"
        + "\n".join(f"  {v}" for v in violations)
        + "\n\nThe work itself may have been right -- it was not judged. Do it "
        "again WITHOUT touching those paths. If the change genuinely cannot be "
        "made inside your scope, make no change at all and say so in your "
        "report, naming the path you would need: that reaches a human, and a "
        "second rejected patch does not.\n\nThis is your last attempt this run.")


def _run_writer(agent: Agent, rec, attempt: int = 1,
                retry_hint: str | None = None,
                prior_violations: list[str] | None = None,
                prior_branch: str | None = None) -> dict:
    """Let the agent change the repo, then decide whether to keep it."""
    from agents import claude_cli

    # A DIRTY TREE IS A REFUSAL, not something to work around. Otherwise an
    # unattended commit sweeps up whatever a human left half-finished, and the
    # revert path would throw that away too.
    if fence.git("status", "--porcelain").stdout.strip():
        why = "working tree is dirty; refusing to patch on top of it"
        # `declined`, AND IT WAS A SILENT `ok` UNTIL NOW. Same condition, same
        # words and now the same STATUS as run/coverage_audit.py's copy of this
        # guard, which a758e1a moved off `failed` for the same reason: a job
        # that refused because a precondition IT DOES NOT OWN was unmet has
        # neither failed nor done its work.
        #
        # `ok` is the worse of the two wrong answers, because nothing counts
        # it. streaming run 2475 and sre run 2480 -- 2026-10-04 at 06:30 and
        # 07:00, 1.0s and 3.2s, both refusing on the six files the WRITER's own
        # 06:00 scope rejection had just left in the tree -- sat in
        # v_job_health as healthy sweeps, and watchdog.check_jobs_declined,
        # which exists for exactly this shape, had nothing to count.
        rec.decline(why)
        rec.update(refused=why)
        return {"ok": False, "why": why}

    # HEAD BEFORE THE RUN, AND IT DOES MOVE. I removed this line on 2026-09-29
    # after the SRE agent correctly noted it was assigned and never read, and
    # wrote "HEAD does not move during a run" in its place. That was wrong, and
    # the streaming agent disproved it the same evening:
    #
    #   19:54:09  run starts
    #   20:08:25  THE AGENT RUNS `git commit` ITSELF and pushes 8 files
    #   20:09:11  run ends; the runner sees a clean tree, records changed=0,
    #             and takes the "no change was needed" early return
    #
    # So the scope check ran against an empty list, THE TEST SUITE NEVER RAN,
    # and no pricing notification could fire. Every write agent holds
    # --dangerously-skip-permissions and `git` is right there; a brief asking it
    # not to commit is a request, and only agent_daemon's inline prompt even
    # makes that request. The gates assumed changes would be waiting in the
    # working tree, and an agent that commits its own work walks past all of
    # them.
    #
    # Comparing against this sha closes it: whatever the agent did -- left in the
    # tree, committed, or both -- the union is gated before anything is pushed.
    head = fence.git("rev-parse", "HEAD").stdout.strip()
    prompt = f"{agent.goal}\n\n{EXPECTED_OUTPUT}"
    # CONTEXT GOES TO WRITE AGENTS TOO. It did not: only _run_reader assembled
    # it, so the SRE -- the one agent the whole watchdog handoff exists for, and
    # a writer -- received its standing goal and never the findings it was
    # dispatched about. The dispatch looked correct from the outside, the inbox
    # file was written, and nothing ever read it.
    ctx = _context(agent)
    if ctx:
        prompt = f"{prompt}\n\n{ctx}"

    if retry_hint:
        prompt = f"{prompt}\n\n{retry_hint}"

    ok_call, said = claude_cli.ask_privileged(
        prompt, trace_name=agent.name,
        timeout=WRITE_TIMEOUT_S if attempt == 1 else RETRY_TIMEOUT_S)
    rec.update(profile="write", cost_usd=claude_cli.LAST_COST.get(agent.name))
    # ok_call WENT INTO THE RETURNED DICT AND NEVER INTO THE RUN LOG, so the
    # one surface anybody reads said the run was fine. The sre run at
    # 2026-09-28 16:37 got "claude CLI not found", wrote that single line as
    # its report, and v_job_health recorded 0.1s / ok. A 25-minute timeout or
    # a session limit lands in exactly the same place, having spent the quota.
    #
    # NOT an early return. A run that timed out may still have left work in
    # the tree, and that work must go through the scope and test gates below
    # rather than be abandoned there unexamined.
    if not ok_call:
        rec.fail(said)
    # THE CAUSE, KEPT FOR THE TWO GATE PATHS BELOW, which call fail() again and
    # would otherwise replace it with their own verdict -- `_failure` is
    # last-write-wins (shared/runlog.py). d565518 is the whole argument for
    # leading with the cause: agents/budget.py::recent_rate_limit greps
    # `runs.error` for "rate limited" to hold the other agents off, and runlog
    # keeps only the first MAX_ERROR_CHARS, so a cause that does not lead does
    # not survive at all. Same name and same shape as run/coverage_audit.py's
    # `cut_off`, deliberately: this is the other caller of ask_privileged and
    # the two have already drifted apart twice.
    cut_off = "" if ok_call else f"the agent did not finish: {said.strip()[-200:]}"
    print(said)

    # THE UNION OF BOTH WAYS AN AGENT CAN CHANGE THIS REPO: files left in the
    # working tree, and files it committed itself. Only the first was checked
    # until 2026-09-29; see the `head` comment above for what that cost.
    now_head = fence.git("rev-parse", "HEAD").stdout.strip()
    self_committed = now_head != head
    committed_files = []
    if self_committed:
        committed_files = [
            p.strip().replace("\\", "/")
            for p in fence.git("diff", "--name-only", f"{head}..{now_head}"
                               ).stdout.splitlines() if p.strip()]

    changed = sorted(set(fence.changed_paths()) | set(committed_files))
    if not changed:
        # A RETRY THAT CHANGES NOTHING IS NOT "NOTHING WAS NEEDED". The first
        # attempt was rejected on scope and its patch is on a branch, so the
        # work is still outstanding and a human has to decide -- recording this
        # as a clean sweep would hide exactly the run worth looking at. Caught
        # by tests/test_self_commit_gate.py when the retry was added: a
        # self-commit rejected on attempt 1 came back `ok` on attempt 2.
        #
        # It is also the outcome _retry_hint ASKS for when the change cannot be
        # made in scope ("make no change at all and say so in your report"), so
        # it is a correct refusal rather than a fault -- hence declined, with
        # the branch named and the original violation kept.
        if attempt == 2 and prior_violations:
            why = (f"first attempt went outside its scope "
                   f"({'; '.join(prior_violations)}); the retry made no "
                   f"change. The patch is on {prior_branch} for a human.")
            rec.update(changed=0, self_committed=False)
            rec.decline(why)
            return {"ok": False, "said": said, "changed": [], "why": why,
                    "violations": prior_violations, "branch": prior_branch,
                    "attempts": 2}

        # Not a failure. "I looked and there was nothing to fix" is the correct
        # outcome most days, and an agent that felt obliged to produce a diff
        # every run would be actively dangerous.
        rec.update(changed=0, self_committed=False)
        return {"ok": ok_call, "said": said, "changed": [],
                "why": "no change was needed"}

    rec.update(self_committed=self_committed)
    if self_committed:
        # Recorded rather than refused: the work may be perfectly good, and it
        # still has to pass the same gates as work left in the tree. What is NOT
        # acceptable is it passing them by not being looked at.
        print(f"NOTE: {agent.name} committed its own work ({head[:7]}..."
              f"{now_head[:7]}, {len(committed_files)} file(s)). Gating it "
              f"anyway.", file=sys.stderr)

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
        # somebody else, so for a year the safe action was none: the changes
        # stayed in the working tree and the dirty tree blocked the next agent
        # run -- a fail-safe meant to force a human to look.
        #
        # IT PARKS NOW, AND THE FAIL-SAFE IS WHY. Measured over the three days
        # to 2026-10-11, leaving the tree dirty cost THIRTEEN declined runs
        # from TWO rejected patches: writer 06:00, streaming 06:30, sre 07:00
        # and coverage_audit 08:00, repeating every morning until a human
        # happened to look. The 2026-10-04 account below is the same shape, and
        # it ends with the repo owner sweeping an agent's rejected patch into
        # 9ab8a0e with `git add -A` and splitting it back out as 86e01c9. A
        # fail-safe that fires every morning and is read once a week is not
        # forcing a human to look, it is training them to ignore it -- and
        # agents/fence.py's own docstring has always said a scope rejection is
        # "reverted whole and parked on a branch, exactly as a patch that fails
        # the tests already is". The test path did that; this one did not.
        #
        # THE CONCURRENT-EDIT RISK IS REAL AND IS NOT SOLVED HERE, so it is
        # stated rather than dismissed. `changed` is a diff against the pre-run
        # sha, and no diff can tell the agent's edit from one a human made
        # during the twenty-five minutes it was running. What makes parking
        # acceptable anyway is that fence.park COMMITS EVERY PATH TO THE BRANCH
        # BEFORE REVERTING IT -- nothing is destroyed, and a human's file comes
        # back with `git checkout <branch> -- <path>`, which the message below
        # names. That is the same bet the test-failure path already takes with
        # the same path list; what was inconsistent was taking it there and not
        # here.
        #
        # The authoritative fix is to stop guessing: `--output-format json`
        # gives claude_cli only a final envelope, so switching the privileged
        # call to `stream-json` and recording the agent's own Edit/Write tool
        # uses would give an exact file list and make the diff a cross-check
        # rather than the evidence. Worth doing; not done here.
        rec.update(changed=len(changed), rejected="scope",
                   violations=len(violations))
        # AND RECORDED `failed`. This returned ok:False to the caller --
        # agents/__main__.py::cmd_run exits 1 on it and Task Scheduler stored
        # that 1 -- while telling the run log nothing, so the one surface
        # anybody reads said the run was fine. EIGHT runs in the 14 days to
        # 2026-10-06 were rejected here and recorded `ok`: sre 1571, 1685,
        # 2024, 2250, 2596, 2824 and writer 773, 2468, $47.61 of model spend
        # between them. v_job_health reported `sre runs=14 failures=0` while 6
        # of those 14 had produced nothing that landed. Two of them -- sre on
        # 10-04 18:30 and 10-05 18:30 -- are two failures in three days, which
        # is watchdog.check_job_failures' exact threshold, and it never fired.
        #
        # `failed`, NOT `declined`: what this gate tests is the AGENT'S OWN
        # OUTPUT, not a precondition it does not own, which is the entire
        # distinction Run.decline rests on. The run produced no commit and left
        # a tree dirty enough to block every writer behind it -- it lost its
        # work and must stay loud, the same call d565518 made for
        # coverage_audit's test gate.
        #
        # 2026-10-04 IS WHAT THE SILENCE COST, end to end. The writer was
        # rejected here at 06:00 and left six files in the tree; streaming
        # refused at 06:30, sre at 07:00 and coverage_audit at 08:00, the last
        # of which tripped "coverage_audit failed 2x in 3 days" and spent an
        # unattended SRE run. At 13:39 the repo owner, with no surface saying
        # those files were an agent's REJECTED patch, swept them into 9ab8a0e
        # with `git add -A` and had to split them back out as 86e01c9 ("Not my
        # work -- these were already modified on disk by the technical writer
        # agent"). The only record that they were rejected was
        # `metrics.rejected`, which nothing reads, and a line on stderr.
        # a758e1a read that morning as a human's uncommitted work; it was this
        # gate, two hours earlier, reporting success.
        # WHAT THE AGENT SAID IT EDITED, used for ATTRIBUTION AND NOT FOR
        # GATING. The scope check above runs on the full git diff and must keep
        # doing so: a write agent holds --dangerously-skip-permissions, so it
        # can edit through Bash as easily as through Edit, and narrowing the
        # gate to self-reported files would let anything written by a shell
        # command past the fence entirely.
        #
        # What the report IS good for is the question a diff cannot answer --
        # whether a reverted file was the agent's. stream-json gives the agent's
        # own Edit/Write calls (agents/claude_cli._parse_stream), so a path in
        # the diff that the agent never reported is either a human editing
        # during the run or an edit made through the shell. Both are worth
        # naming at the moment they are reverted, which is the surprise this
        # whole path used to cause.
        reported = claude_cli.LAST_FILES.get(agent.name) or []
        if reported:
            rel = {str(Path(p)).replace(str(ROOT) + "\\", "")
                   .replace(str(ROOT) + "/", "").replace("\\", "/")
                   for p in reported}
            unreported = [p for p in changed if p not in rel]
            rec.update(files_reported=len(rel), files_unreported=len(unreported))
            if unreported:
                print(f"  NOTE: {len(unreported)} reverted path(s) the agent "
                      f"never reported editing -- a concurrent edit, or made "
                      f"through the shell: {'; '.join(unreported[:5])}",
                      file=sys.stderr)

        branch = _park(agent, "out of scope", changed)
        # THE BRANCH NAME GOES IN THE RUN LOG, not only on stderr. The whole
        # 2026-10-04 sequence happened because the only record that those files
        # were an agent's rejected patch was `metrics.rejected`, which nothing
        # reads, and a line on a stderr nobody was watching.
        rec.update(branch=branch)
        rec.fail(f"{cut_off}{'; ' if cut_off else ''}went outside its scope: "
                 f"{'; '.join(violations)}; parked on {branch}")
        print(f"  recover any file with `git checkout {branch} -- <path>`. "
              f"Out of scope:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)

        # ONE RETRY, NOW THAT THE TREE IS CLEAN AGAIN. The park above is what
        # makes this possible at all: before it, a second attempt would have
        # started on the first attempt's dirty tree and declined immediately.
        # Recursing rather than looping so the retry goes through every gate
        # again -- dirty check, fresh HEAD, scope, tests, commit -- instead of
        # a second copy of that chain drifting out of step with this one.
        if attempt == 1 and ok_call:
            rec.update(scope_retry=1)
            print(f"  retrying once with the refused paths named "
                  f"({RETRY_TIMEOUT_S // 60} min)", file=sys.stderr)
            return _run_writer(agent, rec, attempt=2,
                               retry_hint=_retry_hint(violations, agent),
                               prior_violations=violations,
                               prior_branch=branch)

        return {"ok": False, "said": said, "why": "went outside its scope",
                "violations": violations, "branch": branch,
                "attempts": attempt}

    ok_tests, test_out = _run_tests()
    if not ok_tests:
        # A SELF-COMMIT HAS TO BE UNDONE, not merely left unpushed. Its work is
        # already in the branch's history, so parking the working tree would
        # leave the failing patch on main -- the opposite of the gate's purpose.
        # The commits are preserved on a branch first, exactly as a working-tree
        # rejection is, and then main is moved back.
        if self_committed:
            branch = (f"agent-rejected/{agent.name}-"
                      f"{datetime.datetime.now():%Y%m%d-%H%M%S}")
            fence.git("branch", branch, now_head)
            fence.git("reset", "--hard", head)
            print(f"REJECTED (tests failed) and the agent had already "
                  f"committed. Its commits are on {branch}; main is back at "
                  f"{head[:7]}.", file=sys.stderr)
        else:
            branch = _park(agent, "tests failed", changed)
        rec.update(changed=len(changed), rejected="tests",
                   self_committed=self_committed)
        # `failed` for the same reason as the scope gate above, and fixed in
        # the same change: leaving one of the three gate paths silent is the
        # "fixing one and not the other" this file has already paid for twice
        # (the `head` comment above, and run/coverage_audit.py's copy of this
        # gate). No run took this path in the 14 days to 2026-10-06 -- the hole
        # was the same hole, and waiting for a rejection to prove it is how the
        # scope path got eight of them.
        rec.fail(f"{cut_off}{'; ' if cut_off else ''}the test suite failed; "
                 f"the attempt is on {branch}.\n{test_out}")
        return {"ok": False, "said": said, "why": "the test suite failed",
                "tests": test_out, "branch": branch}

    if self_committed and not fence.git("status", "--porcelain").stdout.strip():
        # The agent committed and left nothing behind. It passed both gates, so
        # keep its commit as it stands rather than making an empty one on top --
        # but the pricing notification still has to fire, which is the half that
        # was silently skipped while self-commits went ungated.
        sha = fence.git("rev-parse", "--short", "HEAD").stdout.strip()
        push = fence.git("push", "origin", "HEAD")
        print(f"kept the agent's own commit {sha}; push "
              f"{'ok' if push.returncode == 0 else 'FAILED'}", file=sys.stderr)
        _notify_if_pricing(agent, sha, changed)
    else:
        sha = _commit(agent, changed, said)
    rec.update(changed=len(changed), commit=sha,
               self_committed=self_committed)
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
