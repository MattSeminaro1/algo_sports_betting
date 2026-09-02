"""Close the gap between the PrizePicks board and ParlayAPI, daily and alone.

    python -m run.coverage_audit              # audit, patch, test, push, notify
    python -m run.coverage_audit --dry-run    # gather evidence and print it
    python -m run.coverage_audit --no-apply   # write the evidence packet only

Runs at 8AM CT as a scheduled task. NOTHING ELSE NEEDS TO BE RUNNING -- no
daemon, no UI, no bridge. It gathers evidence, calls Claude to decide the
mapping, gates the result on the test suite, commits, pushes, and tells you
what it did with a Revert button.

THE GOAL IS 100% OF THE PRIZEPICKS BOARD PRICED
-----------------------------------------------
Today ~46% of 45,865 scraped rows map to a book market. The rest is a mix of
things that genuinely cannot be priced (one-sided markets, period props) and
things nobody has mapped yet. This job's job is to keep shrinking the second
pile without ever growing the first.

WHY THE LLM DECIDES THE MAPPING
-------------------------------
Because the hard part is semantic, not mechanical. Token overlap gave
"Player Touchdowns" -> "player_alternate_total_touchdowns" a perfect 1.0 score,
and that is probably wrong: an alternate-lines market is not the same event as
a straight touchdown count. Deciding that requires knowing what "alternate",
"milestone" and "anytime" denote, which is reading comprehension.

So the split is judgement vs evidence, not LLM vs code:

  * deterministic: measure coverage, list sports and markets, find which books
    carry each market, apply the period guard, run the tests, commit, notify
  * Claude: decide whether a market actually means the same event as a stat

EVERYTHING HERE IS FREE
-----------------------
/v1/sports and /v1/sports/{key}/props/markets are not in /v1/meta/credit-costs,
which lists every billable endpoint -- so discovery costs nothing, and
/props/markets already reports which bookmakers carry each market. That removes
the 3-credit-per-probe /props call the first version of this used.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAUDE = Path.home() / ".local" / "bin" / "claude.exe"
GIT = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
EVIDENCE = ROOT / "data" / "coverage_evidence.json"

# A stat needs this many board rows before it is worth a mapping. The long tail
# of one-off props would otherwise produce a finding every morning.
MIN_ROWS = 25
# Board leagues that are period, season or in-play variants. Books quote the
# FULL GAME, so a 17.0 first-half line against a full-game market is a
# different event worth roughly double the production. This job commits code,
# so proposing one would ship it.
_PERIOD_RE = re.compile(r"(\d(?:H|Q|P)|SZN|LIVE)$")


def is_period_league(league: str) -> bool:
    return bool(_PERIOD_RE.search((league or "").upper()))


def git(*args, timeout: int = 300) -> subprocess.CompletedProcess:
    exe = str(GIT) if GIT.exists() else "git"
    return subprocess.run([exe, *args], cwd=ROOT, capture_output=True,
                          text=True, timeout=timeout)


# --------------------------------------------------------------- evidence

def board_gaps() -> dict:
    """Unmapped board stats per league, with row counts."""
    from batch_pickem.league_markets import map_stat_for
    from shared import db

    rows = db.connect().execute(
        "SELECT league, stat, COUNT(*) n FROM board "
        "WHERE league IS NOT NULL GROUP BY league, stat").fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        lg = (r["league"] or "").upper()
        e = out.setdefault(lg, {"mapped": 0, "unmapped": 0, "gaps": []})
        try:
            m = map_stat_for(lg, r["stat"])
        except Exception:                       # noqa: BLE001
            m = None
        if m:
            e["mapped"] += r["n"]
        else:
            e["unmapped"] += r["n"]
            e["gaps"].append({"stat": r["stat"], "rows": r["n"]})
    for e in out.values():
        e["gaps"].sort(key=lambda g: -g["rows"])
        e["total"] = e["mapped"] + e["unmapped"]
        e["coverage"] = round(e["mapped"] / e["total"], 4) if e["total"] else 0.0
    return out


def all_sports() -> list[dict]:
    """Every sport key the feed carries. 0 credits."""
    from shared.feeds.parlayapi import ParlayClient
    data, _ = ParlayClient()._get("/sports")
    return data if isinstance(data, list) else (data.get("data") or [])


def sport_markets(sport_key: str) -> list[dict]:
    """Market keys for one sport, with the books carrying each. 0 credits.

    Preferred over probing /props (3 credits) because it reports `bookmakers`
    per market directly, which is the fact that decides whether a mapping can
    ever be devigged.
    """
    from shared.feeds.parlayapi import ParlayClient
    data, _ = ParlayClient()._get(f"/sports/{sport_key}/props/markets")
    rows = data if isinstance(data, list) else (data.get("data") or [])
    return [r for r in rows if isinstance(r, dict)]


def candidate_sports(league: str, sports: list[dict], limit: int = 6) -> list[dict]:
    """Sport keys that might correspond to a PrizePicks league name.

    Deliberately generous. Narrowing here would hide the right answer from the
    step that can actually judge it -- "CFB" and "americanfootball_ncaaf" share
    no tokens at all, so a strict filter would have dropped the one league that
    turned out to be mappable.
    """
    lg = league.upper()
    scored = []
    for s in sports:
        key = (s.get("key") or "").lower()
        title = (s.get("title") or "").lower()
        desc = (s.get("description") or "").lower()
        hay = f"{key} {title} {desc}"
        score = max(
            difflib.SequenceMatcher(None, lg.lower(), title).ratio(),
            difflib.SequenceMatcher(None, lg.lower(), key).ratio(),
            1.0 if lg.lower() in hay.split() else 0.0,
        )
        if score > 0.35:
            scored.append({"key": s.get("key"), "title": s.get("title"),
                           "description": s.get("description"),
                           "score": round(score, 2)})
    scored.sort(key=lambda x: -x["score"])
    return scored[:limit]


def gather(max_leagues: int = 8) -> dict:
    """Everything Claude needs to decide, and nothing it has to fetch."""
    from batch_pickem.league_markets import LEAGUES, NO_BOOK_REFERENCE

    cov = board_gaps()
    sports = all_sports()
    known_bad = {k.upper() for k in NO_BOOK_REFERENCE}

    targets = []
    for lg, e in sorted(cov.items(), key=lambda x: -x[1]["unmapped"]):
        if is_period_league(lg):
            continue
        big = [g for g in e["gaps"] if g["rows"] >= MIN_ROWS]
        if not big:
            continue
        targets.append((lg, e, big))
        if len(targets) >= max_leagues:
            break

    packet = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "board_total_rows": sum(e["total"] for e in cov.values()),
        "board_mapped_rows": sum(e["mapped"] for e in cov.values()),
        "configured_leagues": {k: v["sport_key"] for k, v in LEAGUES.items()},
        "previously_rejected": NO_BOOK_REFERENCE,
        "leagues": [],
    }
    for lg, e, big in targets:
        cfg = LEAGUES.get(lg)
        entry = {
            "league": lg,
            "board_rows": e["total"],
            "coverage": e["coverage"],
            "configured_sport_key": cfg["sport_key"] if cfg else None,
            "previously_rejected": NO_BOOK_REFERENCE.get(lg)
                                   or NO_BOOK_REFERENCE.get(lg.title()),
            "unmapped_stats": big[:20],
            "candidate_sports": [],
        }
        keys = ([cfg["sport_key"]] if cfg else
                [c["key"] for c in candidate_sports(lg, sports)])
        for key in keys:
            try:
                mk = sport_markets(key)
            except Exception as exc:            # noqa: BLE001
                entry["candidate_sports"].append(
                    {"sport_key": key, "error": f"{type(exc).__name__}: {exc}"})
                continue
            entry["candidate_sports"].append({
                "sport_key": key,
                "market_count": len(mk),
                # Ordered by snapshot volume: the markets a book actually
                # quotes often, rather than every key that has ever existed.
                "markets": sorted(
                    ({"key": m.get("key"), "label": m.get("label"),
                      "bookmakers": m.get("bookmakers") or [],
                      "snapshots": m.get("total_snapshots")}
                     for m in mk),
                    key=lambda m: -(m.get("snapshots") or 0))[:80],
            })
        packet["leagues"].append(entry)
    return packet


# --------------------------------------------------------------- decide

PROMPT = """\
You are the daily coverage audit for a PrizePicks pricing pipeline, running
unattended. Your change will be committed to main and pushed without human
review, though the operator is notified and can revert.

