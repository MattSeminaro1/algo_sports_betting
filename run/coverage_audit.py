"""Close the gap between the PrizePicks board and ParlayAPI, daily and alone.

    python -m run.coverage_audit              # audit, patch, test, push, notify
    python -m run.coverage_audit --dry-run    # gather evidence and print it
    python -m run.coverage_audit --no-apply   # write the evidence packet only

Runs at 8AM CT as a scheduled task. NOTHING ELSE NEEDS TO BE RUNNING -- no
daemon, no UI, no bridge. It gathers evidence, calls Claude to decide the
mapping, gates the result on the test suite, commits, pushes, and sends the
COMMIT ID to the operator's phone. It pushes only when the checkout is main,
and the notification says where the commit actually is (`push_main`).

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
import re
import subprocess
import sys
from pathlib import Path

from agents import registry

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
# Markets carried by at least this many CONSENSUS books reach the packet whatever
# their volume -- see _packet_markets() for the measurement that forced this.
MIN_DEVIG_BOOKS = 2
# How many markets the volume ranking contributes on its own.
TOP_BY_VOLUME = 80
# Market families that quote ONE SIDE ONLY, so no amount of book coverage makes
# them devigable and prompt rule 2 rejects every one of them on sight. They are
# excluded from the book rule only -- a heavily traded one still appears in the
# volume ranks, so the agent sees that it exists and rejects it knowingly rather
# than being told it is absent.
#
# Measured 2026-10-01 over the sports in that morning's packet: the book rule
# admits 116 rows without this filter and 18 with it, so 98 of the 116 were
# milestone ladders ("250+ passing yards"), most-yards props and anytime markets
# -- rows whose only effect would be to make the agent restate rule 2 line by
# line.
#
# DELIBERATELY NARROW, and `longest_` is the reason. A longest-completion line is
# a real over/under on a number and belongs here; it was one of the five markets
# the old volume cut hid, so a pattern that swallowed it would have re-created
# the bug this constant exists to fix. When in doubt leave a family out: a market
# wrongly admitted costs the agent one line of reading, and one wrongly excluded
# is invisible.
ONE_SIDED_MARKETS = re.compile(
    r"_milestones_|_or_more|to_have_most|anytime|_first_|first_scorer"
    r"|_to_score|_to_record|yes_no")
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
    """Unmapped board stats per league, with row counts.

    AN ADJUDICATED "NO" IS NOT A GAP, and conflating the two is what made this
    job look busy and achieve nothing. A league's `stat_map` holds two different
    things: a stat that is ABSENT has never been looked at, and a stat PRESENT
    and mapped to None has been looked at and deliberately rejected -- Anytime
    TDs is a yes/no market with no line, Rush Attempts is NFL-only and CFB
    rejects it, period lines would price a quarter against a full game.
    `map_stat_for` returns None for both, so both landed in `gaps` and were
    handed to the agent every morning as open work.

    Measured 2026-10-11: of 57,847 board rows, 7,954 across 79 stats were
    already adjudicated and still being presented as gaps. That is what the
    twelve "[auto] coverage audit: 42.6% -> 42.6%" commits were doing -- 184 to
    485 lines a run of re-argued rejections and their tests, landing real
    documentation and zero mappings, because the stats on offer had all been
    decided already. The headline percentage was accurate and useless: it could
    not move, and nothing said why.

    So the three states are counted separately. `gaps` keeps ONLY the genuinely
    unexamined stats, which is the list worth an agent's morning; `adjudicated`
    carries the rest so the number is still visible rather than quietly dropped.
    """
    from batch_pickem.league_markets import LEAGUES, map_stat_for
    from shared import db

    rows = db.connect().execute(
        "SELECT league, stat, COUNT(*) n FROM board "
        "WHERE league IS NOT NULL GROUP BY league, stat").fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        lg = (r["league"] or "").upper()
        e = out.setdefault(lg, {"mapped": 0, "unmapped": 0, "adjudicated": 0,
                                "gaps": [], "adjudicated_stats": []})
        try:
            m = map_stat_for(lg, r["stat"])
        except Exception:                       # noqa: BLE001
            m = None
        if m:
            e["mapped"] += r["n"]
            continue

        e["unmapped"] += r["n"]
        # PRESENT-AND-None is the adjudication. `.get()` cannot tell it from
        # absent, which is the whole bug, so membership is the test.
        stat_map = (LEAGUES.get(lg) or {}).get("stat_map") or {}
        if (r["stat"] or "").strip().lower() in stat_map:
            e["adjudicated"] += r["n"]
            e["adjudicated_stats"].append({"stat": r["stat"], "rows": r["n"]})
        else:
            e["gaps"].append({"stat": r["stat"], "rows": r["n"]})

    for e in out.values():
        e["gaps"].sort(key=lambda g: -g["rows"])
        e["adjudicated_stats"].sort(key=lambda g: -g["rows"])
        e["total"] = e["mapped"] + e["unmapped"]
        e["coverage"] = round(e["mapped"] / e["total"], 4) if e["total"] else 0.0
        # Against what is actually reachable. The whole-board figure counts
        # rows nobody will ever map and so understates the work by design.
        reachable = e["total"] - e["adjudicated"]
        e["coverage_of_mappable"] = (round(e["mapped"] / reachable, 4)
                                     if reachable else 0.0)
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


def _market_row(m: dict, canon: str | None) -> dict:
    """One market as the packet presents it.

    Separate from gather() so that _packet_markets() and the tests consume rows
    built by the SAME code that the live packet is built from. The two functions
    agree on the "consensus_books" key, and if that agreement is ever broken the
    quiet failure is that every thinly-traded market disappears from the packet
    again -- the bug this file was just fixed for, re-entered through a rename.
    A test can only catch that by building a real row.
    """
    from shared.feeds.parlayapi import CONSENSUS_BOOKS

    raw = m.get("key")
    books = m.get("bookmakers") or []
    return {
        "use_this_key": canon or raw,
        "feed_key": raw,
        "normalises_to": canon,
        "label": m.get("label"),
        "bookmakers": books,
        # Precomputed because it decides whether a market can be devigged at all,
        # and because leaving the agent to filter CONSENSUS_BOOKS by hand is a
        # place to get it wrong: an exchange price is already no-vig, and
        # prizepicks/underdog are the thing being priced, not a reference for it.
        "consensus_books": [b for b in books if b in CONSENSUS_BOOKS],
        "snapshots": m.get("total_snapshots"),
    }


def _packet_markets(markets: list[dict]) -> list[dict]:
    """The markets the agent is shown, and why the cut is NOT volume alone.

    Until 2026-10-01 this was `sorted(by snapshots)[:80]`, described in a comment
    as "the markets a book actually quotes often". That ordering was correct and
    the reasoning behind it was not: snapshot volume says how heavily a market is
    traded, and the question this job asks is whether a market can be DEVIGGED,
    which needs two consensus books quoting both sides. Those two properties are
    unrelated, so a volume threshold silently hid the mappable long tail.

    The agent found this itself (efcceba) by re-fetching the full listings after
    noticing that five markets it had reported the previous day had vanished from
    the packet. Measured on the 2026-10-01 listings, with an 80-market volume cut
    whose floor was 1,505 snapshots:

        league   markets   2+ consensus books   of those, HIDDEN by the cut
        NFL          981                  144                           102
        NHL          434                   42                            11
        MLB          228                   35                             9

    player_tackles_assists is the shape of the problem: 4 consensus books on both
    sides, perfectly devigable on the only criterion that matters here, and 47
    snapshots -- 32x below the floor. Worse than merely hiding it, membership
    tracked each morning's volume, so the same market appeared and disappeared
    across days and an absence read off the packet was not an absence at all. The
    agent's own prior-day note that NFL field goals were "down to two books" was
    an artefact of exactly this.

    So volume still contributes its top ranks -- they are genuinely the markets
    worth looking at first -- and anything with MIN_DEVIG_BOOKS consensus books
    is appended regardless of where it placed, excluding the ONE_SIDED_MARKETS
    families that no book count can make devigable. Over the sports in the
    2026-10-01 packet that adds 18 rows to the 679 the volume ranks contribute
    (116 without the one-sided filter), and it recovers four of the five markets
    the agent named -- the fifth, player_field_goals_made, was inside the volume
    ranks that morning, which is itself the instability being fixed -- along with
    player_passing_tds on 9 consensus books and batter_doubles on 8.

    A thinly booked market is still rejected, but now by the agent on the
    evidence rather than by this function before the agent ever sees it.
    """
    by_volume = sorted(markets, key=lambda m: -(m.get("snapshots") or 0))
    keep = by_volume[:TOP_BY_VOLUME]
    kept = {id(m) for m in keep}
    # Still volume-ordered, so the agent reads the heavily traded ones first.
    return keep + [m for m in by_volume[TOP_BY_VOLUME:]
                   if id(m) not in kept
                   and len(m.get("consensus_books") or []) >= MIN_DEVIG_BOOKS
                   and not ONE_SIDED_MARKETS.search(m.get("use_this_key") or "")]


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
        # Rows nobody will ever map, kept out of the denominator a run is
        # judged by. 7,954 of 57,847 on 2026-10-11.
        "board_adjudicated_rows": sum(e["adjudicated"] for e in cov.values()),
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
            # ALREADY DECIDED, SHOWN SO IT IS NOT RE-ARGUED. These used to be
            # mixed into `unmapped_stats`, so the agent spent its morning
            # re-adjudicating Anytime TDs and the rejections it had written
            # itself the week before -- see board_gaps(). Named and separated,
            # with the row counts, so the reasoning is still available for a
            # genuine reversal without being offered as open work.
            "already_adjudicated": e["adjudicated_stats"][:20],
            "coverage_of_mappable": e["coverage_of_mappable"],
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
                markets.append(_market_row(m, canon))
            entry["candidate_sports"].append({
                "sport_key": key,
                "market_count": len(mk),
                "markets": _packet_markets(markets),
            })
        packet["leagues"].append(entry)
    return packet


# --------------------------------------------------------------- decide

PROMPT = """\
You are the daily coverage audit for a PrizePicks pricing pipeline, running
unattended. Your change will be committed (and pushed, when the checkout is
main) without human review, though the operator is notified and can revert.

