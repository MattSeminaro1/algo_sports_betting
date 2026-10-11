"""One runner for the whole team, and the rules it must not bend.

The two that matter most:

  * ASKING IS NOT RUNNING. `ask` uses the sealed read-only profile for every
    agent, including the ones whose scheduled runs rewrite this repository. An
    agent that can answer a question by editing a file has turned a read into a
    write, and the interactive command is the one most likely to be pointed at
    something carelessly.
  * SCOPE IS CHECKED BEFORE TESTS. The suite is not an authority on remit: a
    patch that rewrites the payout table can pass every test here and still be
    the one change no agent may make.
"""

import inspect

import pytest

from agents import budget, runner
from agents.registry import AGENTS, get


# --------------------------------------------------------- ask is read-only

@pytest.mark.parametrize("name", sorted(AGENTS))
def test_ask_uses_the_sealed_profile_for_every_agent(name, monkeypatch):
    """Including sre, streaming and writer, which CAN write when they `run`."""
    seen = {}

    monkeypatch.setattr(budget, "may_run", lambda force=False: (True, "ok"))
    monkeypatch.setattr("agents.claude_cli.ask",
                        lambda p, **kw: seen.update(sealed=True, **kw) or "answer")

    def must_not_be_called(*_a, **_k):
        pytest.fail(f"ask() on {name} reached the PRIVILEGED path")

    monkeypatch.setattr("agents.claude_cli.ask_privileged", must_not_be_called)

    out = runner.ask(get(name), "why?")

    assert out == "answer"
    assert seen.get("sealed") is True
    assert seen.get("trace_name") == f"{name}.ask"


def test_ask_refuses_when_the_budget_says_no(monkeypatch):
    monkeypatch.setattr(budget, "may_run", lambda force=False: (False, "nope"))

    with pytest.raises(SystemExit):
        runner.ask(get("analyst"), "why?")


# ------------------------------------------------------------- the run gates

def _writer_agent():
    return get("streaming")


def test_a_dirty_tree_refuses_rather_than_patching_over_it(monkeypatch):
    """Otherwise an unattended commit sweeps up a human's half-finished work,
    and the revert path would then throw that away too."""
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": " M x.py"})())

    r = runner._run_writer(_writer_agent(), _Rec())

    assert r["ok"] is False and "dirty" in r["why"]


def test_out_of_scope_changes_are_refused_and_never_tested(monkeypatch):
    """Scope BEFORE tests: a payout rewrite can pass every test in this repo.

    IT PARKS NOW, AND THIS TEST USED TO ASSERT THE OPPOSITE. Leaving the tree
    alone was chosen because an out-of-scope path is the one most likely to be a
    human's concurrent edit, and no diff against the pre-run sha can tell those
    apart. The cost of that choice was measured over the three days to
    2026-10-11: THIRTEEN declined runs from two rejected patches -- writer
    06:00, streaming 06:30, sre 07:00, coverage_audit 08:00, every morning --
    plus, on 2026-10-04, a rejected patch swept into 9ab8a0e by a human who had
    no surface telling them whose work it was.

    What makes parking safe enough is that fence.park COMMITS the paths to the
    branch before reverting them, so a human's file is recoverable with
    `git checkout <branch> -- <path>` rather than lost -- the same bet the
    test-failure path below already takes with the same path list. The
    authoritative fix is recording the agent's own Edit/Write tool uses from a
    stream-json run; until then the diff is the evidence and the branch is the
    safety net.
    """
    tested = {"ran": False}
    parked = {}

    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (True, "I improved the payouts"))
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["batch_pickem/payouts.py"])
    monkeypatch.setattr("agents.fence.park",
                        lambda b, r, paths=None: parked.update(p=paths) or b)
    monkeypatch.setattr(runner, "_run_tests",
                        lambda **k: tested.update(ran=True) or (True, ""))

    r = runner._run_writer(_writer_agent(), _Rec())

    assert r["ok"] is False
    assert "outside its scope" in r["why"]
    assert tested["ran"] is False, "the tests ran on an out-of-scope patch"
    assert parked.get("p") == ["batch_pickem/payouts.py"], (
        "the rejected patch was left in the tree, which declines every agent "
        "behind it until a human looks")
    assert r["branch"], "the rejection branch was not reported to the caller"


