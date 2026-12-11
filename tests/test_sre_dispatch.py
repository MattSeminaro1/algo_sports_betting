"""The watchdog hands findings to the SRE agent. What it hands over, and when.

This is the one path in the repo where a machine decision leads to an unattended
commit to main with no human in the loop, so the gates on it are the point:

  * ALLOWLISTED ISSUES ONLY. Code has to be a plausible cause. A stale board
    needs a headed Chrome, not a patch; low credits are a quota. Dispatching for
    those spends a run to be told "this is environmental", which the brief
    already requires the agent to say.
  * ONLY WHAT WAS WORTH PAGING A HUMAN ABOUT. The caller passes the
    post-suppression list, so shared/alertstate.py's cooldown is also the
    agent's -- a finding suppressed for six days does not buy six unattended
    code changes.
  * AN OFF SWITCH that does not touch anything else.
  * THE HANDOFF IS A FILE, inspectable afterwards, and consumed once.
"""

import json

import pytest

from agents import runner
from agents.registry import get
from run import watchdog


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "OUT_DIR", tmp_path)
    monkeypatch.setattr(watchdog, "SRE_INBOX", tmp_path / "sre_inbox.json")
    return tmp_path / "sre_inbox.json"


def _finding(issue, title="t", body="b"):
    return {"issue": issue, "action": "none", "title": title, "body": body}


# ------------------------------------------------------------- what dispatches

@pytest.mark.parametrize("issue", sorted(watchdog.SRE_DISPATCH_ISSUES))
def test_a_code_shaped_finding_dispatches(issue, inbox, monkeypatch):
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    out = watchdog.dispatch_sre([_finding(issue)])

    assert out is not None
    assert spawned, f"{issue} did not dispatch"


def test_an_absent_job_does_not_dispatch_forever(inbox, monkeypatch):
    """`job_missing` was in the dispatch set until the SRE argued it out.

    A job absent because no scheduled task exists cannot be fixed by any code
    change, so the finding never clears -- and a finding that never clears, in a
    set that dispatches on every cooldown lapse, is an unattended run every seven
    days forever to be told the same thing. Absent jobs still alert; they just do
    not summon an agent that cannot help.
    """
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    assert "job_missing" not in watchdog.SRE_DISPATCH_ISSUES
    assert watchdog.dispatch_sre([_finding("job_missing")]) is None
    assert not spawned


@pytest.mark.parametrize("issue", [
    # CANNOT CLEAR without a human, so dispatching means a run every cooldown
    # lapse forever. This is the rule the whole list is filtered by.
    "job_missing",
    "task_not_run",
    # No code change helps. A scrape needs a headed Chrome for DataDome, and a
    # scrape broken by CODE surfaces as job_failing, which IS dispatched.
    "board_stale",
    "board_missing",
    # A quota, clearing on a billing cycle rather than on anything an agent
    # could do. Patching around it is the exact failure the brief calls out.
    "credits_low",
    "credits_unknown",
    # Polling freshness against an upstream: the phone `rerun` button fixes
    # these in seconds and the daily job already retries. account_store_error
    # IS dispatched, because it names a fault rather than a delay.
    "account_stale",
    "account_ledger_stale",
    "account_never_polled",
])
def test_an_environmental_finding_does_not_dispatch(issue, inbox, monkeypatch):
    """Each of these would spend a privileged run to be told 'environmental'."""
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    assert watchdog.dispatch_sre([_finding(issue)]) is None
    assert not spawned, f"{issue} dispatched an agent it cannot help"


# THE WIDENING, asserted by name rather than only by count. These are freshness
# and fault findings where an upstream delay and a broken capture path look
# identical from outside the code -- the brief requires the agent to report the
# first and fix the second, and only reading the code tells them apart.
@pytest.mark.parametrize("issue", [
    "settlement_missing", "settlement_stale",
    "outcomes_missing", "outcomes_stale",
    "closing_lines_missing", "closing_lines_stale",
    "account_store_error", "live_feed_stalled", "task_unknown",
])
def test_the_widened_issues_dispatch(issue, inbox, monkeypatch):
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    assert issue in watchdog.SRE_DISPATCH_ISSUES
    assert watchdog.dispatch_sre([_finding(issue)]) is not None
    assert spawned, f"{issue} was added to the set but did not dispatch"


def test_every_dispatchable_issue_can_actually_clear():
    """The rule, as a test rather than a comment.

    A finding that cannot clear without a human turns the dispatch set into a
    perpetual loop -- an unattended privileged run every cooldown lapse, forever,
    to be told the same thing. `job_missing` was in the set until the SRE agent
    itself made this argument on its first live run.
    """
    never_clears = {"job_missing", "task_not_run", "credits_low",
                    "credits_unknown", "board_stale", "board_missing"}

    overlap = watchdog.SRE_DISPATCH_ISSUES & never_clears

    assert not overlap, f"these cannot clear without a human: {sorted(overlap)}"