GOAL: price as much of the PrizePicks board as possible. Today about 46% of
scraped rows map to a sportsbook market; the rest either cannot be priced or
has not been mapped yet. Shrink the second pile without ever growing the first.

The evidence packet is at data/coverage_evidence.json. It contains, per
PrizePicks league: the unmapped stats with board row counts, the candidate
ParlayAPI sport keys, and for each sport the available market keys with the
bookmakers carrying them, which of those are consensus books, and a snapshot
volume.

HOW THE MARKET LIST IS CUT, because it decides what you can and cannot
conclude. You get the top 80 markets by snapshot volume, PLUS every market
carried by 2 or more consensus books at any volume. Volume and mappability are
unrelated -- NFL player_tackles_assists had 4 consensus books on 47 snapshots
-- so the volume ranking alone used to hide about 100 devigable NFL markets a
day, and an earlier run of this job recorded five false absences off it. The
listings are free, so if you need to assert that a market does NOT exist,
re-fetch the full list for that sport rather than inferring absence from this
packet; a market below both cuts is thin, not missing.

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
5. Prefer markets carried by several bookmakers, and count the
   "consensus_books" list, not "bookmakers". A market only Pinnacle quotes is
   thin; one that bet365, DraftKings and Fanatics all carry is real. novig is
   an exchange whose price is already no-vig, and prizepicks/underdog are the
   thing being priced rather than a reference for it, so all three appear in
   "bookmakers" and none of them counts toward a consensus.