GOAL: price as much of the PrizePicks board as possible. Today about 46% of
scraped rows map to a sportsbook market; the rest either cannot be priced or
has not been mapped yet. Shrink the second pile without ever growing the first.

The evidence packet is at data/coverage_evidence.json. It contains, per
PrizePicks league: the unmapped stats with board row counts, the candidate
ParlayAPI sport keys, and for each sport the available market keys with the
bookmakers carrying them and a snapshot volume.

Edit batch_pickem/league_markets.py ONLY. For each mapping you add:

1. A market must mean THE SAME EVENT as the stat. Name similarity is not
   enough. "Player Touchdowns" against "player_alternate_total_touchdowns"
   scores a perfect name match and is probably wrong -- an alternate-lines
   market is not a straight touchdown count.
2. It must be an over/under market that can be devigged. Anytime, milestone,
   first-scorer and yes/no markets are ONE-SIDED and useless here, however
   many rows they have.
3. Market keys differ between sports. NCAAF uses player_receiving_yards where
   the NFL uses player_reception_yds. Copy the key from the packet exactly;
   never carry one across from another league's map.
4. Prefer markets carried by several bookmakers. A market only Pinnacle quotes
   is thin; one that bet365, DraftKings and Fanatics all carry is real.
5. If a stat has no honest match, map it to None with a brief comment saying
   why. That is a useful result, not a failure.
