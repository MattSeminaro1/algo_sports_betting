"""run.deploy: agents ship board_live, but only committed, tested code.

2026-10-15: the live app was the 10-07 build, 13 commits behind, and the
operator decided "let agents deploy". Nothing here starts the real task, runs
mix, or pushes: every outward call is replaced.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from run import deploy, watchdog


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("LOCK", "RESULT", "BLOCKED"):
        monkeypatch.setattr(deploy, name, tmp_path / name.lower())
    stamp = tmp_path / "start_erl.data"
    stamp.write_text("x")
    os.utime(stamp, (1_000_000.0, 1_000_000.0))
    monkeypatch.setattr(watchdog, "RELEASE_STAMP", stamp)
    pushes, popens, runs = [], [], []
    monkeypatch.setattr(deploy, "_push", lambda t, b, ok: pushes.append((t, ok)))
    monkeypatch.setattr(deploy.subprocess, "Popen",
                        lambda *a, **k: popens.append(a))
    monkeypatch.setattr(deploy, "task_registered", lambda: True)
    monkeypatch.setattr(deploy.time, "sleep", lambda s: None)
    return {"tmp": tmp_path, "stamp": stamp, "pushes": pushes,
            "popens": popens, "runs": runs}


def _commits(monkeypatch, *ages_s, now=None):
    now = now or time.time()
    monkeypatch.setattr(watchdog, "_git_commits_since",
                        lambda ts: [(now - a, f"commit {a}") for a in ages_s])


class TestPreflight:
    """The build reads the working tree and stops the service BEFORE it
    builds, so these gates are what keep a deploy from being an outage."""

    def _git_status(self, monkeypatch, porcelain):
        real = deploy.subprocess.run

        def fake(cmd, *a, **k):
            if cmd[:2] == ["git", "status"]:
                class R:
                    stdout = porcelain
                    returncode = 0
                return R()
            return real(cmd, *a, **k)
        monkeypatch.setattr(deploy.subprocess, "run", fake)

    def test_uncommitted_app_code_refuses(self, env, monkeypatch):
        self._git_status(monkeypatch, " M phx/board_live/lib/x.ex\n")
        assert "uncommitted" in deploy.preflight()

    def test_a_failing_mix_test_refuses(self, env, monkeypatch):
        self._git_status(monkeypatch, "")
        monkeypatch.setattr(deploy, "_run", lambda cmd, extra=None, **k: (
            (False, "1 failure") if extra == {"MIX_ENV": "test"} else (True, "")))
        assert deploy.preflight().startswith("mix test failed")

    def test_a_prod_compile_error_refuses(self, env, monkeypatch):
        self._git_status(monkeypatch, "")
        monkeypatch.setattr(deploy, "_run", lambda cmd, extra=None, **k: (
            (False, "error") if extra == {"MIX_ENV": "prod"} else (True, "")))
        assert "prod mix compile failed" in deploy.preflight()

    def test_no_task_says_how_to_register_it(self, env, monkeypatch):
        monkeypatch.setattr(deploy, "task_registered", lambda: False)
        assert "register_deploy_task.ps1" in deploy.preflight()

    def test_clean_and_green_may_deploy(self, env, monkeypatch):
        self._git_status(monkeypatch, "")
        monkeypatch.setattr(deploy, "_run", lambda *a, **k: (True, ""))
        assert deploy.preflight() is None


class TestMaybeStart:
    """The pulse's half, every five minutes: cheap, detached, never raises."""

    def test_current_build_starts_nothing(self, env, monkeypatch):
        _commits(monkeypatch)
        assert deploy.maybe_start() == "deployed build is current"
        assert not env["popens"]

    def test_a_fresh_commit_waits_for_the_quiet_period(self, env, monkeypatch):
        _commits(monkeypatch, 60)
        assert "quiet" in deploy.maybe_start()
        assert not env["popens"]

    def test_quiet_commits_start_a_detached_deploy(self, env, monkeypatch):
        _commits(monkeypatch, deploy.QUIET_S + 60, 2 * deploy.QUIET_S)
        assert deploy.maybe_start().startswith("auto-deploy started")
        (argv,), = env["popens"]
        assert argv[-2:] == ["run.deploy", "--if-stale"]

    def test_a_deploy_in_flight_is_not_doubled(self, env, monkeypatch):
        _commits(monkeypatch, deploy.QUIET_S + 60)
        deploy.LOCK.write_text("1")
        assert deploy.maybe_start() == "deploy in progress"
        assert not env["popens"]

    def test_a_blocked_commit_is_not_retried_every_pulse(self, env, monkeypatch):
        now = time.time()
        _commits(monkeypatch, deploy.QUIET_S + 60, now=now)
        newest = now - deploy.QUIET_S - 60
        deploy.BLOCKED.write_text(json.dumps({"newest": newest,
                                              "ts": time.time()}))
        assert "blocked" in deploy.maybe_start(now=now)
        assert not env["popens"]

    def test_an_exception_is_a_line_not_a_crash(self, env, monkeypatch):
        def boom():
            raise OSError("disk")
        monkeypatch.setattr(deploy, "pending", boom)
        assert deploy.maybe_start().startswith("auto-deploy check failed")


class TestDeploying:
    def test_a_stale_lock_is_a_dead_deploy(self, env):
        deploy.LOCK.write_text("1")
        old = time.time() - deploy.LOCK_MAX_S - 5
        os.utime(deploy.LOCK, (old, old))
        assert deploy.deploying() is False

    def test_no_lock_no_deploy(self, env):
        assert deploy.deploying() is False

    def test_the_pulse_does_not_page_a_restart_as_an_outage(self, env,
                                                            monkeypatch):
        from run import pulse
        deploy.LOCK.write_text("1")
        called = []
        monkeypatch.setattr(watchdog, "check_live_feeds",
                            lambda: called.append(1) or {"issue": "x"})
        monkeypatch.setattr(watchdog, "check_poller", lambda: None)
        monkeypatch.setattr(watchdog, "check_watchdog_ran", lambda: None)
        monkeypatch.setattr("sys.argv", ["pulse", "--dry-run"])
        pulse.main()
        assert not called


class TestDeploy:
    @pytest.fixture
    def track(self, monkeypatch):
        from shared import runlog
        rec = {}

        class Run:
            def metric(self, k, v): rec[k] = v
            def fail(self, why): rec["failed"] = why
            def decline(self, why): rec["declined"] = why

        class Track:
            def __init__(self, job): rec["job"] = job
            def __enter__(self): return Run()
            def __exit__(self, *a): return False
        monkeypatch.setattr(runlog, "track", Track)
        return rec

    def _task(self, monkeypatch, result, rebuild=True):
        """Fake `schtasks /run`: write the task's result file as it would."""
        def fake_run(cmd, *a, **k):
            class R:
                returncode = 0
                stderr = ""
            if rebuild:
                # A real build lands minutes after deploy()'s t0. utime(None)
                # can read as BEFORE t0 on NTFS (100ns mtime truncation),
                # which failed ~1 suite in 5 and rejected three agent runs.
                built = time.time() + 1
                os.utime(watchdog.RELEASE_STAMP, (built, built))
            deploy.RESULT.write_text(json.dumps(
                {"started": time.time(), "ended": time.time(), **result}))
            return R()
        monkeypatch.setattr(deploy.subprocess, "run", fake_run)

    def test_a_refused_preflight_declines_and_says_why(self, env, monkeypatch,
                                                       track):
        _commits(monkeypatch, 4000)
        monkeypatch.setattr(deploy, "preflight", lambda: "mix test failed:\nx")
        assert deploy.deploy() == 1
        assert track["declined"] == "mix test failed:"
        assert env["pushes"] == [("Deploy blocked: board_live", False)]
        assert json.loads(deploy.BLOCKED.read_text())["why"].startswith("mix")

    def test_a_good_deploy_is_verified_and_pushed(self, env, monkeypatch, track):
        _commits(monkeypatch, 4000)
        monkeypatch.setattr(deploy, "preflight", lambda: None)
        monkeypatch.setattr(deploy, "_health", lambda: {
            "status": "ok", "sports_streaming": 6})
        self._task(monkeypatch, {"exit": 0})
        assert deploy.deploy() == 0
        assert "failed" not in track
        assert env["pushes"] == [("Deployed board_live", True)]
        assert not deploy.LOCK.exists()

    def test_a_failed_script_is_a_failed_run(self, env, monkeypatch, track):
        _commits(monkeypatch, 4000)
        monkeypatch.setattr(deploy, "preflight", lambda: None)
        self._task(monkeypatch, {"exit": 1, "error": "mix release failed"})
        assert deploy.deploy() == 1
        assert "mix release failed" in track["failed"]
        assert env["pushes"] == [("Deploy FAILED: board_live", False)]
        assert not deploy.LOCK.exists()

    def test_nothing_built_is_not_a_success(self, env, monkeypatch, track):
        _commits(monkeypatch, 4000)
        monkeypatch.setattr(deploy, "preflight", lambda: None)
        os.utime(watchdog.RELEASE_STAMP, (1.0, 1.0))
        self._task(monkeypatch, {"exit": 0}, rebuild=False)
        assert deploy.deploy() == 1
        assert "nothing was built" in track["failed"]

    def test_unhealthy_after_restart_is_a_failure(self, env, monkeypatch, track):
        _commits(monkeypatch, 4000)
        monkeypatch.setattr(deploy, "preflight", lambda: None)
        monkeypatch.setattr(deploy, "_health", lambda: None)
        monkeypatch.setattr(deploy, "HEALTH_WAIT_S", 0)
        self._task(monkeypatch, {"exit": 0})
        assert deploy.deploy() == 1
        assert "/api/health" in track["failed"]
