"""An agent nobody can see is an agent nobody can trust.

On 2026-09-26 v_job_health listed thirteen jobs and not one of the three
agents. `coverage_audit` and `watchdog` were registered in runlog.JOB_KIND but
never called track() -- declared, not wired -- and `agent_daemon`, being a
daemon, could not use track() at all. The consequence: the daemon was killed on
2026-09-15 and sat dead for ELEVEN DAYS while every check passed.

These tests cover the three pieces that close that: the heartbeat, the
missing-job check, and the digest line that surfaces the analyst.
"""

import time

import pytest


# ---------------------------------------------------------------- watchdog

def test_a_job_that_never_ran_is_reported(monkeypatch):
    """The failure mode with NO evidence: nothing failed, nothing orphaned."""
    from run import watchdog

    monkeypatch.setattr(watchdog, "EXPECTED_JOBS", {"ghost_job": 24.0})
    monkeypatch.setattr("shared.runlog.last", lambda job: None)

    found = watchdog.check_missing_jobs()

    assert found is not None
    assert found["issue"] == "job_missing"
    assert "ghost_job (never)" in found["body"]


def test_a_job_that_ran_too_long_ago_is_reported(monkeypatch):
    from run import watchdog

    monkeypatch.setattr(watchdog, "EXPECTED_JOBS", {"sleepy": 2.0})
    monkeypatch.setattr("shared.runlog.last",
                        lambda job: {"started_ts": time.time() - 10 * 3600})

    found = watchdog.check_missing_jobs()

    assert found is not None
    assert "10h ago" in found["body"]


def test_a_job_that_ran_recently_is_not_reported(monkeypatch):
    """The alert has to be quiet when things work, or it gets ignored."""
    from run import watchdog

    monkeypatch.setattr(watchdog, "EXPECTED_JOBS", {"fresh": 24.0})
    monkeypatch.setattr("shared.runlog.last",
                        lambda job: {"started_ts": time.time() - 60})

    assert watchdog.check_missing_jobs() is None


def test_the_check_is_registered():
    """A check that exists but is not in CHECKS never runs."""
    from run import watchdog

    assert watchdog.check_missing_jobs in watchdog.CHECKS


def test_the_agents_are_all_expected():
    """Each agent must be in EXPECTED_JOBS or its death is silent again."""
    from run import watchdog

    for job in ("analyst", "coverage_audit", "agent_daemon"):
        assert job in watchdog.EXPECTED_JOBS, f"{job} can die unnoticed"


# ---------------------------------------------------------------- heartbeat

def test_the_heartbeat_is_rate_limited():
    """It fires on every stream frame, including keepalives.

    Unthrottled that is a database write per frame, which would make the run
    log mostly heartbeat and drown the real runs.
    """
    from run import agent_daemon

    state = {"last": time.time()}          # just beat
    agent_daemon.heartbeat(state)          # must be a no-op

    assert state["last"] <= time.time()

    state = {"last": 0.0}                  # never beat
    agent_daemon.heartbeat(state)

    assert state["last"] > 0, "the first heartbeat must always fire"


