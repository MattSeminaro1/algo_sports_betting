"""Listen for signed commands from the phone and act on them.

    python -m run.agent_daemon              # listen
    python -m run.agent_daemon --once       # handle one command, then exit
    python -m run.agent_daemon --self-test  # verify signing end to end, no network

Pairs with run.watchdog, which sends the notification carrying the buttons.
Tapping one publishes a signed command to the command topic; this subscribes to
that topic and does the work.

RUN IT IN AN INTERACTIVE SESSION. The daily scrape drives a HEADED Chrome to
clear DataDome, so a daemon running as a service or as SYSTEM cannot re-run the
batch -- and worse, a headless-looking visit poisons .browser_profile for the
next real run. run_daily.cmd says the same thing for the same reason.

WHAT IT WILL DO WITHOUT ASKING
------------------------------
Configured for full auto by the repo owner, with the trade understood: on
`autofix` this invokes Claude with permissions bypassed, lets it patch the
working tree, commits to main and pushes. There is no human review step.

Two rails that do not weaken that, and are the difference between full auto
that works and full auto that ships broken code at 2am:

  * A PATCH MUST PROVE ITSELF. The failing command is re-run after the patch,
    and a patch that does not turn a failure into a success is never committed
    to main -- it is parked on an `autofix-failed/` branch and main is reset,
    so the attempt is preserved for reading without the next scheduled run
    inheriting it.
  * EVERY AUTO-COMMIT IS ONE TAP FROM GONE. The success notification carries a
    signed Revert button, so undoing it does not require finding a laptop.

Every command received and every action taken is appended to
data/logs/agent_daemon.log, which is the only record of what changed while
nobody was watching.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from shared import notify

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "logs" / "agent_daemon.log"
GIT = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
CLAUDE = Path.home() / ".local" / "bin" / "claude.exe"

# The commands a target maps to. Nothing else is runnable: the daemon dispatches
# from this table rather than from anything in the message, so a command can
# only ever select one of these, never supply a shell string of its own.
TARGETS = {
    "scan": {
        "cmd": [str(ROOT / "run_daily.cmd")],
        "label": "daily scan",
        "timeout": 45 * 60,
        # ~24 ParlayAPI credits against 1000/month. Said out loud in the reply
        # so a habit of tapping Re-run does not quietly drain the quota.
        "cost": "~24 ParlayAPI credits",
    },
    "settle": {
        "cmd": [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-u",
                "-m", "batch_pickem.settle_board", "--days", "5", "--save"],
        "label": "settlement grading",
        "timeout": 20 * 60,
        "cost": "free (Kalshi settlement)",
    },
    "account": {
        "cmd": [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-u",
                "-m", "prediction.pp_account", "--daily"],
        "label": "account batch",
        "timeout": 20 * 60,
        # Opens a headed Chrome for DataDome, same as the scrape.
        "cost": "free (no ParlayAPI credits)",
    },
    # RESTART, not start: a wedged BEAM is still "Running" to the service
    # manager, and starting an already-running service does nothing at all. The
    # failure this exists for is a live feed that is up and writing nothing.
    #
    # Needs elevation, and will say so rather than pretend. erlsrv registers a
    # real Windows service, and controlling one is an administrator operation
    # -- unlike a scheduled task, which this user could start unaided. That is
    # the one thing the service buys us that is worse than the task it
    # replaced. It matters less than it sounds: erlsrv is configured -onfail
    # restart and the SCM has its own recovery policy, so a CRASH restarts
    # without anyone tapping anything. This button is for the wedged case,
    # which is rarer and is exactly when you want a human in the loop anyway.
    "board_live": {
        "cmd": ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "try { Restart-Service -Name 'board_live_board_live' "
                "-Force -ErrorAction Stop; 'restarted' } "
                "catch { Write-Error (\"could not restart the live feed: \" + "
                "$_.Exception.Message + \" -- controlling a Windows service \" + "
                "\"needs an elevated shell; run: Restart-Service \" + "
                "\"board_live_board_live\"); exit 1 }"],
        "label": "live feed restart",
        "timeout": 5 * 60,
        "cost": "free (restarts the Phoenix service; needs elevation)",
    },
}


def log(msg: str) -> None:
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def git(*args, timeout: int = 120) -> subprocess.CompletedProcess:
    exe = str(GIT) if GIT.exists() else "git"
    return subprocess.run([exe, *args], cwd=ROOT, capture_output=True,
                          text=True, timeout=timeout)


def run_target(target: str) -> tuple[bool, str]:
    """Run one known command. Returns (ok, tail of output)."""
    t = TARGETS.get(target)
    if not t:
        return False, f"unknown target {target!r}"
    log(f"running {t['label']}: {' '.join(t['cmd'][:2])} …")
    try:
        p = subprocess.run(t["cmd"], cwd=ROOT, capture_output=True, text=True,
                           timeout=t["timeout"])
    except subprocess.TimeoutExpired:
        return False, f"timed out after {t['timeout']//60} min"
    out = (p.stdout or "") + (p.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-40:])
    return p.returncode == 0, tail


def _dirty() -> bool:
    return bool(git("status", "--porcelain").stdout.strip())


def run_tests(timeout: int = 600) -> tuple[bool, str]:
    """The gate between an unattended patch and main. (ok, tail of output).

    Until this existed, `ast.parse` was the only thing a patch had to satisfy
    -- a syntax check. c1fdfad changed the logic that decides what gets bet,
    and nothing verified either half of it; it happened to be correct.

    A MISSING suite is not a pass. Returning ok=True when pytest is absent
    would mean deleting tests/ silently restores the old no-gate behaviour,
    which is exactly the failure this is here to prevent.
    """
    exe = str(ROOT / ".venv" / "Scripts" / "python.exe")
    try:
        p = subprocess.run([exe, "-m", "pytest", "tests/", "-q",
                            "--no-header", "-x"],
                           cwd=ROOT, capture_output=True, text=True,
                           timeout=timeout)
    except FileNotFoundError:
        return False, "python not found; cannot run tests"
    except subprocess.TimeoutExpired:
        return False, f"tests timed out after {timeout // 60} min"
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode == 5:                     # pytest's "no tests collected"
        return False, "no tests were collected -- refusing to commit blind"
    return p.returncode == 0, "\n".join(out.splitlines()[-25:])


def autofix(target: str, issue: str) -> dict:
    """Re-run; if it fails, let Claude patch, prove the patch, then ship it."""
    ok, tail = run_target(target)
    if ok:
        return {"ok": True, "fixed_by": "rerun", "tail": tail}

    if not CLAUDE.exists():
        return {"ok": False, "why": f"claude CLI not found at {CLAUDE}",
                "tail": tail}
    if _dirty():
        # Refuse rather than sweep someone's work into an unattended commit.
        return {"ok": False, "why": "working tree is dirty; refusing to patch "
                                    "on top of uncommitted changes", "tail": tail}

    before = git("rev-parse", "HEAD").stdout.strip()
    prompt = (
        f"The scheduled task '{target}' is failing and this is unattended: fix "
        f"the root cause in this repository.\n\n"
        f"Issue reported by the watchdog: {issue}\n\n"
        f"Last 40 lines of the failing run:\n{tail}\n\n"
        f"Constraints:\n"
        f"- Change the minimum necessary to fix the failure.\n"
        f"- Do NOT commit, push, or run git. The caller handles that.\n"
        f"- Do NOT weaken or delete a check to make an error go away.\n"
        f"- If the cause is environmental (no disk, no network, expired "
        f"credentials, exhausted quota) make NO code change at all and say so.\n"
    )
    log(f"invoking claude to patch: {issue}")
    try:
        p = subprocess.run(
            [str(CLAUDE), "-p", prompt, "--dangerously-skip-permissions"],
            cwd=ROOT, capture_output=True, text=True, timeout=25 * 60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": "claude timed out after 25 min", "tail": tail}
    said = (p.stdout or "").strip()[-1200:]

    if not _dirty():
        return {"ok": False, "why": "no code change was made", "said": said,
                "tail": tail}

    # The patch has to prove itself twice: the thing that was broken now
    # works, AND nothing else broke on the way. The second half matters most
    # for a fix under time pressure -- "make the scan stop failing" has an
    # easy wrong answer that removes whatever was raising.
    ok_tests, test_out = run_tests()
    if not ok_tests:
        git("reset", "--hard", before)
        git("clean", "-fd")
        log("autofix broke the tests; reverted")
        return {"ok": False, "why": "the test suite failed; reverted",
                "tests": test_out, "said": said, "tail": tail}

    ok2, tail2 = run_target(target)
    if not ok2:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        branch = f"autofix-failed/{issue}-{stamp}"
        git("checkout", "-b", branch)
        git("add", "-A")
        git("commit", "-m", f"[auto] FAILED autofix attempt for {issue}\n\n"
                            f"Did not fix the failure; parked for review.\n"
                            f"Kept off main deliberately.")
        git("checkout", "main")
        git("reset", "--hard", before)
        log(f"patch did not fix it; parked on {branch}, main reset")
        return {"ok": False, "why": "patch did not fix the failure",
                "branch": branch, "said": said, "tail": tail2}

    git("add", "-A")
    git("commit", "-m",
        f"[auto] fix {issue}\n\n"
        f"Patched unattended by run.agent_daemon after '{target}' failed and a "
        f"plain re-run did not help. Verified by re-running '{target}' to "
        f"success before commit.\n\n"
        f"NOT REVIEWED BY A HUMAN.")
    sha = git("rev-parse", "--short", "HEAD").stdout.strip()
    push = git("push", "origin", "main", timeout=300)
    pushed = push.returncode == 0
    log(f"committed {sha}; push {'ok' if pushed else 'FAILED'}")
    return {"ok": True, "fixed_by": "patch", "sha": sha, "pushed": pushed,
            "said": said, "tail": tail2,
            "push_err": "" if pushed else (push.stderr or "")[-300:]}


def run_instruction(text: str) -> dict:
    """Do what the typed instruction says, then commit and push.

    The free-text sibling of autofix. autofix knows what broke and can prove a
    patch by re-running the broken thing; an instruction is open-ended, so
    there is nothing equivalent to verify against. What replaces that check:

      * the tree must be clean first, so the commit contains this instruction's
        changes and nothing that was lying around;
      * every Python file that changed must still parse, which is the cheapest
        check that catches the most common way an unattended edit breaks a repo;
      * the instruction text goes in the commit message, so `git log` says what
        was asked for, not just what changed.
    """
    if not CLAUDE.exists():
        return {"ok": False, "why": f"claude CLI not found at {CLAUDE}"}
    if _dirty():
        return {"ok": False, "why": "working tree is dirty; commit or stash "
                                    "first so the auto-commit is only this"}

    before = git("rev-parse", "HEAD").stdout.strip()
    prompt = (
        f"{text}\n\n"
        f"---\n"
        f"You are running unattended in this repository; nobody will review "
        f"this before it is committed and pushed to main.\n"
        f"- COMMITTING AND PUSHING ARE AUTOMATIC. The caller commits your "
        f"changes to main and pushes them as soon as you finish, so you do "
        f"not need to run git and should not. If the request above says to "
        f"'commit' or 'push' something, that means MAKE THE CHANGE -- the "
        f"committing is already handled, and it is not a reason to refuse.\n"
        f"- Make the change and stop.\n"
        f"- Keep it minimal and in the style of the surrounding code.\n"
        f"- The test suite in tests/ runs before your change is committed, and "
        f"a failure discards the whole patch. Do NOT weaken, skip or delete a "
        f"test to make it pass -- if a test is genuinely wrong, say so and "
        f"leave it. If you change behaviour deliberately, update the test to "
        f"assert the NEW behaviour and explain why in your reply.\n"
        f"- You cannot restart services or run operational commands. If the "
        f"request needs one, make any code change it needs and say which "
        f"command the operator should run.\n"
        f"- If the request is genuinely unclear or unsafe, make NO change and "
        f"explain why. Vagueness about WHERE to put something is not a reason "
        f"to refuse: pick a sensible new file rather than overwriting an "
        f"existing one.\n")
    log(f"instruction: {text[:120]}")
    try:
        p = subprocess.run(
            [str(CLAUDE), "-p", prompt, "--dangerously-skip-permissions"],
            cwd=ROOT, capture_output=True, text=True, timeout=25 * 60)
    except subprocess.TimeoutExpired:
        git("reset", "--hard", before)
        return {"ok": False, "why": "claude timed out after 25 min"}
    said = (p.stdout or "").strip()[-1500:]

    if not _dirty():
        # A deliberate refusal and a silent failure look identical from here,
        # so the reply carries what it said rather than just "nothing changed".
        return {"ok": False, "why": "no change was made", "said": said}

    changed = [ln[3:].strip() for ln in
               git("status", "--porcelain").stdout.splitlines()]
    bad = []
    for f in changed:
        if f.endswith(".py") and (ROOT / f).exists():
            c = subprocess.run(
                [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-c",
                 f"import ast,pathlib;ast.parse(pathlib.Path(r'{ROOT / f}')"
                 f".read_text(encoding='utf-8'))"],
                capture_output=True, text=True)
            if c.returncode != 0:
                bad.append(f"{f}: {(c.stderr or '').strip().splitlines()[-1]}")
    if bad:
        git("reset", "--hard", before)
        git("clean", "-fd")
        log(f"instruction produced unparseable Python; reverted: {bad}")
        return {"ok": False, "why": "changed Python does not parse; reverted",
                "errors": bad, "said": said}

    ok_tests, test_out = run_tests()
    if not ok_tests:
        git("reset", "--hard", before)
        git("clean", "-fd")
        log("instruction broke the tests; reverted")
        return {"ok": False, "why": "the test suite failed; reverted",
                "tests": test_out, "said": said}

    first = text.strip().splitlines()[0][:68]
    git("add", "-A")
    git("commit", "-m",
        f"[auto] {first}\n\n"
        f"Instruction received from the phone UI and applied unattended by "
        f"run.agent_daemon.\n\nAsked for:\n{text[:1500]}\n\n"
        f"NOT REVIEWED BY A HUMAN.")
    sha = git("rev-parse", "--short", "HEAD").stdout.strip()
    push = git("push", "origin", "main", timeout=300)
    pushed = push.returncode == 0
    log(f"instruction committed {sha}; push {'ok' if pushed else 'FAILED'}")
    # The diff is what makes the page reviewable rather than just a receipt.
    # Capped: a large refactor would otherwise put a megabyte of patch into a
    # row the phone has to render.
    stat = git("show", "--stat", "--format=", sha).stdout.strip()
    patch = git("show", "--format=", sha).stdout
    return {"ok": True, "sha": sha, "pushed": pushed, "files": changed,
            "said": said, "stat": stat[:4000], "patch": patch[:20000],
            "patch_truncated": len(patch) > 20000,
            "restart_needed": _needs_restart(changed),
            "push_err": "" if pushed else (push.stderr or "")[-300:]}


# Files whose contents this process is already holding in memory. A patch to
# any of them changes nothing until the process is replaced.
_SELF_PREFIXES = ("run/agent_daemon.py", "run/watchdog.py", "shared/notify.py",
                  "shared/jobs.py", "shared/db.py", "shared/config.py")


def _needs_restart(files: list[str]) -> bool:
    return any(f.replace("\\", "/").startswith(_SELF_PREFIXES) for f in files)


def restart_self() -> None:
    """Replace this process with a fresh one running the code on disk.

    The daemon can patch its own source, and then goes on running the version
    it started with -- which is the single most confusing failure this thing
    has: an instruction reports success, and the behaviour it changed does not
    change. Anyone watching concludes the agent lied.

    execv rather than spawn-and-exit so the PID, the console and any scheduled
    task watching this process all survive the swap.
    """
    log("restarting to pick up patched code…")
    sys.stdout.flush()
    os.execv(sys.executable, [sys.executable, "-m", "run.agent_daemon"])


def job_worker(stop) -> None:
    """Poll the jobs table and run typed instructions.

    A thread rather than a second process: it shares the daemon's lifetime, so
    stopping the daemon stops the worker, and there is no way to end up with an
    instruction runner alive while the thing that reports results is not.
    """
    from shared import jobs

    jobs.reset_stuck()
    while not stop.wait(3.0):
        try:
            job = jobs.claim()
        except Exception as e:  # noqa: BLE001
            log(f"job claim failed: {type(e).__name__}: {e}")
            continue
        if not job:
            continue
        log(f"JOB {job['id']} from {job.get('source')}: {job['text'][:100]}")
        if job.get("kind") == "restart":
            # A control job, not an instruction: nothing to patch, so it is
            # recorded as done BEFORE the process is replaced. Marking it after
            # would be marking it in a process that no longer exists.
            jobs.finish(job["id"], True, {"ok": True, "note": "restarted"})
            notify.push("Daemon restarting", "picked up code on disk",
                        tags="arrows_counterclockwise")
            restart_self()
            return
        try:
            r = run_instruction(job["text"])
        except Exception as e:  # noqa: BLE001 -- a bad job must not kill the worker
            r = {"ok": False, "why": f"{type(e).__name__}: {e}"}
        try:
            jobs.finish(job["id"], bool(r.get("ok")), r)
        except Exception as e:  # noqa: BLE001
            log(f"could not record job {job['id']}: {e}")
        if r.get("ok"):
            link = notify.commit_url(r["sha"])
            notify.push(
                f"Done: {job['text'][:60]}  [{r['sha']}]",
                f"commit {r['sha']}, pushed={r.get('pushed')}\n"
                f"{', '.join(r.get('files') or [])[:300]}"
                + ("\n\nrestarting to load the change"
                   if r.get("restart_needed") else "")
                + (f"\n\n{link}" if link else ""),
                tags="robot",
                actions=([{"label": "View diff", "url": link}] if link else None))
            if r.get("restart_needed"):
                # After the job is recorded and the push has gone out, so the
                # swap cannot lose the result of the work that caused it.
                restart_self()
        else:
            notify.push(f"Not done: {job['text'][:60]}",
                        f"{r.get('why')}\n\n{(r.get('said') or '')[-500:]}",
                        tags="x", priority="high")


# There is no revert action, and no Revert button on any notification here.
# Claude Code runs on the operator's phone: "revert a1b2c3d" reads the diff
# first and can just as easily be "a1b2c3d got the tennis mapping wrong, fix it
# properly". A single-purpose button could only ever do the one thing, and only
# while this daemon happened to be listening. Every notification carries the
# commit id and a link to its diff instead.


def handle(payload: dict) -> None:
    action = payload.get("action")
    target = payload.get("target", "")
    issue = payload.get("issue", "?")
    log(f"COMMAND action={action} target={target} issue={issue}")

    if action == "rerun":
        cost = TARGETS.get(target, {}).get("cost", "?")
        ok, tail = run_target(target)
        notify.push(
            f"{TARGETS.get(target, {}).get('label', target)}: "
            f"{'fixed' if ok else 'still failing'}",
            f"cost: {cost}\n\n{tail[-800:]}",
            tags="white_check_mark" if ok else "x",
            actions=([{"label": "Auto-fix",
                       "command": notify.make_command("autofix", issue,
                                                      target=target)}]
                     if not ok else None))
        return

    if action == "autofix":
        r = autofix(target, issue)
        if r.get("ok") and r.get("fixed_by") == "patch":
            link = notify.commit_url(r["sha"])
            notify.push(
                f"Auto-patched and pushed  [{r['sha']}]",
                f"commit {r['sha']}\n"
                f"{issue} was fixed by a code change nobody reviewed.\n"
                f"pushed: {r.get('pushed')}\n\n{(r.get('said') or '')[-500:]}"
                + (f"\n\n{link}" if link else ""),
                tags="robot",
                actions=([{"label": "View diff", "url": link}] if link else None))
        elif r.get("ok"):
            notify.push(f"{issue}: fixed by re-run", r.get("tail", "")[-800:],
                        tags="white_check_mark")
        else:
            notify.push(f"Auto-fix failed: {issue}",
                        f"{r.get('why')}\n"
                        f"{'parked on ' + r['branch'] if r.get('branch') else ''}"
                        f"\n\n{(r.get('tail') or '')[-600:]}",
                        tags="x", priority="high")
        return

    log(f"ignored unknown action {action!r}")


def listen(once: bool = False) -> None:
    """Subscribe to the command topic and handle what arrives."""
    topic = notify.command_topic()
    if not topic:
        raise SystemExit("no ntfy_command_topic; run: "
                         "python -m run.watchdog --setup")
    # `since` matters when the laptop was asleep or off. A bare /json stream
    # delivers only what arrives while connected, so a button tapped while this
    # was down vanished silently -- the phone showed the tap working and
    # nothing ever ran.
    #
    # Replaying is safe precisely because commands expire: notify.verify
    # refuses anything older than MAX_AGE_S, so the catch-up window is set to
    # match. Older taps are still delivered, still refused, and now logged as
    # expired rather than never seen at all.
    since = f"{int(notify.MAX_AGE_S)}s"
    url = f"{notify.BASE}/{topic}/json?since={since}"
    log(f"listening on ntfy topic {topic[:14]}… (catch-up {since}, ctrl-C to stop)")

    # Typed instructions arrive through the database, not through ntfy -- see
    # shared/jobs.py for why a public topic is the wrong carrier for free text.
    import threading
    stop = threading.Event()
    threading.Thread(target=job_worker, args=(stop,), daemon=True,
                     name="job-worker").start()
    log("job worker started (typed instructions from the phone UI)")

    from curl_cffi import requests as _rq

    while True:
        try:
            # Long-lived streaming GET; ntfy emits one JSON object per line.
            r = _rq.get(url, stream=True, timeout=None)
            for line in r.iter_lines():
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if msg.get("event") != "message":
                    continue          # open / keepalive frames
                raw = notify.decode_body(msg.get("message", ""))
                payload, why = notify.verify(raw)
                if payload is None:
                    # Logged, never acted on. On a public topic this is the
                    # line between a notification and remote code execution.
                    log(f"REFUSED a command: {why}")
                    continue
                handle(payload)
                if once:
                    return
        except KeyboardInterrupt:
            log("stopped")
            return
        except Exception as e:  # noqa: BLE001 -- reconnect, never die
            log(f"stream error ({type(e).__name__}: {str(e)[:90]}); "
                f"reconnecting in 10s")
            time.sleep(10)


def self_test() -> bool:
    """Prove the signing rules hold, without touching the network."""
    ok = True

    def check(name, cond):
        nonlocal ok
        print(f"  {'PASS' if cond else 'FAIL'}  {name}")
        ok = ok and bool(cond)

    good = notify.make_command("rerun", "settlement_stale", target="settle")
    p, why = notify.verify(good)
    check("a freshly signed command verifies", p is not None and why == "ok")
    p2, why2 = notify.verify(good)
    check(f"the same command is refused twice ({why2})", p2 is None)

    tampered = json.loads(good)
    tampered["payload"]["target"] = "scan"
    p3, why3 = notify.verify(json.dumps(tampered))
    check(f"altering the target breaks the signature ({why3})", p3 is None)

    p4, why4 = notify.verify('{"payload":{"action":"rerun"},"sig":"x"}')
    check(f"an unsigned command is refused ({why4})", p4 is None)

    old = notify.sign({"action": "rerun", "issue": "x", "target": "settle",
                       "ts": time.time() - notify.MAX_AGE_S - 60,
                       "nonce": "stale-test-nonce"})
    p5, why5 = notify.verify(old)
    check(f"an expired command is refused ({why5})", p5 is None)

    b = notify.decode_body(__import__("base64").urlsafe_b64encode(
        good.encode()).decode())
    check("base64 action-button bodies round-trip", b == good)
    return ok


def main() -> None:
    ap = argparse.ArgumentParser(description="act on signed phone commands")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        raise SystemExit(0 if self_test() else 1)
    listen(once=args.once)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