6. If a stat has no honest match, map it to None with a brief comment saying
   why. That is a useful result, not a failure.
7. Never map a period, season or in-play league (names ending 1H, 1Q, SZN,
   LIVE). Books quote the full game, so those are different events.
8. If a league genuinely has nothing usable, add it to NO_BOOK_REFERENCE with
   the reason instead of forcing a mapping.
9. EVERY NEW NO_BOOK_REFERENCE KEY ALSO NEEDS A ONE-LINE EDIT TO EACH DATED
   TEST THAT COUNTS THAT DICT, in the same patch. Those tests read
   `len(set(NO_BOOK_REFERENCE) - {...}) == N`: add your key to the SUBTRACTION
   SET, never to N. A test named for a date is a test about what that day did,
   and raising its count rewrites it into a test about what the pile holds
   today. Grep `set(NO_BOOK_REFERENCE) - {` to find them; there are two.
   Skipping this is how two of this job's nine runs in the fortnight to
   2026-10-06 were reverted -- 2026-09-27 added NASCAR, F1 and BOXING and
   tripped three of them, and 2026-10-05 added WNBA SERIES and tripped two.

Add a test to tests/test_league_coverage.py for every stat you map. The full
suite runs before anything is committed and a failure discards your work.
@TEST_DISCIPLINE@

