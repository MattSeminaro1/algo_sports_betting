"""An agent that commits its own work must not thereby skip the gates.

WHAT HAPPENED. The streaming agent, 2026-09-29:

    19:54:09  run starts
    20:08:25  THE AGENT RUNS `git commit` ITSELF and pushes 8 files
    20:09:11  run ends; the runner finds a clean working tree, records
              changed=0, and returns "no change was needed"

So `fence.check_scope` ran against an empty list, THE TEST SUITE NEVER RAN, and
no pricing notification could fire. The commit was already on the branch and
pushed. It happened to be good work -- verified by hand afterwards -- which is
luck, not a gate.

Every write agent holds `--dangerously-skip-permissions` and `git` is right
there. Only `run/agent_daemon.py`'s inline prompt even asks an agent not to
commit, and a brief is a request. The gates assumed changes would be waiting in
the working tree.

So the runner compares HEAD before and after. I had removed that line the same
day, on the SRE agent's correct observation that it was assigned and never read,
and replaced it with the comment "HEAD does not move during a run" -- which the
streaming agent disproved within hours. Dead code and a wrong reason to delete it
are different things.
"""

import pytest

from agents import runner
from agents.registry import get


class _Git:
    """A git stand-in that can report HEAD moving mid-run."""

    def __init__(self, head="aaaa111", after=None, dirty_after=""):
        self.head = head
        self.after = after or head
        self.dirty_after = dirty_after
        self.moved = False
        self.calls = []

    def __call__(self, *args, **kw):
        self.calls.append(args)
        if args[:1] == ("rev-parse",) and "HEAD" in args:
            sha = self.after if self.moved else self.head
            return _R(stdout=sha)
        if args[:1] == ("status",):
            return _R(stdout=self.dirty_after if self.moved else "")
        if args[:1] == ("diff",) and "--name-only" in args:
            return _R(stdout="shared/feeds/espn.py\n")
        return _R()


class _R:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


class _Rec:
    def __init__(self):
        self.metrics = {}
        self.failed = None
        self.declined = None

    def update(self, **kw):
        self.metrics.update(kw)


    # fail() and decline() because _run_writer's gate paths now record their
    # outcome in the run log, not just in the dict they return. A stand-in that
    # is missing a method the real Run has does not fail loudly here -- it
    # raises AttributeError from inside the code under test and reads like a
    # bug in the gate. The canonical copy of this class is in
    # tests/test_agent_runner.py; three files keep their own.
    def fail(self, error):
        self.failed = error

    def decline(self, why):
        self.declined = why


@pytest.fixture
def wired(monkeypatch):
    """A streaming run where the agent commits its own work."""
    g = _Git(head="aaaa111", after="bbbb222")
    state = {"tested": False}

    monkeypatch.setattr("agents.fence.git", g)
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])
    monkeypatch.setattr(
        "agents.claude_cli.ask_privileged",
        lambda p, **k: (setattr(g, "moved", True), (True, "committed it"))[1])
    monkeypatch.setattr(runner, "_run_tests",
                        lambda **k: (state.update(tested=True) or (True, "ok")))
    monkeypatch.setattr(runner, "_notify_if_pricing", lambda *a: None)
    return g, state


def test_a_self_commit_is_detected(wired):
    g, _ = wired

    r = runner._run_writer(get("streaming"), _Rec())

    assert r["ok"] is True
    assert r["changed"], "the agent's committed files were not seen at all"


def test_the_test_suite_RUNS_on_a_self_commit(wired):
    """The half that was skipped. Everything else here is bookkeeping."""
    g, state = wired

    runner._run_writer(get("streaming"), _Rec())

    assert state["tested"] is True, \
        "an agent committed its own work and the tests never ran"


def test_the_committed_files_are_scope_checked(monkeypatch):
    """An out-of-scope self-commit must be caught like any other.

    THIS TEST CAUGHT THE RETRY'S FIRST BUG. With one retry added (2026-10-11),
    attempt 1 rejected the self-commit and reset main, and attempt 2 then saw a
    clean tree and no new commit -- so the run took the "nothing was needed"
    early return and reported ok. A rejected first attempt whose retry changes
    nothing is NOT a clean sweep: the work is outstanding and parked on a
    branch, which is the run most worth looking at.
    """
    g = _Git(head="aaaa111", after="bbbb222")

    def diff(*args, **kw):
        if args[:1] == ("diff",):
            return _R(stdout="config.local.json\n")
        return _Git.__call__(g, *args, **kw)

    monkeypatch.setattr("agents.fence.git", diff)
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])
    monkeypatch.setattr(
        "agents.claude_cli.ask_privileged",
        lambda p, **k: (setattr(g, "moved", True), (True, "x"))[1])
    monkeypatch.setattr(runner, "_run_tests",
                        lambda **k: pytest.fail("scope must be checked first"))

    r = runner._run_writer(get("streaming"), _Rec())

    assert r["ok"] is False
    assert "outside its scope" in r["why"]


def test_a_failing_suite_moves_main_back(monkeypatch):
    """PARKING THE WORKING TREE IS NOT ENOUGH when the agent already committed:
    the failing patch is in the branch's history, so main has to move."""
    g = _Git(head="aaaa111", after="bbbb222")
    monkeypatch.setattr("agents.fence.git", g)
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])
    monkeypatch.setattr(
        "agents.claude_cli.ask_privileged",
        lambda p, **k: (setattr(g, "moved", True), (True, "x"))[1])
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (False, "1 failed"))

    r = runner._run_writer(get("streaming"), _Rec())

    assert r["ok"] is False
    assert r["branch"], "the rejected commits were not preserved"
    # The commits are kept on a branch BEFORE main is moved, or they are lost.
    branched = [c for c in g.calls if c[:1] == ("branch",)]
    reset = [c for c in g.calls if c[:2] == ("reset", "--hard")]
    assert branched, "no branch was made; the agent's work would be destroyed"
    assert reset, "main was left on the failing commit"
    assert g.calls.index(branched[0]) < g.calls.index(reset[0])
    assert reset[0][-1] == "aaaa111", "main was not reset to the pre-run HEAD"


def test_a_passing_self_commit_is_not_committed_twice(wired, monkeypatch):
    """It already made the commit. A second, empty one on top is noise in the
    history and makes the grader's survival check harder to read.

    Patched through monkeypatch, not by assignment: the first version of this
    test rebound runner._commit permanently and leaked into every test that ran
    after it in the same process.
    """
    g, _ = wired
    committed = []
    monkeypatch.setattr(runner, "_commit",
                        lambda *a: committed.append(a) or "zzz")

    r = runner._run_writer(get("streaming"), _Rec())

    assert r["ok"] is True
    assert not committed, "the runner committed on top of the agent"


def test_the_self_commit_is_recorded_for_the_grader(wired):
    """It is on the scorecard, so a habit of self-committing is visible even
    though it is now gated."""
    g, _ = wired
    rec = _Rec()

    runner._run_writer(get("streaming"), rec)

    assert rec.metrics.get("self_committed") is True


def test_an_ordinary_run_still_reports_no_self_commit(monkeypatch):
    """HEAD did not move: the flag must be False, not absent."""
    g = _Git(head="aaaa111", after="aaaa111")
    monkeypatch.setattr("agents.fence.git", g)
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda p, **k: (True, "nothing needed"))
    rec = _Rec()

    runner._run_writer(get("streaming"), rec)

    assert rec.metrics.get("self_committed") is False
