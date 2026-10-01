"""Close the gap between the PrizePicks board and ParlayAPI, daily and alone.

    python -m run.coverage_audit              # audit, patch, test, push, notify
    python -m run.coverage_audit --dry-run    # gather evidence and print it
    python -m run.coverage_audit --no-apply   # write the evidence packet only

Runs at 8AM CT as a scheduled task. NOTHING ELSE NEEDS TO BE RUNNING -- no
daemon, no UI, no bridge. It gathers evidence, calls Claude to decide the
mapping, gates the result on the test suite, commits, pushes, and sends the
COMMIT ID to the operator's phone.

THE COMMIT ID IS THE INTERFACE
------------------------------
There is no Revert button and nothing listening for one. Claude Code runs on
the operator's phone, so "revert c1a6d35" -- or "look at c1a6d35, the tennis
mapping is wrong, fix it properly" -- is strictly more capable than a button
that can only do one thing. An earlier version had a signed-command button, a
20-minute listener and a nonce-replay bug; all of it is gone, replaced by
putting the sha in the notification title.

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
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# No CLAUDE constant: agents.claude_cli.find_cli() locates the binary, and it
# checks PATH first before falling back to ~/.local/bin. A second hardcoded
# copy of that path here would go stale the day the CLI moves, and would fail
# as "claude CLI not found" on a box where it is perfectly well installed.
GIT = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
EVIDENCE = ROOT / "data" / "coverage_evidence.json"

# A stat needs this many board rows before it is worth a mapping. The long tail
# of one-off props would otherwise produce a finding every morning.
MIN_ROWS = 25
# Board leagues that are period, season or in-play variants. Books quote the
# FULL GAME, so a 17.0 first-half line against a full-game market is a
# different event worth roughly double the production. This job commits code,
# so proposing one would ship it.
#
# The rule lives in shared/leagues.py: this file and pickem_ui each held their
# own copy of the regex.
from shared.leagues import is_period_league  # noqa: E402,F401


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
            # THE MAPS HOLD CANONICAL KEYS, NOT FEED KEYS. The feed emits
            # `player_hits`; LEAGUE_MARKETS holds `batter_hits`;
            # normalize_market translates. Handing Claude the raw key and
            # saying "copy it exactly" would have written player_hits into a
            # map that must contain batter_hits -- a mapping that looks correct
            # and silently never matches, which is the exact failure this whole
            # job exists to avoid.
            from shared.feeds.parlayapi import normalize_market

            markets = []
            for m in mk:
                raw = m.get("key")
                try:
                    canon = normalize_market(raw, None)
                except Exception:               # noqa: BLE001
                    canon = None
                markets.append({
                    "use_this_key": canon or raw,
                    "feed_key": raw,
                    "normalises_to": canon,
                    "label": m.get("label"),
                    "bookmakers": m.get("bookmakers") or [],
                    "snapshots": m.get("total_snapshots"),
                })
            entry["candidate_sports"].append({
                "sport_key": key,
                "market_count": len(mk),
                # Ordered by snapshot volume: the markets a book actually
                # quotes often, rather than every key that has ever existed.
                "markets": sorted(markets,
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
3. USE THE "use_this_key" FIELD, never "feed_key". There are two namespaces:
   the feed emits player_hits, LEAGUE_MARKETS holds batter_hits, and
   normalize_market translates between them. A map written with the feed key
   looks correct and silently never matches anything. "use_this_key" is
   already the right one.
4. Market keys also differ between sports. NCAAF uses player_receiving_yards
   where the NFL uses player_reception_yds. Take the key from this league's
   packet; never carry one across from another league's map.
5. Prefer markets carried by several bookmakers. A market only Pinnacle quotes
   is thin; one that bet365, DraftKings and Fanatics all carry is real. The
   "bookmakers" list in the packet is that count.
6. If a stat has no honest match, map it to None with a brief comment saying
   why. That is a useful result, not a failure.
7. Never map a period, season or in-play league (names ending 1H, 1Q, SZN,
   LIVE). Books quote the full game, so those are different events.
8. If a league genuinely has nothing usable, add it to NO_BOOK_REFERENCE with
   the reason instead of forcing a mapping.

Add a test to tests/test_league_coverage.py for every stat you map. The full
suite runs before anything is committed and a failure discards your work.

Write a short summary of what you changed and why to data/coverage_summary.txt
-- one line per decision, including the ones you rejected. That file is what
gets sent to the operator's phone.
"""


