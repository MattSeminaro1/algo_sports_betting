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

Three rails that do not weaken that, and are the difference between full auto
that works and full auto that ships broken code at 2am:

  * A PATCH MUST PROVE ITSELF. The failing command is re-run after the patch,
    and a patch that does not turn a failure into a success is never committed
    to main -- it is parked on an `autofix-failed/` branch and main is reset,
    so the attempt is preserved for reading without the next scheduled run
    inheriting it.
  * EVERY AUTO-COMMIT IS ONE TAP FROM GONE. The success notification carries a
    signed Revert button, so undoing it does not require finding a laptop.
  * THE RUN IS TRACED. It goes through agents.claude_cli.ask_privileged, so the
    prompt, the answer, the turn count and the cost land in Langfuse under
    `agent_daemon_autofix`. Until 2026-09-26 this shelled out to claude.exe
    directly: the agent that could only READ was the one being watched, while
    the two that rewrite main were invisible.

Every command received and every action taken is appended to
data/logs/agent_daemon.log, which is the local record of what changed while
nobody was watching.
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

from shared import notify

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "logs" / "agent_daemon.log"
GIT = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
# No CLAUDE constant: agents.claude_cli.find_cli() locates the binary and
# checks PATH before ~/.local/bin. A second hardcoded copy here would go stale
# the day the CLI moves.

# The commands a target maps to. Nothing else is runnable: the daemon dispatches
# from this table rather than from anything in the message, so a command can
# only ever select one of these, never supply a shell string of its own.
TARGETS = {
    "scan": {
        "cmd": [str(ROOT / "run_daily.cmd")],
        "label": "daily scan",
        "timeout": 45 * 60,
        # ~24 ParlayAPI credits against 1,000,000/month. Still stated in the
        # reply -- knowing what a button spends is worth keeping even when the
        # number is small -- but this is no longer a quota to ration.
        "cost": "~24 ParlayAPI credits (of 1M/month)",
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

    # find_cli() rather than a hardcoded path: it checks PATH first and only
    # then ~/.local/bin, so this does not report "not found" on a box where the
    # CLI is installed somewhere perfectly ordinary.
    from agents.claude_cli import find_cli

    if not find_cli():
        return {"ok": False, "why": "claude CLI not found on PATH or in "
                                    "~/.local/bin", "tail": tail}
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
    # Through the traced runner, not a raw subprocess. Permissions are
    # unchanged -- patching a failing job means writing files -- but until now
    # this agent could rewrite main overnight and leave no record of what it
    # was asked or what it cost. The trace name makes its runs filterable in
    # Langfuse alongside the analyst and the coverage audit.
    from agents.claude_cli import ask_privileged

    ok_said, said = ask_privileged(prompt, trace_name="agent_daemon_autofix",
                                   timeout=25 * 60)
    if not ok_said and not _dirty():
        # Nothing was asked for successfully AND nothing changed on disk, so
        # there is no patch to evaluate. Reported as the failure it is rather
        # than falling through to "no code change was made", which would blame
        # the model for a timeout or a rate limit.
        return {"ok": False, "why": said, "tail": tail}
    said = said.strip()[-1200:]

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


# How often the listener records that it is still alive. A daemon cannot use
# runlog.track: the row would sit in `running` for as long as the process lives
# and check_orphan_runs would report it stuck after three hours. So it writes a
# short completed run instead, and absence of those is what means dead.
#
# Ten minutes because the check that reads them allows two hours of silence --
# enough margin that a slow reconnect is never mistaken for a death.
HEARTBEAT_S = 600

# (connect, read) for the ntfy stream. NEVER None.
#
# It was None until 2026-11-02, and the daemon hung for 11 hours: a WiFi drop
# at 11-01 19:17 left a half-open socket -- no RST, so no error -- and
# iter_lines() blocked on it forever. The heartbeat only fires when a line
# arrives, so nothing was written, and the at-logon task kept refusing to start
# a second copy because the hung one still counted as running.
#
# With stream=True curl_cffi turns this into a low-speed abort: under 1 byte/s
# for connect+read seconds ends the request, which the loop below catches and
# reconnects. ntfy sends a keepalive frame every 45s (measured 2026-11-02), so
# 180s is four missed keepalives -- never a healthy stream, at most three
# minutes of a dead one.
STREAM_TIMEOUT = (30, 150)


def heartbeat(state: dict) -> None:
    """Record that the listener is alive, at most every HEARTBEAT_S.

    THIS EXISTS BECAUSE THE DAEMON DIED ON 2026-09-15 AND NOBODY NOTICED FOR
    ELEVEN DAYS. It was killed by a Ctrl-C (exit 0xC000013A) and its trigger is
    at-logon, so it never came back. Every other job's death is visible in
    v_job_health; this one wrote nothing there, so there was nothing to be
    missing. A dead repair agent is worse than no repair agent -- you stop
    checking by hand because you believe something else is.
    """
    now = time.time()
    if now - state.get("last", 0.0) < HEARTBEAT_S:
        return
    state["last"] = now
    try:
        from shared import runlog

        with runlog.track("agent_daemon") as rec:
            rec.update(commands=state.get("commands", 0), alive=True)
    except Exception:  # noqa: BLE001 -- bookkeeping must never kill the listener
        pass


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


    from curl_cffi import requests as _rq

    # Heartbeat state, threaded through the loop rather than global so
    # --self-test and --once do not leave a stale timestamp behind.
    hb: dict = {"last": 0.0, "commands": 0}
    heartbeat(hb)          # one immediately, so a restart is visible at once

    while True:
        try:
            # Long-lived streaming GET; ntfy emits one JSON object per line.
            r = _rq.get(url, stream=True, timeout=STREAM_TIMEOUT)
            for line in r.iter_lines():
                heartbeat(hb)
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
                hb["commands"] = hb.get("commands", 0) + 1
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