def test_the_rejection_branch_reaches_the_run_log_not_only_stderr():
    """The 2026-10-04 mis-commit happened because the ONLY record that those
    files were an agent's rejected patch was `metrics.rejected`, which nothing
    reads, and a line on a stderr nobody was watching."""
    import agents.runner as r_mod

    src = inspect.getsource(r_mod._run_writer)

    # Matched on the rec.fail() argument itself, not on the first occurrence of
    # the phrase: "went outside its scope" now appears twice, the other being
    # the no-change-on-retry refusal, and splitting on it found that one.
    assert 'parked on {branch}' in src, "the recorded error omits the branch"
    assert "rec.update(branch=" in src, "the branch never reaches the run log"


# ------------------------------------------------- one retry, and only one
#
# The agent cannot see the fence until it has hit it -- check_scope runs after
# the model stops -- so the first it learns of a violation is that its whole
# patch was reverted. 7 of 16 `sre` runs in the 14 days to 2026-10-07 died that
# way, at ~$5 each, overwhelmingly on narrow misses a named path would fix.

def _reject_then(monkeypatch, second_paths, ok_call=True):
    """Out of scope on attempt 1; `second_paths` on attempt 2."""
    calls = {"n": 0, "prompts": []}
    parked = {"n": 0}

    # returncode too: a retry that LANDS reaches the commit and push, which
    # read it. The rejection-only tests above never got that far.
    monkeypatch.setattr(
        "agents.fence.git",
        lambda *a, **k: type("R", (), {"stdout": "", "returncode": 0})())
    monkeypatch.setattr("agents.fence.park",
                        lambda b, r, paths=None: parked.update(n=parked["n"] + 1) or b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, ""))

    def ask(prompt, **k):
        calls["n"] += 1
        calls["prompts"].append(prompt)
        return (ok_call, "done")

    monkeypatch.setattr("agents.claude_cli.ask_privileged", ask)

    def changed():
        return ["batch_pickem/payouts.py"] if calls["n"] == 1 else second_paths

    monkeypatch.setattr("agents.fence.changed_paths", changed)
    return calls, parked


def test_a_scope_rejection_is_retried_once_with_the_refused_paths(monkeypatch):
    calls, _ = _reject_then(monkeypatch, ["shared/feeds/espn.py"])

    r = runner._run_writer(_writer_agent(), _Rec())

    assert calls["n"] == 2, "the rejection was not retried"
    assert "batch_pickem/payouts.py" in calls["prompts"][1],         "the retry did not name the path that was refused"
    assert "last attempt" in calls["prompts"][1]
    assert r["ok"] is True, "the in-scope second attempt did not land"


def test_the_retry_gets_a_shorter_timeout_so_the_pair_fits_the_task_limit(
        monkeypatch):
    """The scheduled tasks carry a two-hour ExecutionTimeLimit, and past it
    Windows kills the process with no run-log row at all."""
    seen = []
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, ""))
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["batch_pickem/payouts.py"])

    def ask(prompt, **k):
        seen.append(k.get("timeout"))
        return (True, "done")

    monkeypatch.setattr("agents.claude_cli.ask_privileged", ask)

    runner._run_writer(_writer_agent(), _Rec())

    assert seen == [runner.WRITE_TIMEOUT_S, runner.RETRY_TIMEOUT_S]
    assert runner.RETRY_TIMEOUT_S < runner.WRITE_TIMEOUT_S


def test_a_second_rejection_stops_rather_than_guessing_again(monkeypatch):
    """A second rejection means the hint did not help, and the right answer
    then is a human."""
    calls, parked = _reject_then(monkeypatch, ["batch_pickem/payouts.py"])

    r = runner._run_writer(_writer_agent(), _Rec())

    assert calls["n"] == 2, "it tried a third time"
    assert r["ok"] is False and r["attempts"] == 2
    assert parked["n"] == 2, "the second attempt was not parked too"


def test_a_call_that_never_finished_is_not_retried(monkeypatch):
    """A timeout or a session limit leaves no useful hint, and retrying into a
    rate limit is what agents/budget.py exists to stop."""
    calls, _ = _reject_then(monkeypatch, ["shared/feeds/espn.py"], ok_call=False)

    runner._run_writer(_writer_agent(), _Rec())

    assert calls["n"] == 1, "a failed call was retried"