# HOW LONG THE DECISION IS ALLOWED TO TAKE, and why it is not the 25 minutes
# ask_privileged defaults to.
#
# 25 minutes is the figure the rest of this repo quotes for a privileged run
# (phx .../agents.ex, run/watchdog.py, agents/runner.py). This job outgrew it.
# Its four runs in the 14 days to 2026-09-30 took 1302.9s, 1543.0s, 1608.6s and
# 1629.8s end to end, and TWO OF THE FOUR were recorded failed with
# "claude timed out after 25 min" -- the audit was being killed at the ceiling
# on half its runs.
#
# It was killed on work that was FINISHED. Read the 09-30 commit (a23f43f): the
# agent had rewritten league_markets.py and test_league_coverage.py, run the
# full suite itself ("2,943 passed, 2 skipped, 0 failures"), and written
# coverage_summary.txt. The kill landed during its wrap-up, so the run reported
# failed while its output was complete and correct -- which is the worst shape
# a false failure can take, because the next person to look reads "failed" over
# a commit that is on main.
#
# 45 minutes is ~1.7x the observed ceiling, so a merely slow run finishes. The
# scheduler's own ExecutionTimeLimit on "algo - coverage audit 8AM CT" is two
# hours, and run_tests() below adds up to 900s after this returns, so a
# genuinely hung agent still dies with room to spare rather than colliding with
# the task limit -- where it would be killed by Windows with NO run-log row at
# all instead of a traced timeout.
DECIDE_TIMEOUT_S = 45 * 60


def decide(timeout_s: int = DECIDE_TIMEOUT_S) -> tuple[bool, str]:
    """Let Claude decide the mappings, through the traced runner.

    This used to shell out to claude.exe directly, which worked and was
    invisible: the read-only analyst was the only agent in Langfuse, while the
    two that WRITE CODE AND PUSH TO MAIN -- this and agent_daemon -- left no
    trace of what they were asked, what they answered, or what they cost. The
    one that could only read was the one you could watch.

    Same permissions as before (agents.claude_cli.build_privileged_command
    still passes --dangerously-skip-permissions, because rewriting
    league_markets.py is the job). What changes is that the run is now
    recorded.
    """
    from agents.claude_cli import ask_privileged

    ok, said = ask_privileged(PROMPT, trace_name="coverage_audit",
                              timeout=timeout_s)
    return ok, said[-2000:]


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
    args = ap.parse_args()

    # A SCHEDULED JOB THAT LEAVES NO RUNLOG ROW IS INVISIBLE. This job was
    # registered in runlog.JOB_KIND but never called track(), so it was
    # declared and not wired: v_job_health listed thirteen jobs and none of the
    # three agents. That is how `agent daemon` stayed dead for eleven days with
    # nothing noticing. An unattended job that commits to main is the last one
    # that should be unobservable.
    #
    # A dry run is somebody at a keyboard, so it is not recorded -- otherwise
    # the run log says the audit ran daily when it only ever previewed.
    if args.dry_run or args.no_apply:
        return _main(args)

    from shared import runlog

    with runlog.track("coverage_audit") as rec:
        _main(args, rec)