def test_nothing_dispatches_when_there_are_no_findings(inbox, monkeypatch):
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    assert watchdog.dispatch_sre([]) is None
    assert not spawned


def test_one_run_for_the_whole_batch(inbox, monkeypatch):
    """Three findings on one night are usually three symptoms of one cause. An
    agent that sees all three might notice; three agents each seeing one will
    write three unrelated patches and two will be wrong."""
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    watchdog.dispatch_sre([_finding("job_failing"), _finding("orphan_runs"),
                           _finding("metrics_flatlined")])

    assert len(spawned) == 1
    assert len(json.loads(inbox.read_text(encoding="utf-8"))["findings"]) == 3


# ------------------------------------------------------------- the off switch

def test_the_env_override_stops_dispatch(inbox, monkeypatch):
    spawned = []
    monkeypatch.setenv("SRE_AUTOFIX", "0")
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    assert watchdog.dispatch_sre([_finding("job_failing")]) is None
    assert not spawned
    assert not inbox.exists(), "an inbox was written for a run that never fires"


@pytest.mark.parametrize("value,enabled", [
    ("0", False), ("false", False), ("no", False), ("off", False),
    ("1", True), ("true", True), ("", True),
])
def test_the_switch_reads_the_obvious_spellings(value, enabled, monkeypatch):
    monkeypatch.setenv("SRE_AUTOFIX", value)

    assert watchdog.sre_autofix_enabled() is enabled


def test_it_is_on_by_default(monkeypatch):
    """A deliberate posture: the owner asked for an agent that fixes failures
    without being asked, and the rails are in agents/fence.py rather than here.
    If this ever defaults to off, the alert path silently stops acting."""
    monkeypatch.delenv("SRE_AUTOFIX", raising=False)
    monkeypatch.setattr("shared.config._load_local", lambda: {})

    assert watchdog.sre_autofix_enabled() is True


def test_a_broken_config_does_not_disable_it(monkeypatch):
    """Failing closed here would mean a corrupt config quietly stops the SRE
    while every check still reports green."""
    monkeypatch.delenv("SRE_AUTOFIX", raising=False)

    def boom():
        raise RuntimeError("unreadable")

    monkeypatch.setattr("shared.config._load_local", boom)

    assert watchdog.sre_autofix_enabled() is True


# ------------------------------------------------------------- a dry run

def test_a_dry_run_writes_nothing_and_spawns_nothing(inbox, monkeypatch):
    spawned = []
    monkeypatch.setattr(watchdog.subprocess, "Popen",
                        lambda *a, **k: spawned.append(a))

    out = watchdog.dispatch_sre([_finding("job_failing")], dry_run=True)

    assert out is not None, "a dry run should still report what it would do"
    assert not spawned
    assert not inbox.exists()


# ------------------------------------------------------------- the handoff

def test_the_inbox_reaches_the_prompt(inbox):
    inbox.write_text(json.dumps({
        "written_at": "2026-09-28T17:00:00",
        "findings": [{"issue": "job_failing",
                      "title": "sync_lineups failed 3x",
                      "body": "see the failures example"}]}), encoding="utf-8")

    text = runner._context(get("sre"))

    assert "sync_lineups failed 3x" in text
    assert "see the failures example" in text


def test_the_inbox_is_consumed_so_it_is_acted_on_once(inbox):
    """Otherwise an `agents run sre` typed by hand next week silently answers
    last night's alert, and a retry re-patches something already fixed."""
    inbox.write_text(json.dumps({"findings": [{"issue": "job_failing",
                                              "title": "x", "body": "y"}]}),
                     encoding="utf-8")

    runner._context(get("sre"))

    assert not inbox.exists()
    assert inbox.with_suffix(".json.handled").exists(), \
        "the handoff was deleted rather than kept for reading"


def test_a_preview_does_not_consume_the_inbox(inbox):
    """A --dry-run that swallowed tonight's findings would be a preview with a
    destructive side effect."""
    inbox.write_text(json.dumps({"findings": [{"issue": "job_failing",
                                              "title": "x", "body": "y"}]}),
                     encoding="utf-8")

    text = runner._context(get("sre"), consume=False)

    assert inbox.exists()
    assert "preview" in text


def test_a_corrupt_inbox_is_reported_not_raised(inbox):
    """The agent should be told the handoff was unreadable rather than the run
    dying before it starts."""
    inbox.write_text("{not json", encoding="utf-8")

    text = runner._context(get("sre"))

    assert "unreadable" in text


def test_no_inbox_is_simply_no_context(inbox):
    text = runner._context(get("sre"))

    assert "WHAT THE WATCHDOG FOUND" not in text