def test_the_retry_is_recorded_so_the_cost_is_attributable(monkeypatch):
    _reject_then(monkeypatch, ["shared/feeds/espn.py"])

    rec = _Rec()
    runner._run_writer(_writer_agent(), rec)

    assert rec.metrics.get("scope_retry") == 1


def test_a_failing_suite_is_parked(monkeypatch):
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (True, "fixed it"))
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["shared/feeds/espn.py"])
    monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (False, "1 failed"))

    r = runner._run_writer(_writer_agent(), _Rec())

    assert r["ok"] is False and "test suite" in r["why"]
    assert r["branch"]


def test_no_change_is_a_success_not_a_failure(monkeypatch):
    """Most days there is nothing to fix. An agent that felt obliged to produce
    a diff every run would be actively dangerous."""
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (True, "nothing needed doing"))
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])

    rec = _Rec()
    r = runner._run_writer(_writer_agent(), rec)

    assert r["ok"] is True
    assert r["changed"] == []
    assert rec.failed is None


def test_a_cli_that_never_ran_is_recorded_as_a_failure(monkeypatch):
    """"claude CLI not found" and "timed out after 25 min" both arrive as a
    RETURN VALUE, not an exception, so runlog.track sees a clean exit and
    records `ok` unless the runner tells it otherwise. That is how the sre run
    at 2026-09-28 16:37 sat in v_job_health as a healthy 0.1s sweep whose
    entire report was one line saying the CLI was missing."""
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (False, "claude CLI not found."))
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])

    rec = _Rec()
    r = runner._run_writer(_writer_agent(), rec)

    assert r["ok"] is False
    assert rec.failed and "claude CLI not found" in rec.failed


def test_an_in_scope_passing_patch_is_committed(monkeypatch):
    committed = {}

    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (True, "subscribed to two leagues"))
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["shared/feeds/parlayapi.py"])
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, "ok"))
    monkeypatch.setattr(runner, "_commit",
                        lambda a, c, s: committed.setdefault("sha", "abc1234"))

    r = runner._run_writer(_writer_agent(), _Rec())

    assert r["ok"] is True and r["commit"] == "abc1234"


def test_the_writer_is_held_to_docs_only(monkeypatch):
    """Its scope allows **/*.py; the docs check is the second, tighter gate."""
    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda *a, **k: (True, "tidied the docstrings"))
    monkeypatch.setattr("agents.fence.changed_paths", lambda: ["run/digest.py"])
    monkeypatch.setattr("agents.fence.check_docs_only",
                        lambda paths: ["run/digest.py: the code changed"])
    monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, "ok"))

    r = runner._run_writer(get("writer"), _Rec())

    assert r["ok"] is False and "scope" in r["why"]


def test_a_missing_test_suite_is_not_a_pass():
    """Deleting tests/ must not silently restore no-gate behaviour."""
    import subprocess

    class P:
        returncode, stdout, stderr = 5, "no tests ran", ""

    orig = subprocess.run
    try:
        subprocess.run = lambda *a, **k: P()
        ok, why = runner._run_tests()
    finally:
        subprocess.run = orig

    assert ok is False and "refusing to commit blind" in why


def test_an_agent_with_its_own_entry_point_is_not_run_generically():
    with pytest.raises(SystemExit):
        runner.run(get("coverage_audit"))


# ------------------------------------------------------------------ budget

def test_a_recent_rate_limit_stops_unattended_runs(monkeypatch):
    monkeypatch.setattr(budget, "recent_rate_limit", lambda: 5.0)
    monkeypatch.setattr(budget, "spent_today", lambda: 0.0)

    ok, why = budget.may_run()

    assert ok is False and "rate limited" in why


def test_the_cap_stops_a_looping_agent(monkeypatch):
    monkeypatch.setattr(budget, "recent_rate_limit", lambda: None)
    monkeypatch.setattr(budget, "spent_today", lambda: 99.0)

    ok, why = budget.may_run()

    assert ok is False and "looping" in why


