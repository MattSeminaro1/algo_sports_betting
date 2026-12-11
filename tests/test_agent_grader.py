"""Grading the agents, and the loop that feeds a measured failure back.

TWO THINGS THESE TESTS DEFEND.

First, that the grade comes from an ORACLE. Every agent here writes a confident
report and several have been confidently wrong, so a grade derived from the
report grades the prose. Every measure is taken from something the agent does not
write: the run log, git, the archive.

Second, that changing nothing is not scored as failure. On 2026-09-29 the SRE
examined four failures, found every one environmental or already fixed, and
changed no code -- the correct outcome, and the one a naive productivity metric
punishes into inventing a patch.

And one thing they defend about the lessons file: a lesson needs evidence. An
agent's own output fed back to it is an amplifier, so "the analyst said X"
becoming doctrine is worse than recording nothing. Only "the analyst said X and
the archive said not-X" is a lesson.
"""

import json
import time

import pytest

from agents import grader


@pytest.fixture(autouse=True)
def lesson_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(grader, "LESSON_DIR", tmp_path / "lessons")
    return tmp_path / "lessons"


# ---------------------------------------------------------- survival oracle

def test_a_commit_still_in_the_branch_and_old_enough_survived(monkeypatch):
    monkeypatch.setattr(grader, "_git", lambda *a: _R(returncode=0, stdout=""))
    monkeypatch.setattr(grader, "_commit_age_h", lambda sha: 100.0)

    ok, why = grader.commit_survived("abc1234")

    assert ok is True
    assert "standing" in why


def test_a_commit_gone_from_the_branch_did_not_survive(monkeypatch):
    """A reset, a rebase that dropped it, or a force-push."""
    monkeypatch.setattr(grader, "_git",
                        lambda *a: _R(returncode=1, stdout=""))

    ok, why = grader.commit_survived("abc1234")

    assert ok is False
    assert "no longer in the branch" in why


def test_a_reverted_commit_did_not_survive(monkeypatch):
    def fake(*args):
        if args[0] == "merge-base":
            return _R(returncode=0, stdout="")
        if args[0] == "log":
            return _R(returncode=0, stdout="def5678 Revert \"abc1234 the thing\"")
        return _R(returncode=0, stdout="")

    monkeypatch.setattr(grader, "_git", fake)

    ok, why = grader.commit_survived("abc1234")

    assert ok is False
    assert "reverted by" in why


def test_a_young_commit_is_NOT_yet_evidence(monkeypatch):
    """None, not True. A patch that has stood two hours has stood nothing --
    the same-day revert is the common case."""
    monkeypatch.setattr(grader, "_git", lambda *a: _R(returncode=0, stdout=""))
    monkeypatch.setattr(grader, "_commit_age_h", lambda sha: 2.0)

    ok, why = grader.commit_survived("abc1234")

    assert ok is None
    assert "needed" in why


def test_no_commit_is_not_a_verdict():
    assert grader.commit_survived("")[0] is None


# ------------------------------------------------------------- the scorecard

def _run_row(**m):
    return {"run_id": 1, "started_ts": time.time() - 3600, "ended_ts": None,
            "duration_s": 100.0, "status": "ok", "error": None, "m": m}


def test_changing_nothing_is_counted_separately_from_failing(monkeypatch):
    """The distinction the whole scorecard turns on."""
    monkeypatch.setattr(grader, "runs",
                        lambda a, days=14.0: [_run_row(changed=0),
                                              _run_row(changed=0)])

    c = grader.scorecard("sre")

    assert c["no_change"] == 2
    assert c["failed"] == 0


def test_a_self_commit_is_counted(monkeypatch):
    """An agent committing its own work bypassed every gate until 2026-09-29,
    so the count is worth having on the scorecard even now it is gated."""
    monkeypatch.setattr(grader, "runs",
                        lambda a, days=14.0: [_run_row(self_committed=True,
                                                       commit="abc1234")])
    monkeypatch.setattr(grader, "commit_survived", lambda s: (True, "standing"))

    assert grader.scorecard("streaming")["self_committed"] == 1


