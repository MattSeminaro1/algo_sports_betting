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

    The tree is LEFT ALONE rather than parked -- see
    test_an_out_of_scope_change_is_left_alone_not_parked in
    tests/test_sre_dispatch.py for why moving it is the unsafe option.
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
    assert not parked, "an out-of-scope path was moved; it may not be the agent's"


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


class _Rec:
    """Stand-in for a runlog Run."""

    def __init__(self):
        self.metrics = {}
        self.failed = None

    def update(self, **kw):
        self.metrics.update(kw)

    def fail(self, error):
        self.failed = error