def test_force_overrides_both(monkeypatch):
    """A human asking for something specific outranks a daily cap."""
    monkeypatch.setattr(budget, "recent_rate_limit", lambda: 1.0)
    monkeypatch.setattr(budget, "spent_today", lambda: 99.0)

    assert budget.may_run(force=True)[0] is True


# ------------------------------------- what the RUN LOG says about a rejection
#
# Every gate above has been tested since the day it was written. What each one
# TELLS THE RUN LOG was not, and that is how eight rejected runs sat in
# v_job_health as successes: `ok:False` reached agents/__main__.py (exit 1,
# which Task Scheduler stored) and never reached `runs.status`.
#
# Each test here fails on the code as it stood on 2026-10-06.

class TestARejectedRunIsNotRecordedOk:
    """v_job_health read `sre runs=14 failures=0` for the 14 days to
    2026-10-06 while 6 of those 14 had been rejected out of scope and a 7th
    had refused on a dirty tree."""

    def test_a_dirty_tree_is_a_decline_not_a_silent_ok(self, monkeypatch):
        """The same guard, the same words and now the same STATUS as
        run/coverage_audit.py's copy of it -- a758e1a's argument applied to the
        other place that refuses to patch over somebody's uncommitted work."""
        monkeypatch.setattr(
            "agents.fence.git",
            lambda *a, **k: type("R", (), {"stdout": " M x.py"})())

        rec = _Rec()
        r = runner._run_writer(_writer_agent(), rec)

        assert r["ok"] is False
        assert rec.declined and "dirty" in rec.declined
        assert rec.failed is None, "a refusal is not a fault"

    def test_an_out_of_scope_rejection_is_recorded_failed(self, monkeypatch):
        """`failed`, not `declined`: this gate judges the agent's OWN output,
        and the run both produced no commit and left a tree that blocks the
        next agent run."""
        monkeypatch.setattr("agents.fence.git",
                            lambda *a, **k: type("R", (), {"stdout": ""})())
        monkeypatch.setattr("agents.claude_cli.ask_privileged",
                            lambda *a, **k: (True, "I improved the payouts"))
        monkeypatch.setattr("agents.fence.changed_paths",
                            lambda: ["batch_pickem/payouts.py"])
        # Parking is what the scope gate does now, so it has to be stubbed
        # here too -- see test_out_of_scope_changes_are_refused_and_never_tested.
        monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
        monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, ""))

        rec = _Rec()
        r = runner._run_writer(_writer_agent(), rec)

        assert r["ok"] is False
        assert rec.failed and "outside its scope" in rec.failed
        # WHICH path, because "went outside its scope" alone sends the reader
        # back to the log file this table exists to save them from.
        assert "batch_pickem/payouts.py" in rec.failed
        assert rec.declined is None

    def test_a_failing_suite_is_recorded_failed(self, monkeypatch):
        monkeypatch.setattr("agents.fence.git",
                            lambda *a, **k: type("R", (), {"stdout": ""})())
        monkeypatch.setattr("agents.claude_cli.ask_privileged",
                            lambda *a, **k: (True, "fixed it"))
        monkeypatch.setattr("agents.fence.changed_paths",
                            lambda: ["shared/feeds/espn.py"])
        monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
        monkeypatch.setattr(runner, "_run_tests", lambda **k: (False, "1 failed"))

        rec = _Rec()
        r = runner._run_writer(_writer_agent(), rec)

        assert r["ok"] is False
        assert rec.failed and "test suite failed" in rec.failed
        assert r["branch"] and r["branch"] in rec.failed, (
            "the error must name where the attempt was parked")

    def test_the_quota_that_caused_the_rejection_leads_the_error(self, monkeypatch):
        """d565518's bug on the path d565518 did not reach.

        An agent cut off mid-edit leaves a tree the gates then reject, so the
        LAST writer of `error` is the gate and the cause is gone. That is not a
        wording preference: agents/budget.py::recent_rate_limit greps
        `runs.error` for "rate limited" to hold every other agent off, and
        runlog keeps only the FIRST MAX_ERROR_CHARS -- so the cause has to lead
        or the back-off cannot see it.
        """
        from shared import runlog

        monkeypatch.setattr("agents.fence.git",
                            lambda *a, **k: type("R", (), {"stdout": ""})())
        monkeypatch.setattr(
            "agents.claude_cli.ask_privileged",
            lambda *a, **k: (False, "rate limited: You've hit your session "
                                    "limit · resets 11:30am"))
        monkeypatch.setattr("agents.fence.changed_paths",
                            lambda: ["batch_pickem/payouts.py"])
        monkeypatch.setattr("agents.fence.park", lambda b, r, paths=None: b)
        monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, ""))

        rec = _Rec()
        runner._run_writer(_writer_agent(), rec)

        assert rec.failed.startswith("the agent did not finish")
        assert "rate limited" in rec.failed[:runlog.MAX_ERROR_CHARS]
        # The gate's verdict is still there -- it is the second thing, not the
        # only thing.
        assert "outside its scope" in rec.failed