# THE HANDOFF HAS TO REACH THE AGENT THAT IS A WRITER, which is the one case
# that matters and the one that was broken: _run_reader assembled context and
# _run_writer did not, so the SRE -- the entire reason the inbox exists -- got
# its standing goal and never the findings. Everything looked right from the
# outside: the watchdog dispatched, the file was written, and nothing read it.
def test_the_writer_path_injects_the_inbox(inbox, monkeypatch):
    seen = {}
    inbox.write_text(json.dumps({"findings": [
        {"issue": "job_failing", "title": "UNIQUE-MARKER-9f2a",
         "body": "b"}]}), encoding="utf-8")

    monkeypatch.setattr("agents.fence.git",
                        lambda *a, **k: type("R", (), {"stdout": ""})())
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda p, **k: seen.update(prompt=p) or (True, "done"))
    monkeypatch.setattr("agents.fence.changed_paths", lambda: [])

    runner._run_writer(get("sre"), _Rec())

    assert "UNIQUE-MARKER-9f2a" in seen.get("prompt", ""), \
        "the SRE was dispatched without the findings it was dispatched for"


def test_an_out_of_scope_change_is_parked_whole_not_left_in_the_tree(monkeypatch):
    """REVERSED 2026-10-11, and the reason it was the other way still stands.

    The 25-minute window is unclosable: refusing to START on a dirty tree says
    nothing about a file that becomes dirty DURING the run, and no snapshot
    taken beforehand can see one. That nearly cost three files while the
    feature was being built. So leaving the tree alone was chosen because an
    out-of-scope path is the one most likely to be someone else's.

    WHAT CHANGED IS THE MEASURED COST OF THE ALTERNATIVE, not the argument. In
    the three days to 2026-10-11 that fail-safe produced THIRTEEN declined runs
    from two rejected patches -- writer 06:00, streaming 06:30, sre 07:00,
    coverage_audit 08:00, every morning, each one a real scheduled job that did
    not happen. And on 2026-10-04 it ended with a human sweeping an agent's
    rejected patch into 9ab8a0e and having to split it back out, because
    nothing on any surface said whose work it was. A fail-safe that fires daily
    and is read weekly trains people to ignore it.

    PARKING IS NOT DELETION, which is what makes the trade acceptable:
    fence.park commits every path to the branch BEFORE reverting it, so a
    human's concurrent edit comes back with `git checkout <branch> -- <path>`.
    It is the same bet test_a_failing_suite_still_parks already takes with the
    same path list, and agents/fence.py's docstring always claimed both paths
    behaved this way.

    The real fix is to stop inferring authorship from a diff: a stream-json run
    would record the agent's own Edit/Write tool uses. Until then the branch is
    the safety net.
    """
    parked = {}
    monkeypatch.setattr(
        "agents.fence.git",
        lambda *a, **k: type("R", (), {"stdout": "", "returncode": 0})())
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["agents/README.md", "shared/feeds/espn.py"])
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda p, **k: (True, "x"))
    monkeypatch.setattr("agents.fence.park",
                        lambda b, r, paths=None: parked.update(p=paths) or b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (True, "ok"))

    r = runner._run_writer(get("sre"), _Rec())

    assert r["ok"] is False
    # THE WHOLE PATCH, not only the violating path: the in-scope half of a
    # rejected patch is not a landable change on its own, and leaving it behind
    # is what kept the tree dirty.
    assert parked.get("p") == ["agents/README.md", "shared/feeds/espn.py"]
    assert r["branch"], "the caller was not told where the work went"


def test_a_failing_suite_still_parks(monkeypatch):
    """Those changes passed the scope check, so they are plausibly the agent's
    -- and parking preserves them on a branch rather than discarding them."""
    parked = {}
    monkeypatch.setattr(
        "agents.fence.git",
        lambda *a, **k: type("R", (), {"stdout": "", "returncode": 0})())
    monkeypatch.setattr("agents.fence.changed_paths",
                        lambda: ["shared/feeds/espn.py"])
    monkeypatch.setattr("agents.claude_cli.ask_privileged",
                        lambda p, **k: (True, "x"))
    monkeypatch.setattr("agents.fence.park",
                        lambda b, r, paths=None: parked.update(p=paths) or b)
    monkeypatch.setattr(runner, "_run_tests", lambda **k: (False, "1 failed"))

    r = runner._run_writer(get("sre"), _Rec())

    assert r["ok"] is False and r["branch"]
    assert parked["p"] == ["shared/feeds/espn.py"]


def test_a_tree_dirty_before_the_run_still_refuses(monkeypatch):
    """The subtraction must not become a way to patch over existing work."""
    monkeypatch.setattr(
        "agents.fence.git",
        lambda *a, **k: type("R", (), {"stdout": " M x.py", "returncode": 0})())

    r = runner._run_writer(get("sre"), _Rec())

    assert r["ok"] is False and "dirty" in r["why"]


def test_both_run_paths_assemble_context():
    """Guards the asymmetry itself rather than one side of it."""
    import inspect

    for fn in (runner._run_reader, runner._run_writer):
        assert "_context(agent)" in inspect.getsource(fn), \
            f"{fn.__name__} does not inject context"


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