Write a short summary of what you changed and why to data/coverage_summary.txt
-- one line per decision, including the ones you rejected. That file is what
gets sent to the operator's phone.
"""

# This job builds its own prompt and never sees agents.registry.HOUSE_RULES, so
# the test rule is substituted in rather than restated here. It was THIS agent
# that committed the prose-grep assertions the rule cites, on 2026-10-01.
#
# A plain replace, not % or .format(): the prompt above contains a literal "46%"
# and quotes "use_this_key", so both of those would need escaping and an
# unescaped one would raise at import time.
_TEST_DISCIPLINE_SLOT = "@TEST_DISCIPLINE@"
assert _TEST_DISCIPLINE_SLOT in PROMPT
PROMPT = PROMPT.replace(_TEST_DISCIPLINE_SLOT,
                        "\n" + registry.TEST_DISCIPLINE)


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
    return coverage_snapshot()["pct"]


def _snapshot_of(packet: dict) -> dict:
    """The same three numbers, read off an evidence packet already in hand."""
    tot = packet.get("board_total_rows") or 0
    mp = packet.get("board_mapped_rows") or 0
    adj = packet.get("board_adjudicated_rows") or 0
    reachable = tot - adj
    return {"pct": mp / tot if tot else 0.0,
            "pct_of_mappable": mp / reachable if reachable else 0.0,
            "mapped_rows": mp, "total_rows": tot, "adjudicated_rows": adj}


def coverage_snapshot() -> dict:
    """Coverage three ways, because one of them cannot show this job working.

    MAPPED ROWS IS THE NUMBER A RUN MOVES. The headline percentage divides by
    the whole board, 61% of which sits in leagues LEAGUES does not configure at
    all (SOCCER alone is 20,548 rows), so a run that maps a 926-row NFL stat
    shifts it by 1.6 points while three small ones shift it by less than the one
    decimal place the commit message prints. Twelve consecutive commits reported
    "X% -> X%" and nobody could tell whether that meant careful work or none.

    So the commit message and the notification now lead with the ROW DELTA,
    which is integer, attributable and cannot round to invisible, and keep both
    percentages beside it for context.
    """
    cov = board_gaps()
    tot = sum(e["total"] for e in cov.values())
    mp = sum(e["mapped"] for e in cov.values())
    adj = sum(e["adjudicated"] for e in cov.values())
    reachable = tot - adj
    return {"pct": mp / tot if tot else 0.0,
            "pct_of_mappable": mp / reachable if reachable else 0.0,
            "mapped_rows": mp, "total_rows": tot, "adjudicated_rows": adj}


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
    # FROM THE PACKET, NOT A SECOND QUERY. The packet is the snapshot the agent
    # was shown, so judging the run against anything else compares its work to
    # a board it never saw -- and re-reading here would also make this function
    # need a `board` table that every test of the gates below stubs out.
    snap_before = _snapshot_of(packet)
    before = snap_before["pct"]
    if rec:
        rec.update(board_rows=packet["board_total_rows"],
                   mapped_before=round(before, 4),
                   mapped_rows_before=snap_before["mapped_rows"])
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

    # THE REASON TRAVELS WITH THE EXIT, because the run log is where this is
    # read from and `SystemExit(1)` tells it nothing. Both of this function's
    # refusals used to raise a bare 1, so 2026-09-27 (the agent's change failed
    # the test gate and was reverted) and 2026-10-02 (a human had uncommitted
    # work at 8AM) are the SAME STRING -- "SystemExit: 1" -- in v_runs, and the
    # watchdog counted them as one recurring fault when they share no cause and
    # only one of them is even a fault. A non-integer SystemExit still exits 1,
    # so the scheduler and run_coverage_audit.cmd's `exit /b %RC%` see no
    # change; only the recorded error gets better.
    #
    # AND IT IS RECORDED `declined`, NOT `failed`. Naming the reason fixed what
    # a human reads and not what the machine counts: 2026-10-02 and 2026-10-04
    # were both this refusal, both correct, and together they tripped
    # watchdog.check_job_failures ("coverage_audit failed 2x in 3 days") and
    # spent an unattended SRE run looking for a bug in a guard that was working.
    # This job cannot commit on a dirty tree and MUST NOT -- the guard does not
    # move. What moves is the word: see shared/runlog.py::Run.decline, and
    # watchdog.check_jobs_declined for the alarm that still fires if this
    # becomes the every-morning answer.
    dirty_paths = git("status", "--porcelain").stdout.strip()
    if dirty_paths:
        # WHAT was dirty, which neither the log nor the run log recorded before.
        # The next person to see this has to decide whether it was their own
        # uncommitted work or a job writing a tracked file, and "working tree is
        # dirty" on its own cannot tell them -- the 10-02 and 10-04 logs are
        # both that one line, so both investigations started from zero.
        lines = dirty_paths.splitlines()
        shown = "; ".join(ln.strip() for ln in lines[:10])
        if len(lines) > 10:
            shown += f"; (+{len(lines) - 10} more)"
        print(f"working tree is dirty; refusing to patch on top of it: {shown}")
        why = (f"working tree is dirty; refusing to patch on top of it -- this "
               f"is the guard working, not a fault. {len(lines)} path(s): "
               f"{shown}")
        if rec:
            rec.decline(why)
        raise SystemExit(why)
    head = git("rev-parse", "HEAD").stdout.strip()

    print("\nasking Claude to decide the mappings…")
    ok, said = decide()
    # THE SAME DROPPED RETURN VALUE AS agents/runner.py::_run_writer, in the
    # other caller of ask_privileged -- fixing one and not the other is the
    # recurring shape of bugs here (see run/taskcodes.py). `ok` was assigned
    # and never read: a timeout or a session limit leaves the tree clean, so
    # this fell through to "no change made", notified as though the agent had
    # looked and found nothing, and recorded `ok`.
    #
    # BUT A TIMEOUT IS NOT A FAILURE WHEN THE WORK SURVIVED IT, and deciding
    # that here -- before looking at the tree -- is what made 2026-09-30 a
    # false failure. `Run.fail` is sticky (shared/runlog.py: `_failure` is read
    # in __exit__ and nothing clears it), so marking the run here marked it for
    # good. That run went on to pass 2,943 tests, commit a23f43f, push it and
    # exit 0, and the run log still says
    # "claude timed out after 25 min" over a commit that is on main. Raising
    # DECIDE_TIMEOUT_S to 45 min in 593e70e made the kill rarer; it did not
    # stop a killed-but-finished run from being reported as a crash.
    #
    # So the question "did the timeout cost us anything" is answered by the
    # TREE, not by the clock, and it is asked below once the tree is known.
    # The test gate is still the only thing that decides whether a dirty tree
    # may be committed -- an agent that died mid-edit leaves a tree that fails
    # tests and is reverted and recorded failed on that path, unchanged.
    dirty = bool(git("status", "--porcelain").stdout.strip())
    cut_off = "" if ok else f"the agent did not finish: {said.strip()[-200:]}"
    if not ok and not dirty:
        # Nothing to show for the wall clock: this is the real failure, and
        # the one 83efc59 added this branch for.
        if rec:
            rec.fail(said)
    elif not ok and rec:
        # Finished work, non-clean exit from the agent. Keep the fact -- it is
        # the only record that the ceiling was hit -- without claiming the run
        # produced nothing.
        rec.update(decide_incomplete=said[-200:])
    if not dirty:
        print("no change made.")
        _notify_none(said)
        return

    ok_tests, test_out = run_tests()
    if not ok_tests:
        git("reset", "--hard", head)
        git("clean", "-fd")
        print(f"tests failed; reverted.\n{test_out}")
        _notify_failed(test_out, cut_off)
        # The failing test NAMES are the root cause; `test_out` is the last 20
        # lines, which is pytest's short summary. runlog truncates to 400.
        #
        # AND `cut_off` LEADS, when the agent was the reason the gate had a
        # half-finished tree to judge. 2026-10-05 is the case: the session
        # quota ran out mid-edit, so the tree held a new NO_BOOK_REFERENCE key
        # and not the matching change to the tests that count it, the gate
        # failed on that count and reverted -- correctly -- and the only thing
        # v_runs recorded was the assertion diff. `decide_incomplete` kept the
        # real reason in `metrics`, which nothing reads. So the watchdog
        # reported "coverage_audit failed 2x in 3 days", `--example failures`
        # showed a pinned count being one over, and the SRE run it dispatched
        # was pointed at a test that was working, with the rate limit nowhere
        # on screen -- 79b4057's bug a third time, on a third path.
        #
        # LOAD-BEARING, NOT COSMETIC: agents/budget.py::recent_rate_limit
        # greps `runs.error` for "rate limited" and holds every other agent
        # off for RATE_LIMIT_QUIET_MIN so unattended runs do not finish eating
        # the quota the human needs. This path overwrote that word, so the one
        # job that burns the most model time was the one job whose throttling
        # the back-off could not see. runlog truncates `error` from the FRONT
        # (MAX_ERROR_CHARS), so the cause has to lead to survive at all.
        raise SystemExit(f"{cut_off}{'; ' if cut_off else ''}tests failed; "
                         f"reverted to {head[:7]}.\n{test_out}")

    snap_after = coverage_snapshot()
    after = snap_after["pct"]
    gained = snap_after["mapped_rows"] - snap_before["mapped_rows"]
    if rec:
        rec.update(mapped_after=round(after, 4),
                   mapped_rows_after=snap_after["mapped_rows"],
                   rows_gained=gained)
    summary_path = ROOT / "data" / "coverage_summary.txt"
    summary = (summary_path.read_text(encoding="utf-8").strip()
               if summary_path.exists() else said[-800:])

    # THE SUBJECT SAYS WHAT CHANGED, and "0 new rows mapped" is the most useful
    # thing it can say. Twelve commits in a row reported an unmoved percentage
    # while landing 184 to 485 lines each; a run that maps nothing now says so
    # in the first five words, which makes a week of them visible in
    # `git log --oneline` instead of requiring someone to diff every one.
    headline = (f"+{gained} rows mapped" if gained > 0
                else "0 new rows mapped" if gained == 0
                else f"{gained} rows mapped (COVERAGE WENT DOWN)")
    git("add", "-A")
    git("commit", "-m",
        f"[auto] coverage audit: {headline}; "
        f"{before*100:.1f}% -> {after*100:.1f}% of the board, "
        f"{snap_before['pct_of_mappable']*100:.1f}% -> "
        f"{snap_after['pct_of_mappable']*100:.1f}% of the mappable part"
        f"\n\n{summary[:3000]}\n\nDecided unattended by "
        f"run.coverage_audit. NOT REVIEWED BY A HUMAN.")
    sha = git("rev-parse", "--short", "HEAD").stdout.strip()
    pushed, where = push_main(sha)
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
        rec.update(commit=sha, pushed=pushed, files=len(files))
    print(f"committed {sha}; {where}")
    _notify_done(sha, before, after, summary, where, files)


def push_main(sha: str) -> tuple[bool, str]:
    """Push main and say where the commit ACTUALLY is.

    "push exited 0" is not "the commit is on main". The audit commits to
    whatever branch is checked out, and on 2026-10-15 that was elixir-live:
    commit 8f0a97e landed there, `git push origin main` pushed an unchanged
    main as a no-op, exited 0, and the run recorded pushed=true and told the
    phone "pushed to main" about a commit that was on neither main nor GitHub.

    The push target is deliberately NOT widened to the current branch: that
    would publish every unreviewed local commit sitting under the audit's own.
    So off main this commits and says so, and on main the claim is checked
    against origin/main rather than inferred from an exit code.
    """
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != "main":
        return False, (f"committed on {branch or 'a detached HEAD'}, NOT "
                       f"pushed (only main is pushed)")
    if git("push", "origin", "main").returncode != 0:
        return False, "COMMIT MADE BUT PUSH FAILED"
    if git("merge-base", "--is-ancestor", sha, "origin/main").returncode != 0:
        return False, f"push exited 0 but {sha} is not on origin/main"
    return True, "pushed to main"


def _notify_done(sha, before, after, summary, where, files):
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
            f"{where}\n"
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
        print(f"!! NOTIFICATION FAILED. Commit {sha} ({where}) is "
              f"unannounced."
              f"\n!! {link or 'no link'}")


def _notify_failed(test_out, cut_off=""):
    """The phone gets the same headline the run log gets.

    `cut_off` first for the same reason it leads the SystemExit: "the agent ran
    out of session quota mid-edit" and "the agent wrote a mapping the gate
    rejects" are the same notification without it, and only one of them is
    worth getting out of bed for.
    """
    from shared import notify
    lead = f"{cut_off}.\n\n" if cut_off else ""
    notify.push("Coverage audit reverted",
                f"{lead}Claude changed the mapping but the tests failed, so "
                f"nothing was committed.\n\n{test_out[-700:]}",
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