def test_rejections_are_split_by_which_gate(monkeypatch):
    """Scope and tests are different failures: one is remit, one is broken."""
    monkeypatch.setattr(grader, "runs",
                        lambda a, days=14.0: [_run_row(rejected="scope"),
                                              _run_row(rejected="tests")])

    c = grader.scorecard("sre")

    assert c["rejected_scope"] == 1 and c["rejected_tests"] == 1


def test_an_agent_that_never_ran_says_so(monkeypatch):
    monkeypatch.setattr(grader, "runs", lambda a, days=14.0: [])

    assert grader.scorecard("pm") == {"agent": "pm", "runs": 0}


def test_cost_is_summed_across_runs(monkeypatch):
    monkeypatch.setattr(grader, "runs",
                        lambda a, days=14.0: [_run_row(cost_usd=1.5),
                                              _run_row(cost_usd=2.25)])

    assert grader.scorecard("sre")["cost_usd"] == 3.75


# ------------------------------------------------------------------ lessons

def test_a_lesson_needs_an_oracle():
    """Without evidence this is a way to teach an agent its own mistakes as
    doctrine, which is worse than teaching it nothing."""
    with pytest.raises(ValueError):
        grader.add_lesson("analyst", claim="something", oracle="",
                          correction="do better")
    with pytest.raises(ValueError):
        grader.add_lesson("analyst", claim="", oracle="the archive said no",
                          correction="do better")
    with pytest.raises(ValueError):
        grader.add_lesson("analyst", claim="x", oracle="y", correction="  ")


def test_a_lesson_records_all_three_parts():
    grader.add_lesson("analyst",
                      claim="09-21 capture failed",
                      oracle="StatsAPI: 3 games scheduled",
                      correction="check the schedule first")

    body = grader.lessons("analyst")

    assert "09-21 capture failed" in body
    assert "StatsAPI: 3 games scheduled" in body
    assert "check the schedule first" in body


def test_lessons_accumulate_rather_than_overwrite():
    grader.add_lesson("analyst", claim="first", oracle="o", correction="c")
    grader.add_lesson("analyst", claim="second", oracle="o", correction="c")

    body = grader.lessons("analyst")

    assert "first" in body and "second" in body
    assert body.count("# What analyst has been wrong about") == 1, \
        "the header was written twice"


def test_an_agent_with_no_lessons_reads_empty():
    assert grader.lessons("nobody") == ""


# ------------------------------------------------- the loop back to the agent

def test_lessons_reach_the_agents_briefing():
    """The whole of the 'learning'. If this breaks, grading is just a report."""
    from agents.registry import get
    from agents.runner import _system

    grader.add_lesson("analyst", claim="UNIQUE-CLAIM-7b3f",
                      oracle="the archive disagreed", correction="do X instead")

    briefing = _system(get("analyst"))

    assert "UNIQUE-CLAIM-7b3f" in briefing
    assert "WHERE YOU HAVE BEEN WRONG BEFORE" in briefing


def test_an_agent_with_no_lessons_gets_no_empty_header():
    """An empty section reads as 'nothing to learn', which is a claim."""
    from agents.registry import get
    from agents.runner import _system

    assert "WHERE YOU HAVE BEEN WRONG" not in _system(get("pm"))


def test_every_agent_can_be_graded():
    """A new agent must not fall out of the scorecard silently."""
    # The import IS the schema registration -- shared.db applies only what has
    # been registered, so without it the isolated test database has no `runs`
    # table at all and this fails on the query rather than on the thing it is
    # checking.
    from shared import runlog  # noqa: F401

    from agents.registry import AGENTS

    for name in AGENTS:
        c = grader.scorecard(name, days=0.001)
        assert c["agent"] == name


class _R:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout
