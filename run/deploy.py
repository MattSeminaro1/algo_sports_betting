"""Ship board_live: check the code, start the elevated deploy task, verify.

    python -m run.deploy               # deploy now (an agent, or you)
    python -m run.deploy --if-stale    # only if commits wait (what pulse runs)
    python -m run.deploy --dry-run     # say what would happen, start nothing

WHY THIS EXISTS. board_live is a release run as a Windows service, so a commit
to phx/board_live changes nothing live until a redeploy -- and a redeploy needs
an elevated shell, which nothing here has. On 2026-10-15 the service was the
10-07 build, 13 commits behind (Underdog and Sleeper still priced as books, the
evening's goblin fix not live), and the operator decided: let agents deploy.

HOW. deploy/register_deploy_task.ps1, run ONCE elevated, registers `algo -
deploy board_live` with highest privileges; this user may start it without a
UAC prompt. This module is the only thing meant to start it, and starts it
only when:

  * the task is registered (otherwise it says how to register it);
  * phx/board_live has no uncommitted change -- the build reads the working
    tree, so a dirty tree would ship code no commit holds, and an agent in the
    middle of a run cannot deploy its own unreviewed edit;
  * `mix test` passes and `MIX_ENV=prod mix compile` succeeds, run while the
    OLD build is still serving. board_live_service.ps1 stops the service
    BEFORE it builds (a running BEAM locks the release's files), so a build
    that fails there is an outage; failing here is not.

Then it waits for deploy/deploy_task.ps1's result file, asks /api/health,
checks the release stamp is newer than the trigger, and pushes the outcome
either way. While it runs, data/deploy.lock is held and run.pulse does not
page the live feed as down -- the restart takes ~4 minutes.

AUTOMATIC, via run.pulse every 5 minutes: once a commit to phx/board_live has
been quiet for QUIET_S (so a run of commits ships once, not per commit). A
blocked deploy (dirty tree, failing test) is pushed once per newest commit and
not retried for that commit for BLOCK_RETRY_S, so a red test does not run the
suite every five minutes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from run import watchdog

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
APP = ROOT / "phx" / "board_live"
TASK_NAME = "algo - deploy board_live"
MIX = Path(r"C:\tools\elixir\bin\mix.bat")
LOCK = DATA / "deploy.lock"
RESULT = DATA / "deploy_last.json"
BLOCKED = DATA / "deploy_blocked.json"
HEALTH_URL = "http://localhost:4000/api/health"

QUIET_S = 30 * 60          # newest commit this old before an automatic deploy
LOCK_MAX_S = 40 * 60       # a lock older than this is a dead deploy, not a live one
WAIT_S = 30 * 60           # the task's own ExecutionTimeLimit
HEALTH_WAIT_S = 180
BLOCK_RETRY_S = 6 * 3600


def pending() -> list[tuple[float, str]]:
    """Commits to the app since the running build; [] if none or unknowable."""
    stamp = watchdog.RELEASE_STAMP
    if not stamp.exists():
        return []
    try:
        return watchdog._git_commits_since(stamp.stat().st_mtime)
    except Exception:  # noqa: BLE001 -- no git, nothing to say
        return []


def deploying(now: float | None = None) -> bool:
    """Is a deploy in flight? (run.pulse stays quiet about the feed if so.)"""
    try:
        age = (now if now is not None else time.time()) - LOCK.stat().st_mtime
    except OSError:
        return False
    return age < LOCK_MAX_S


def task_registered() -> bool:
    r = subprocess.run(["schtasks", "/query", "/tn", TASK_NAME],
                       capture_output=True, text=True)
    return r.returncode == 0


def _run(cmd: list[str], env_extra: dict | None = None,
         timeout: int = 900) -> tuple[bool, str]:
    env = {**os.environ, **(env_extra or {})}
    r = subprocess.run(cmd, cwd=str(APP), capture_output=True, text=True,
                       env=env, timeout=timeout)
    tail = (r.stdout + r.stderr).strip().splitlines()[-6:]
    return r.returncode == 0, "\n".join(tail)


def preflight() -> str | None:
    """Why the deploy must not start, or None if it may."""
    if not task_registered():
        return (f"task '{TASK_NAME}' is not registered; run "
                f".\\deploy\\register_deploy_task.ps1 once, elevated")
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "phx/board_live"],
        cwd=str(ROOT), capture_output=True, text=True).stdout.strip()
    if dirty:
        return ("phx/board_live has uncommitted changes, and the build would "
                "ship them: " + "; ".join(dirty.splitlines()[:4]))
    ok, tail = _run([str(MIX), "test"], {"MIX_ENV": "test"})
    if not ok:
        return "mix test failed:\n" + tail
    ok, tail = _run([str(MIX), "compile"], {"MIX_ENV": "prod"})
    if not ok:
        return "MIX_ENV=prod mix compile failed:\n" + tail
    return None


def _health() -> dict | None:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=5) as r:
            return json.loads(r.read().decode())
    except Exception:  # noqa: BLE001 -- down is an answer
        return None


def _wait_result(t0: float) -> dict | None:
    deadline = t0 + WAIT_S
    while time.time() < deadline:
        try:
            res = json.loads(RESULT.read_text(encoding="utf-8-sig"))
            if float(res.get("started", 0)) >= t0 - 5 and res.get("ended"):
                return res
        except (OSError, ValueError):
            pass
        LOCK.touch()
        time.sleep(10)
    return None


def _verify(t0: float) -> str | None:
    """Why the new build is not healthy, or None."""
    stamp = watchdog.RELEASE_STAMP
    if not stamp.exists() or stamp.stat().st_mtime < t0:
        return "the release stamp is older than this deploy -- nothing was built"
    deadline = time.time() + HEALTH_WAIT_S
    h = None
    while time.time() < deadline:
        h = _health()
        if h and h.get("status") == "ok" and h.get("sports_streaming", 0) > 0:
            return None
        time.sleep(10)
    return f"/api/health not ok {HEALTH_WAIT_S}s after the restart: {h}"


def _push(title: str, body: str, ok: bool) -> None:
    from shared import notify
    notify.push(title, body, priority="default" if ok else "high",
                tags="rocket" if ok else "rotating_light")


def _blocked_for(newest: float) -> bool:
    try:
        b = json.loads(BLOCKED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (b.get("newest") == newest
            and time.time() - float(b.get("ts", 0)) < BLOCK_RETRY_S)


def deploy(dry_run: bool = False) -> int:
    from shared import runlog

    waiting = pending()
    newest = max(waiting)[0] if waiting else None
    with runlog.track("deploy") as run:
        run.metric("pending_commits", len(waiting))
        why = preflight()
        if why:
            print(f"not deploying: {why}")
            if not dry_run:
                BLOCKED.write_text(json.dumps({"newest": newest,
                                               "ts": time.time(), "why": why}),
                                   encoding="utf-8")
                _push("Deploy blocked: board_live",
                      f"{len(waiting)} commit(s) wait. {why}", ok=False)
            run.decline(why.splitlines()[0])
            return 1
        if dry_run:
            print(f"would start '{TASK_NAME}' for {len(waiting)} commit(s)")
            return 0
        t0 = time.time()
        LOCK.write_text(str(t0), encoding="utf-8")
        try:
            r = subprocess.run(["schtasks", "/run", "/tn", TASK_NAME],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"schtasks /run failed: {r.stderr.strip()}")
            print(f"started '{TASK_NAME}'; waiting for it (up to "
                  f"{WAIT_S // 60} min)")
            res = _wait_result(t0)
            if res is None:
                why = f"no result from the task within {WAIT_S // 60} min"
            elif res.get("exit"):
                why = f"deploy script failed: {res.get('error')}"
            else:
                why = _verify(t0)
        finally:
            LOCK.unlink(missing_ok=True)
        log = f"data/logs/deploy_{time.strftime('%Y-%m')}.log"
        if why:
            print(f"DEPLOY FAILED: {why}")
            _push("Deploy FAILED: board_live", f"{why}\nLog: {log}", ok=False)
            run.fail(why)
            return 1
        BLOCKED.unlink(missing_ok=True)
        took = (time.time() - t0) / 60
        print(f"deployed {len(waiting)} commit(s) in {took:.1f} min; healthy")
        run.metric("minutes", round(took, 1))
        _push("Deployed board_live",
              f"{len(waiting)} commit(s) live in {took:.1f} min; health ok. "
              f"Latest: {max(waiting)[1][:100] if waiting else '-'}", ok=True)
        return 0


def maybe_start(now: float | None = None) -> str:
    """The pulse's half: cheap checks, then a DETACHED `--if-stale` deploy.

    Returns what it decided, for the pulse's log line. Never raises."""
    try:
        now = now if now is not None else time.time()
        if deploying(now):
            return "deploy in progress"
        waiting = pending()
        if not waiting:
            return "deployed build is current"
        newest = max(waiting)[0]
        if now - newest < QUIET_S:
            return f"{len(waiting)} commit(s) wait; quiet for {QUIET_S // 60} min first"
        if _blocked_for(newest):
            return "deploy blocked for this commit; see the last push"
        if not task_registered():
            return "deploy task not registered"
        exe = ROOT / ".venv" / "Scripts" / "python.exe"
        subprocess.Popen(
            [str(exe) if exe.exists() else sys.executable, "-m", "run.deploy",
             "--if-stale"],
            cwd=str(ROOT), creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
        return f"auto-deploy started for {len(waiting)} commit(s)"
    except Exception as e:  # noqa: BLE001 -- the pulse must not fail over this
        return f"auto-deploy check failed: {type(e).__name__}: {e}"


def main() -> int:
    ap = argparse.ArgumentParser(description="deploy board_live")
    ap.add_argument("--if-stale", action="store_true",
                    help="do nothing unless commits wait for a deploy")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if deploying():
        print("a deploy is already in progress (data/deploy.lock)")
        return 0
    if args.if_stale and not pending():
        print("deployed build is current")
        return 0
    return deploy(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