def test_the_heartbeat_cannot_kill_the_listener(monkeypatch):
    """Bookkeeping must never take down the thing it is bookkeeping for."""
    from run import agent_daemon

    def boom(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr("shared.runlog.track", boom)

    agent_daemon.heartbeat({"last": 0.0})   # must not raise


def test_the_stream_cannot_block_forever(monkeypatch):
    """timeout=None hung the daemon for 11h on a half-open socket (11-01).

    The read window must outlast ntfy's 45s keepalive or a healthy stream
    gets torn down every minute.
    """
    import curl_cffi.requests
    from run import agent_daemon

    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        raise KeyboardInterrupt        # listen() returns on this

    monkeypatch.setattr(curl_cffi.requests, "get", fake_get)
    monkeypatch.setattr("shared.notify.command_topic", lambda: "t" * 20)
    monkeypatch.setattr(agent_daemon, "heartbeat", lambda _s: None)
    monkeypatch.setattr(agent_daemon, "log", lambda _m: None)  # not the real log

    agent_daemon.listen()

    assert seen["stream"] is True
    timeout = seen["timeout"]
    assert timeout is not None, "a stream with no timeout never notices a dead socket"
    total = sum(timeout) if isinstance(timeout, tuple) else timeout
    assert 2 * 45 < total <= 300


# ------------------------------------------------------------------ digest

def test_the_digest_says_when_the_analyst_has_not_run(tmp_path, monkeypatch):
    """SILENCE IS NOT A PASS.

    Omitting the section when there is no report reads as 'nothing found',
    which is the same mistake that let a dead daemon look healthy.
    """
    from run import digest

    monkeypatch.setattr(digest, "AGENT_DIR", tmp_path)

    assert "no report yet" in digest._analyst_lines()[0]


def test_the_digest_flags_a_stale_report(tmp_path, monkeypatch):
    from run import digest

    p = tmp_path / "analyst_20260101_000000.md"
    p.write_text("# old\n\nsomething", encoding="utf-8")
    old = time.time() - 5 * 24 * 3600
    import os
    os.utime(p, (old, old))
    monkeypatch.setattr(digest, "AGENT_DIR", tmp_path)

    assert "STALE" in digest._analyst_lines()[0]


def test_the_digest_quotes_the_closing_line(tmp_path, monkeypatch):
    """The analyst is told to end with the one thing worth attention."""
    from run import digest

    (tmp_path / "analyst_20260926_120000.md").write_text(
        "# report\n\nlots of detail here\n\n"
        "**Most worth attention:** the archive stopped growing on 09-24.\n",
        encoding="utf-8")
    monkeypatch.setattr(digest, "AGENT_DIR", tmp_path)

    line = digest._analyst_lines()[0]

    assert "the archive stopped growing on 09-24." in line
    assert "Most worth attention" not in line, "the label should be stripped"
    assert "**" not in line


def test_the_digest_picks_the_newest_report(tmp_path, monkeypatch):
    from run import digest

    (tmp_path / "analyst_20260101_000000.md").write_text(
        "old\n\nthe OLD finding", encoding="utf-8")
    (tmp_path / "analyst_20260926_120000.md").write_text(
        "new\n\nthe NEW finding", encoding="utf-8")
    monkeypatch.setattr(digest, "AGENT_DIR", tmp_path)

    assert "NEW" in digest._analyst_lines()[0]


# -------------------------------------------------------------- run logging

def _registered_agents() -> list[str]:
    """Every agent name, FROM THE REGISTRY rather than a literal list.

    A hand-written list is what let this regress: it said analyst,
    coverage_audit, agent_daemon and passed for weeks while sre, writer,
    streaming and pm were added to agents/registry.py and put on schedules.
    Driving the parametrize off the registry means adding an agent and
    forgetting runlog.JOB_KIND fails a test instead of silently filing the new
    agent as a batch job.
    """
    from agents.registry import AGENTS

    # agent_daemon is not in the registry -- it is the daemon that RUNS the
    # registry -- but it logs runs under its own job name and needs the kind
    # for the same reason, so it is named explicitly.
    return sorted(set(AGENTS) | {"agent_daemon"})


@pytest.mark.parametrize("job", _registered_agents())
def test_every_agent_has_a_job_kind(job):
    """Without this a job falls through to the default and cannot be filtered
    out of the batch view it does not belong in.

    Concretely: DEFAULT_KIND is "batch", and the Grafana pipeline dashboard
    counts `kind = 'batch' AND age_h > 26` as stale jobs. An unlisted weekly
    agent reports itself broken four days out of seven.
    """
    from shared import runlog

    assert runlog.JOB_KIND.get(job) == "agent"