6. Never map a period, season or in-play league (names ending 1H, 1Q, SZN,
   LIVE). Books quote the full game, so those are different events.
7. If a league genuinely has nothing usable, add it to NO_BOOK_REFERENCE with
   the reason instead of forcing a mapping.

Add a test to tests/test_league_coverage.py for every stat you map. The full
suite runs before anything is committed and a failure discards your work.

Write a short summary of what you changed and why to data/coverage_summary.txt
-- one line per decision, including the ones you rejected. That file is what
gets sent to the operator's phone.
"""


def decide(timeout_s: int = 25 * 60) -> tuple[bool, str]:
    if not CLAUDE.exists():
        return False, f"claude CLI not found at {CLAUDE}"
    try:
        p = subprocess.run(
            [str(CLAUDE), "-p", PROMPT, "--dangerously-skip-permissions"],
            cwd=ROOT, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return False, f"claude timed out after {timeout_s // 60} min"
    return p.returncode == 0, (p.stdout or p.stderr or "")[-2000:]


def run_tests() -> tuple[bool, str]:
    exe = str(ROOT / ".venv" / "Scripts" / "python.exe")
    try:
        p = subprocess.run([exe, "-m", "pytest", "tests/", "-q", "--no-header"],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
    except Exception as e:                      # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode == 5:
        return False, "no tests collected -- refusing to commit blind"
    return p.returncode == 0, "\n".join(out.splitlines()[-20:])


def coverage_now() -> float:
    cov = board_gaps()
    tot = sum(e["total"] for e in cov.values())
    mp = sum(e["mapped"] for e in cov.values())
    return mp / tot if tot else 0.0


def main() -> None:
    ap = argparse.ArgumentParser(description="daily PrizePicks coverage audit")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-apply", action="store_true",
                    help="write the evidence packet, do not call Claude")
    ap.add_argument("--wait-revert", type=float, default=20.0,
                    help="minutes to stay alive after pushing, listening for a "
                         "Revert tap. This is what makes the button work with "
                         "no daemon running; 0 disables it.")
    args = ap.parse_args()

    print("gathering evidence (0 credits: /sports and /props/markets)…")
    packet = gather()
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    before = packet["board_mapped_rows"] / max(packet["board_total_rows"], 1)
    print(f"  {packet['board_total_rows']} board rows, "
          f"{before*100:.1f}% mapped")
    for lg in packet["leagues"]:
        print(f"  {lg['league']:<10} {lg['board_rows']:>6} rows "
              f"{lg['coverage']*100:>5.1f}%  "
              f"{len(lg['unmapped_stats'])} unmapped stat(s), "
              f"{len(lg['candidate_sports'])} candidate sport(s)")
    print(f"  -> {EVIDENCE.relative_to(ROOT)}")

    if args.no_apply or args.dry_run:
        print("\n[not applying]")
        return

    if git("status", "--porcelain").stdout.strip():
        print("working tree is dirty; refusing to patch on top of it")
        raise SystemExit(1)
    head = git("rev-parse", "HEAD").stdout.strip()

    print("\nasking Claude to decide the mappings…")
    ok, said = decide()
    if not git("status", "--porcelain").stdout.strip():
        print("no change made.")
        _notify_none(said)
        return

    ok_tests, test_out = run_tests()
    if not ok_tests:
        git("reset", "--hard", head)
        git("clean", "-fd")
        print(f"tests failed; reverted.\n{test_out}")
        _notify_failed(test_out)
        raise SystemExit(1)

    after = coverage_now()
    summary_path = ROOT / "data" / "coverage_summary.txt"
    summary = (summary_path.read_text(encoding="utf-8").strip()
               if summary_path.exists() else said[-800:])

    git("add", "-A")
    git("commit", "-m",
        f"[auto] coverage audit: {before*100:.1f}% -> {after*100:.1f}% of the "
        f"board mapped\n\n{summary[:3000]}\n\nDecided unattended by "
        f"run.coverage_audit. NOT REVIEWED BY A HUMAN.")
    sha = git("rev-parse", "--short", "HEAD").stdout.strip()
    push = git("push", "origin", "main")
    print(f"committed {sha}; push {'ok' if push.returncode == 0 else 'FAILED'}")
    _notify_done(sha, before, after, summary, push.returncode == 0)
    if args.wait_revert > 0:
        await_revert(sha, minutes=args.wait_revert)


def _notify_done(sha, before, after, summary, pushed):
    from shared import notify
    notify.push(
        f"Coverage {before*100:.1f}% → {after*100:.1f}%",
        f"commit {sha}, pushed={pushed}\n\n{summary[:800]}\n\n"
        # The button only works while something is listening. The command is
        # spelled out so there is always a path that needs nothing running.
        f"To undo later:  git revert {sha}",
        tags="chart_with_upwards_trend",
        actions=[{"label": "Revert",
                  "command": notify.make_command("revert", "coverage_audit",
                                                 sha=sha)}])


def await_revert(sha: str, minutes: float = 20.0) -> bool:
    """Listen for a Revert tap for a while after pushing. Returns whether it
    reverted.

    This exists because the Revert BUTTON publishes to the ntfy command topic,
    and the only thing that normally listens there is run.agent_daemon -- the
    dependency this job was built not to have. Without this window, the
    notification would offer a button that silently did nothing whenever the
    daemon was down.

    So the job stays alive briefly and listens for its own revert. Tap within
    the window and it undoes itself with nothing else running; miss it and the
    notification still carries the literal `git revert` command, and the Ops
    page or the daemon can do it later.

    Polling rather than streaming: this is a bounded wait with a definite end,
    and a poll cannot leave a half-open connection behind when the process
    exits.

    IF THE DAEMON IS ALSO RUNNING, IT WILL USUALLY WIN. Both subscribe to the
    same topic, and a command's nonce is single-use, so whoever verifies first
    consumes it and the other sees "replay: nonce already used". That is
    harmless -- the daemon performs the same revert -- but it makes this
    function look broken when tested with the daemon up, which cost an hour
    once. Either listener reverts; you do not get two reverts, and you do not
    get none.
    """
    import time as _t

    from shared import notify

    topic = notify.command_topic()
    if not topic:
        return False
    from curl_cffi import requests as _rq

    deadline = _t.time() + minutes * 60
    since = int(_t.time())
    # ntfy re-delivers everything after `since` on every poll, and verify()
    # burns a command's single-use nonce the first time it sees it. Without
    # this set, the second poll refuses a still-valid command as a replay --
    # and a command that arrived while we were looking at a different sha
    # would be dead before it could ever match. Measured: three identical
    # "replay: nonce already used" refusals per command.
    seen_ids: set[str] = set()
    print(f"listening {minutes:.0f} min for a Revert tap "
          f"(nothing else needs to be running)…")
    while _t.time() < deadline:
        try:
            r = _rq.get(f"{notify.BASE}/{topic}/json?poll=1&since={since}",
                        timeout=30)
            for line in (r.text or "").splitlines():
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if msg.get("event") != "message":
                    continue
                mid = str(msg.get("id") or "")
                if mid and mid in seen_ids:
                    continue                    # already verified this one
                if mid:
                    seen_ids.add(mid)
                payload, why = notify.verify(
                    notify.decode_body(msg.get("message", "")))
                if payload is None:
                    print(f"  refused a command: {why}")
                    continue
                if payload.get("action") != "revert":
                    continue
                if payload.get("sha") and payload["sha"] != sha:
                    continue
                print(f"  revert requested for {sha}")
                r1 = git("revert", "--no-edit", sha)
                if r1.returncode != 0:
                    notify.push("Revert failed",
                                (r1.stderr or "")[-500:], tags="x",
                                priority="high")
                    return False
                push = git("push", "origin", "main")
                notify.push(
                    "Reverted",
                    f"{sha} undone; pushed={push.returncode == 0}",
                    tags="leftwards_arrow_with_hook")
                return True
        except Exception as e:  # noqa: BLE001 -- a failed poll must not crash
            print(f"  poll error ({type(e).__name__}); retrying")
        _t.sleep(10)
    print("  no revert requested")
    return False


def _notify_failed(test_out):
    from shared import notify
    notify.push("Coverage audit reverted",
                f"Claude changed the mapping but the tests failed, so nothing "
                f"was committed.\n\n{test_out[-700:]}",
                tags="x", priority="high")


def _notify_none(said):
    from shared import notify
    notify.push("Coverage audit: no change",
                f"Nothing new to map today.\n\n{said[-600:]}",
                tags="white_check_mark", priority="low")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