class _Rec:
    """Stand-in for a runlog Run.

    `declined` is tracked separately from `failed` so a test can assert WHICH
    of the three outcomes a path chose. The real Run lets fail() beat
    decline(); nothing here needs that, and collapsing them into one field
    would make "a refusal is not a fault" unassertable.
    """

    def __init__(self):
        self.metrics = {}
        self.failed = None
        self.declined = None

    def update(self, **kw):
        self.metrics.update(kw)

    def fail(self, error):
        self.failed = error

    def decline(self, why):
        self.declined = why


class TestTheWriteTimeoutClearsTheObservedRuntime:
    """25 minutes killed work that was finished.

    Measured over every recorded run to 2026-10-06: sre's slowest SUCCESSFUL
    run was 1290s and one run was killed at 1503s, against a 1500s ceiling --
    14% of headroom on a job whose runtime is decided by how much an LLM reads.
    streaming peaked at 979s and writer at 1093s.

    run/coverage_audit.py, the other caller of ask_privileged, had the identical
    problem and moved to 45 minutes in a run whose commit was already on main
    when the kill landed. These two have drifted apart twice before (see the
    dropped-return-value bug fixed in both), so the value is pinned equal.
    """

    def test_it_clears_the_slowest_run_on_record(self):
        from agents import runner

        assert runner.WRITE_TIMEOUT_S > 1503, \
            "the run killed at 1503s would still be killed"

    def test_it_leaves_headroom_over_the_slowest_SUCCESSFUL_run(self):
        from agents import runner

        # 1290s is sre's slowest completed run. A ceiling merely above it would
        # kill the next slightly slower one.
        assert runner.WRITE_TIMEOUT_S > 1290 * 1.5

    def test_it_matches_the_other_caller_of_ask_privileged(self):
        from agents import runner
        from run import coverage_audit

        assert runner.WRITE_TIMEOUT_S == coverage_audit.DECIDE_TIMEOUT_S, \
            "the two agent timeouts have drifted apart again"

    def test_the_timeout_plus_the_test_gate_fits_the_task_limit(self):
        from agents import runner

        # _run_tests() is capped at 900s and runs AFTER the CLI call returns.
        # Past the scheduler's 2h ExecutionTimeLimit, Windows kills the process
        # and there is no run-log row at all.
        assert runner.WRITE_TIMEOUT_S + 900 < 2 * 60 * 60

    def test_the_constant_is_what_actually_reaches_the_cli(self, monkeypatch):
        """The value was hardcoded as `25 * 60` inline, which is how it sat
        unexamined while the runs crept up on it. Every test above would still
        pass with a literal back at the call site, so this drives _run_writer
        and reads the timeout the CLI was really handed.
        """
        seen = {}

        monkeypatch.setattr("agents.fence.git",
                            lambda *a, **k: type("R", (), {"stdout": ""})())
        monkeypatch.setattr("agents.fence.changed_paths", lambda: [])

        def capture(prompt, trace_name=None, timeout=None, **k):
            seen["timeout"] = timeout
            return True, "nothing needed doing"

        monkeypatch.setattr("agents.claude_cli.ask_privileged", capture)
        monkeypatch.setattr(runner, "WRITE_TIMEOUT_S", 1234)

        runner._run_writer(_writer_agent(), _Rec())

        assert seen["timeout"] == 1234,             "the call site ignores WRITE_TIMEOUT_S and carries its own literal"