def _main(args, rec=None) -> None:
    print("gathering evidence (0 credits: /sports and /props/markets)…")
    packet = gather()
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    before = packet["board_mapped_rows"] / max(packet["board_total_rows"], 1)
    if rec:
        rec.update(board_rows=packet["board_total_rows"],
                   mapped_before=round(before, 4))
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
    # THE SAME DROPPED RETURN VALUE AS agents/runner.py::_run_writer, in the
    # other caller of ask_privileged -- fixing one and not the other is the
    # recurring shape of bugs here (see run/taskcodes.py). `ok` was assigned
    # and never read: a timeout or a session limit leaves the tree clean, so
    # this fell through to "no change made", notified as though the agent had
    # looked and found nothing, and recorded `ok`.
    if not ok and rec:
        rec.fail(said)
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
    if rec:
        rec.update(mapped_after=round(after, 4))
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
    # Rebuild the report BEFORE notifying. The notification links to the
    # coverage page, and a page still showing the pre-change mapping is worse
    # than no link -- it invites judging the change against the state it
    # replaced.
    try:
        from run.coverage_report import build as build_report
        rep = build_report()
        (ROOT / "data" / "coverage_report.json").write_text(
            json.dumps(rep, indent=2), encoding="utf-8")
        print("coverage report rebuilt")
    except Exception as e:  # noqa: BLE001 -- a stale page must not lose the run
        print(f"could not rebuild the coverage report: {type(e).__name__}: {e}")

    files = [ln[3:].strip() for ln in
             git("show", "--stat", "--format=", "--name-only", sha)
             .stdout.splitlines() if ln.strip()]
    if rec:
        rec.update(commit=sha, pushed=push.returncode == 0, files=len(files))
    print(f"committed {sha}; push {'ok' if push.returncode == 0 else 'FAILED'}")
    _notify_done(sha, before, after, summary, push.returncode == 0, files)


def _notify_done(sha, before, after, summary, pushed, files):
    """Report the change. The COMMIT ID is the whole interface.

    There is no Revert button and no listener waiting for one. Claude Code runs
    on the operator's phone, so "revert c1a6d35" -- or "look at c1a6d35, the
    tennis mapping is wrong, fix it" -- is strictly more capable than a button
    that can only do one thing. It can read the diff, judge it, revert, or
    correct it properly.

    So the notification's job is to carry enough to decide with: the commit id
    first, what moved, which files, and the reasoning behind each call.
    """
    from shared import notify

    body = (f"commit {sha}\n"
            f"{'pushed to main' if pushed else 'COMMIT MADE BUT PUSH FAILED'}\n"
            f"{before*100:.1f}% -> {after*100:.1f}% of the board mapped\n")
    if files:
        body += f"files: {', '.join(files[:6])}\n"
    body += f"\n{summary[:1200]}"
    link = notify.commit_url(sha)
    page = notify.ui_url("/?tab=coverage")
    if page:
        body += f"\n\ncoverage page: {page}"
    if link:
        body += f"\ndiff: {link}"
    # ASCII arrow: the title becomes an HTTP header, and a "→" there raised
    # UnicodeEncodeError, which push() caught and turned into a silent no-send.
    # Coverage page first: it is where the change is judged, and the diff
    # answers the follow-up question rather than the first one.
    actions = []
    if page:
        actions.append({"label": "Coverage", "url": page})
    if link:
        actions.append({"label": "View diff", "url": link})
    ok = notify.push(f"Coverage {before*100:.1f}% -> {after*100:.1f}%  [{sha}]",
                     body, tags="chart_with_upwards_trend",
                     actions=actions or None)
    if not ok:
        # Loud, because the whole point of this job is the notification. A
        # commit landed on main and nobody was told, which is worse than the
        # job failing outright.
        print(f"!! NOTIFICATION FAILED. Commit {sha} is pushed and unannounced."
              f"\n!! {link or 'no link'}")


def _notify_failed(test_out):
    from shared import notify
    notify.push("Coverage audit reverted",
                f"Claude changed the mapping but the tests failed, so nothing "
                f"was committed.\n\n{test_out[-700:]}",
                tags="x", priority="high")


def _notify_none(said):
    from shared import notify
    page = notify.ui_url("/?tab=coverage")
    notify.push("Coverage audit: no change",
                f"Nothing new to map today.\n\n{said[-600:]}"
                + (f"\n\ncoverage page: {page}" if page else ""),
                tags="white_check_mark", priority="low",
                actions=([{"label": "Coverage", "url": page}] if page else None))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
