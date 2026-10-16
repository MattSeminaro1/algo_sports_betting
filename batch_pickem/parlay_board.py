"""The PrizePicks board, read from ParlayAPI instead of scraped.

Usage:
    python -m batch_pickem.parlay_board            # fetch, store, write board_latest
    python -m batch_pickem.parlay_board --dry-run  # fetch + summarize only
    python -m batch_pickem.parlay_board --no-store # board_latest only, not board.db

run.poll_board calls fetch() / store() / live_rows() every 10 minutes; that
job, not this CLI, is what keeps the board current.

WHY THIS EXISTS. From 2026-10-13 17:00 every scrape got DataDome's "Access is
temporarily restricted" page -- a block naming this box's IP, not a captcha a
headed Chrome can clear -- and every retry is one more flagged visit from the
same IP. ParlayAPI already carries PrizePicks as a bookmaker (it is the feed
`_usable()` drops as circular), refreshed every 1-5 minutes, with the tier on
every row. Measured 2026-10-14 against the last good scrape, NFL full-game:
97% of the board's (player, stat) pairs present.

`board_source: "parlayapi"` in config.local.json makes batch_pickem.daily call
this INSTEAD of the scrape, so no request reaches PrizePicks at all. Delete the
key (or set it to "scrape") once a normal browser on this network loads
app.prizepicks.com again.

WHAT IT CANNOT CARRY, and so what a report built on it cannot say:

  * allowed_wager_types. Every row is priced +100/-100, a placeholder, so an
    over-only demon is indistinguishable from a both-sides one. Written as
    None, which is what parse.py writes when PrizePicks omits it.
  * flash_sale_line_score / is_promo. Flash lines are not in the feed.
  * PrizePicks' projection id. A stable synthetic id ("pa:<hash>") stands in,
    so nothing can join these rows to entries, Kalshi settlement or a raw
    snapshot by id.
  * player_team -- the feed has none, and home_team/away_team are blank on
    most NFL rows. FILLED from board.db (see team_lookup: board, then the
    identity tables, then a sibling league such as NBASZN), because without it
    corr_bets builds NOTHING: every bucket pairs legs by team, a blank team
    equals every other blank team, and the 2026-10-14 20:52 run turned 14
    usable legs into 0 candidate entries for exactly that reason.

WHERE IT WRITES.
  * board.db `board`, source 'parlayapi' (store()) -- what BoardLive.Board
    reloads every 5 minutes, and what materialize_graded grades. Since
    2026-10-14 (run.poll_board). Rows are graded like any other board row;
    their 'pa:' ids and NULL wager_sides mark them, and outcomestore skips one
    whenever a scrape or extension row holds the same line, so the day the
    scrape returns nothing is counted twice.
  * board.db `pp_line_history` -- every open / move / pull (shared/pplinestore).
  * board_latest.jsonl/.csv -- the LIVE UNION (live_rows(), less a standard
    line also live as goblin or demon -- NOT_TIER_CONFLICT_SQL), which daily.py,
    match.py and the free scan read.
  * data/raw/parlay_pp_board_<stamp>.json -- the raw response. Deliberately
    NOT a pp_board_* name: run.backfill replays those through parse.py, which
    expects PrizePicks' own JSON:API shape.

THE FEED IS A ROLLING, PARTIAL VIEW -- see PULL_AFTER_S. Any one pull misses
15-25% of the board, so nothing here treats one poll as the whole truth.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sqlite3
import time
from collections import Counter
from pathlib import Path

from batch_pickem.league_markets import LEAGUES
from shared import db
from shared.feeds.parlayapi import ParlayClient
from shared.names import name_key

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
BOOK = "prizepicks"

# ParlayAPI sport_key -> the league name PrizePicks uses on its own board.
# The seven priced leagues come from LEAGUES so the two cannot disagree; the
# rest are named the way the 2026-10-12 raw snapshot names them, which is what
# corr_providers looks rows up by (TENNIS, Dota2, LoL, CS2).
#
# A FIXED LIST, not discovered. ParlayAPI lists 346 sport keys; asking each
# one's free /props/markets whether prizepicks quotes it took over five
# minutes, longer than the scrape it replaces. Each key here costs 3 credits
# per run whether or not it has rows. `--discover` still does the full sweep.
SPORT_TO_LEAGUE: dict[str, str] = {
    **{cfg["sport_key"]: name for name, cfg in LEAGUES.items()},
    "basketball_ncaab": "CBB",
    "mma_mixed_martial_arts": "UFC",
    "boxing_boxing": "BOXING",
    "tennis": "TENNIS",
    "golf_pga_championship": "PGA",
    "motorsports_nascar": "NASCAR",
    "cricket_ipl": "CRICKET",
    "esports_cs2": "CS2",
    "esports_lol": "LoL",
    "esports_dota_2": "Dota2",
    "esports_valorant": "VAL",
    "esports_cod": "COD",
    "soccer_epl": "EPL",
    "soccer_spain_la_liga": "La Liga",
    "soccer_uefa_champs_league": "UCL",
    "soccer_usa_mls": "MLS",
}
DEFAULT_SPORTS = list(SPORT_TO_LEAGUE)

# ParlayAPI `period` -> the suffix PrizePicks puts on a split league
# (NFL1H, NFL1Q, WNBA1Q, NHL1P). FULL is the bare league.
PERIOD_SUFFIX = {"FULL": "", "1H": "1H", "2H": "2H", "Q1": "1Q", "P1": "1P"}


def _league(sport_key: str, period: str | None) -> str:
    base = SPORT_TO_LEAGUE.get(sport_key, sport_key)
    period = period or "FULL"
    # Esports map splits (MAP1, MAPS1_2) are NOT separate leagues on
    # PrizePicks: the scraped board files them under CS2 / LoL with the split
    # in the stat name ("MAPS 1-2 Kills"), and the feed's `market` already
    # carries that name.
    if period.startswith("MAP"):
        return base
    return base + PERIOD_SUFFIX.get(period, period)


_ID_FIELDS = ("canonical_event_id", "player", "market_key", "period",
              "odds_type")


def _ladder_key(r: dict) -> tuple:
    return tuple(str(r.get(k)) for k in _ID_FIELDS)


def _synthetic_id(r: dict, with_line: bool | None = None) -> str:
    """A stable stand-in for PrizePicks' projection id.

    STANDARD LINES ARE KEYED WITHOUT THE LINE, so a move from 24.5 to 26.5 is
    the same projection changing -- one series in pp_line_history and
    line_moves -- rather than one retired and another born. Measured
    2026-10-14: 11 of 2,156 standard (event, player, market, period) keys
    carried two lines at once; fetch() passes with_line=True for those.

    Demon and goblin keep the line: 1,362 of 5,146 demon keys held several
    rungs at once, and a ladder rung is its own bet.
    """
    if with_line is None:
        with_line = (r.get("odds_type") or "standard").lower() != "standard"
    key = "|".join(_ladder_key(r) + ((str(r.get("line")),) if with_line else ()))
    return "pa:" + hashlib.sha1(key.encode()).hexdigest()[:16]


def _base_league(league: str) -> str:
    """NFL1H -> NFL: a player's team does not change with the period."""
    for suffix in sorted(set(PERIOD_SUFFIX.values()) - {""}, key=len,
                         reverse=True):
        if league.endswith(suffix) and len(league) > len(suffix):
            return league[: -len(suffix)]
    return league


def team_lookup(db_path: Path | None = None) -> dict[tuple[str, str], str]:
    """(base league, name_key) -> PrizePicks team code, from board.db.

    Two sources, best first:
      1. `board.team` -- PrizePicks' OWN code from the last scrape or
         extension capture (JVST, CLE). Exact, but pruned to ~36h by the
         scrape and so only as current as the last good one.
      2. `players` -> `teams.abbr_key` -- the identity tables, never pruned
         (23,500 players on 2026-10-14). Lowercased by identity.py, so
         uppercased back here; corr_bets only ever compares teams to each
         other, so the case just has to be consistent.
      3. the same player under a SIBLING league -- one whose name starts
         with this one's (NBASZN, NBAP for NBA) -- only where the key has no
         team from 1 or 2 and every sibling agrees. On 2026-10-15 the `NBA`
         players rows for Chet Holmgren and V. Wembanyama had no team while
         NBASZN and NBAP both named OKC and SAS: 39 NBA board rows teamless,
         and every other teamless single-player row (CFB, NFL, NHL) had no
         sibling to fill it. A disagreement leaves None: NBAP is last
         season's playoffs, so a traded player's sibling teams can differ.
    A player in none keeps None, and corr_bets treats that leg as teamless.
    """
    db_path = db_path or db.DB_PATH
    out: dict[tuple[str, str], str] = {}
    if not db_path.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            sibling: dict[tuple[str, str], set[str]] = {}
            for league, name, abbr in con.execute(
                    "SELECT p.league, p.name, t.abbr_key FROM players p "
                    "JOIN teams t ON t.team_id = p.team_id "
                    "WHERE t.abbr_key IS NOT NULL AND t.abbr_key != ''"):
                out[(_base_league(league), name_key(name))] = abbr.upper()
                sibling.setdefault((league, name_key(name)), set()).add(
                    abbr.upper())
            bases = {lg for lg, _ in sibling} | {
                _base_league(lg) for (lg,) in con.execute(
                    "SELECT DISTINCT league FROM players")}
            fill: dict[tuple[str, str], set[str]] = {}
            for (league, key), abbrs in sibling.items():
                for base in bases:
                    if league != base and league.startswith(base) \
                            and _base_league(league) != base:
                        fill.setdefault((base, key), set()).update(abbrs)
            # board last, so PrizePicks' own code wins where both exist
            for league, player, team in con.execute(
                    "SELECT league, player, team FROM board "
                    "WHERE team IS NOT NULL AND team != '' ORDER BY updated"):
                out[(_base_league(league), name_key(player))] = team.upper()
            for k, abbrs in fill.items():
                if k not in out and len(abbrs) == 1:
                    out[k] = next(iter(abbrs))
        finally:
            con.close()
    except sqlite3.Error as e:
        print(f"  team lookup unavailable ({e}); legs will be teamless")
    return out


def to_board_row(r: dict, teams: dict | None = None,
                 with_line: bool | None = None) -> dict:
    """One ParlayAPI prizepicks row, in parse.normalize_page's schema."""
    tier = (r.get("odds_type") or "standard").lower()
    league = _league(r.get("sport_key", ""), r.get("period"))
    team = (teams or {}).get(
        (_base_league(league), name_key(r.get("player") or "")))
    home, away = r.get("home_team") or "", r.get("away_team") or ""
    return {
        "projection_id": _synthetic_id(r, with_line),
        "league": league,
        # The feed's `market` is PrizePicks' own label up to case ("Anytime
        # Tds" for "Anytime TDs"); map_stat_for() lowercases before lookup.
        "stat_type": r.get("market"),
        "stat_display_name": r.get("market"),
        "line_score": r.get("line"),
        "flash_sale_line_score": None,
        "odds_type": tier,
        "allowed_wager_types": None,
        "is_promo": False,
        "description": f"{away}/{home}" if home and away else None,
        "start_time": r.get("commence_time"),
        "board_time": None,
        "status": "pre_game",
        "projection_type": "Single Stat",
        "updated_at": r.get("last_update"),
        "rank": None,
        "game_id": r.get("canonical_event_id"),
        "player_display_name": r.get("player"),
        "player_team": team,
        "player_team_name": None,
        "player_position": None,
        "player_combo": "+" in (r.get("player") or ""),
        "tier": tier,
        "is_discounted": False,
        "source": "parlayapi",
    }


def sports_with_prizepicks(client: ParlayClient) -> list[str]:
    """Sport keys whose free /props/markets listing names prizepicks."""
    data, _ = client._get("/sports")
    out = []
    for s in data if isinstance(data, list) else []:
        if s.get("active") is False:
            continue
        try:
            markets = client.prop_markets(s["key"])
        except RuntimeError:
            continue
        if any(BOOK in (m.get("bookmakers") or []) for m in markets):
            out.append(s["key"])
    return out


def fetch(client: ParlayClient | None = None,
          sports: list[str] | None = None) -> tuple[list[dict], dict]:
    """(board rows, raw responses by sport). 3 credits per sport."""
    client = client or ParlayClient()
    sports = sports or DEFAULT_SPORTS
    raw: dict[str, list[dict]] = {}
    rows: list[dict] = []
    now = time.time()
    teams = team_lookup()
    for sk in sports:
        try:
            got = client.props(sk, BOOK)
        except RuntimeError as e:
            print(f"  {sk}: {e}")
            continue
        raw[sk] = got
        live = []
        for r in got:
            if r.get("bookmaker") != BOOK or r.get("line") is None:
                continue
            # A started game is not on the PrizePicks board; the feed keeps it.
            ct = r.get("commence_time")
            if ct and _ts(ct) is not None and _ts(ct) < now:
                continue
            live.append(r)
        per_key = Counter(_ladder_key(r) for r in live)
        for r in live:
            rows.append(to_board_row(
                r, teams, True if per_key[_ladder_key(r)] > 1 else None))
        print(f"  {sk}: {len(got)} rows, {len(live)} upcoming")
    print(f"  credits remaining: {client.quota}")
    return rows, raw


def _ts(iso: str) -> float | None:
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def save(rows: list[dict], raw: dict | None) -> None:
    """board_latest.jsonl/.csv, and the raw response when `raw` is given.

    run.poll_board passes raw only on its hourly poll: a snapshot every ten
    minutes is ~1 GB a day uncompressed for a feed whose changes are already
    in pp_line_history.
    """
    from batch_pickem.match import write_lines_atomic

    if raw is not None:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        raw_dir = DATA_DIR / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_path = raw_dir / f"parlay_pp_board_{stamp}.json"
        raw_path.write_text(json.dumps({"fetched_at": time.time(),
                                        "responses": raw}), encoding="utf-8")
        print(f"\nSaved raw ParlayAPI response -> {raw_path}")

    jsonl_path = DATA_DIR / "board_latest.jsonl"
    write_lines_atomic(jsonl_path, (json.dumps(row) for row in rows))
    csv_path = DATA_DIR / "board_latest.csv"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    write_lines_atomic(csv_path, buf.getvalue().splitlines())
    print(f"Saved {len(rows)} rows -> {jsonl_path} and {csv_path}")


# THE FEED IS A ROLLING, PARTIAL VIEW, so absence from one poll means nothing.
# Measured 2026-10-14 on americanfootball_nfl, four pulls a minute apart: the
# response is rebuilt in batches (5-8 distinct `last_update` stamps per pull),
# standard keys swung 740 -> 825 -> 796, and 15-25% of them were swapped out
# minute to minute with no PrizePicks change behind it. Treating "not in this
# poll" as "pulled" logged 1,733 pulls and 2,052 re-opens in three minutes.
#
# So a line is live until it has been UNSEEN for PULL_AFTER_S, and the board
# every consumer reads is the union of what was seen inside that window.
#
# TWO HOURS, NOT THIRTY MINUTES -- the first value was too short, by measurement.
# With 1800 the first 1.9h of pp_line_history logged 9,557 pulls, and 5,849 of
# them re-opened later: absent a median 50 minutes, p99 61-80, max 90. That is
# the collector refreshing parts of the feed on a roughly hourly cycle (rows up
# to ~3,500s old arrive in one response), and a 30-minute window turned every
# cycle into a fake pull + re-open. 7200 sits above the longest absence seen.
# The cost: a line PrizePicks genuinely pulls stays live up to two hours
# (leaving at kickoff is handled separately and is immediate).
PULL_AFTER_S = 7200

# Rows can be up to an hour old inside one response, so an older copy of a line
# can arrive after a newer one. A row whose feed `last_update` predates the
# moment we last saw that projection is ignored rather than written, or every
# straggler would log a move away from the current line and back.
STALE_SLACK_S = 60


def store(rows: list[dict], sports: list[str]) -> dict:
    """Load a poll into board.db as source 'parlayapi', and record what moved.

    What makes this safe to put in the table the graded archive is built from:

      * scope -- only parlayapi rows of the leagues this poll covered are
        compared, so a poll of three sports cannot "pull" the other thirteen;
      * a line is pulled only after PULL_AFTER_S unseen (see above), and it is
        marked status 'removed', NOT deleted. BoardLive.Board shows only
        pre_game/in_progress, so it leaves the live app, but materialize_graded
        still finds it after the game -- deleting it would make every line
        pulled at kickoff ungradeable;
      * a straggler older than what we already saw is dropped (STALE_SLACK_S);
      * games are linked by (team, local date) -- with several games rows
        that day narrowed to the one at the row's own start time (a moved
        kickoff leaves its old row behind), then a duplicate row for one
        kickoff resolved to the ESPN-identified one, see
        identity.game_for_team -- because the feed names no
        opponent on most rows and that is all boardstore's own linker uses;
      * outcomestore skips a parlayapi row when a scrape or extension row
        holds the same line, so the day the scrape returns nothing is counted
        twice.
    """
    import datetime as dt

    from shared import boardstore, identity, leagues, pplinestore

    now = time.time()
    polled = {SPORT_TO_LEAGUE.get(sk, sk) for sk in sports}
    con = db.connect()
    previous, seen_at = {}, {}
    for pid, line, lg, pl, sk, tier, st, upd in con.execute(
            "SELECT projection_id, line, league, player, stat_key, tier, "
            "start_time, updated FROM board WHERE source = 'parlayapi' "
            "AND COALESCE(status, '') != 'removed'"):
        if _base_league(lg or "") in polled:
            previous[pid] = {"line": line, "league": lg, "player": pl,
                             "stat_key": sk, "tier": tier, "start_time": st}
            seen_at[pid] = upd or 0

    # Rows already marked pulled, so one seen again logs as a 'return' rather
    # than a fresh 'open' -- most are the feed, not PrizePicks (pplinestore).
    removed = {pid: line for pid, line, lg in con.execute(
                   "SELECT projection_id, line, league FROM board "
                   "WHERE source = 'parlayapi' AND status = 'removed'")
               if _base_league(lg or "") in polled}

    stragglers = 0
    current = {}
    for r in rows:
        pid = r["projection_id"]
        fresh = _ts(r.get("updated_at") or "")
        if (pid in previous and fresh is not None
                and fresh < seen_at[pid] - STALE_SLACK_S
                and r.get("line_score") != previous[pid]["line"]):
            stragglers += 1
            continue
        current[pid] = r

    # Pulled = unseen this poll AND for PULL_AFTER_S before it.
    expired = {pid: prev for pid, prev in previous.items()
               if pid not in current and now - seen_at[pid] >= PULL_AFTER_S}
    changes = [c for c in pplinestore.diff(
                   {**{p: v for p, v in previous.items() if p in current},
                    **expired}, current, removed)
               # Leaving the feed AT kickoff is the game starting, not a pull.
               if not (c["event"] == "pulled"
                       and (_ts(c.get("start_time") or "") or now + 1) <= now)]
    history = pplinestore.record(changes, source="parlayapi", observed_ts=now)
    written = boardstore.upsert(list(current.values()), source="parlayapi",
                                observed_ts=now)

    with db.write_lock:
        con.executemany("UPDATE board SET status = 'removed' "
                        "WHERE projection_id = ?", [(p,) for p in expired])
        con.commit()

    unlinked = con.execute(
        "SELECT projection_id, league, team, start_time FROM board "
        "WHERE source = 'parlayapi' AND game_id IS NULL "
        "AND team IS NOT NULL AND start_time IS NOT NULL").fetchall()
    cache: dict[tuple, str | None] = {}
    links = []
    for pid, lg, team, st in unlinked:
        ts = _ts(st)
        if ts is None or leagues.is_season_league(lg):
            continue
        base = leagues.base_league(lg)
        day = dt.datetime.fromtimestamp(ts).date().isoformat()
        key = (base, team, day, st)
        if key not in cache:
            tid = identity.find_team(base, abbr=team)
            cache[key] = (identity.game_for_team(base, tid, day, start=st)
                          if tid else None)
        if cache[key]:
            links.append((cache[key], pid))
    with db.write_lock:
        con.executemany("UPDATE board SET game_id = ? WHERE projection_id = ? "
                        "AND game_id IS NULL", links)
        con.commit()
    pruned = boardstore.prune()

    moves = Counter(c["event"] for c in changes)
    print(f"board.db: {written} rows upserted (source parlayapi), "
          f"{len(expired)} pulled (unseen {PULL_AFTER_S // 60} min), "
          f"{stragglers} stale stragglers ignored, {len(links)} newly linked "
          f"to a game, {pruned} pruned")
    print(f"pp_line_history: {history} rows ({dict(moves)})")
    return {"written": written, "removed": len(expired), "linked": len(links),
            "stragglers": stragglers, "pruned": pruned,
            "opened": moves.get("open", 0), "moved": moves.get("move", 0),
            "pulled": moves.get("pulled", 0),
            "returned": moves.get("return", 0), "history_ts": now}


# A standard line the feed ALSO lists as goblin or demon is not offered as
# standard. PrizePicks shows one line under one tier, but the feed does not:
# on 2026-10-15 Shane Drohan's Hits Allowed 2.5 opened standard at 13:14,
# goblin at 15:44 and demon at 16:44, the standard copy lived on in the
# two-hour union, and the 17:00 report played it as a standard leg (as it did
# Junior Caminero's H+R+RBI 1.5, demon from 15:34). It is not just staleness:
# one 18:25 response listed Chet Holmgren Points 11.5 as standard under one
# event id and goblin under a second id for the same game, three minutes
# apart, and Gilgeous-Alexander's 3-PT 1.5 the other way round -- 91 of 4,149
# live standard lines shared their line with another tier at 18:25, and the
# feed's own timestamps cannot say which is true. A goblin pays less than the
# standard multiplier, so the line is dropped rather than guessed at.
# BoardLive.Board's load query carries this exact text (a test holds it).
NOT_TIER_CONFLICT_SQL = (
    "NOT (b.source = 'parlayapi' AND COALESCE(b.tier, 'standard') = 'standard' "
    "AND EXISTS (SELECT 1 FROM board o WHERE o.source = 'parlayapi' "
    "AND COALESCE(o.tier, 'standard') != 'standard' "
    "AND COALESCE(o.status, '') != 'removed' AND o.player_key = b.player_key "
    "AND o.stat_key = b.stat_key AND o.line = b.line AND o.league = b.league))")


def live_rows() -> list[dict]:
    """Every parlayapi board row still live (seen within PULL_AFTER_S), in
    board_latest's schema -- the union the matcher and the report should read,
    since any single poll misses 15-25% of the board -- less any standard row
    whose line is also live under another tier (NOT_TIER_CONFLICT_SQL).

    Rebuilt from board.db's columns, so fields the table does not keep come
    back as None; match_board and corr_bets read none of them.
    """
    con = db.connect()
    out = []
    for (pid, player, team, league, stat, line, tier, status, start,
         wager) in con.execute(
            "SELECT projection_id, player, team, league, stat, line, tier, "
            "status, start_time, wager_sides FROM board b "
            "WHERE source = 'parlayapi' AND COALESCE(status, '') != 'removed' "
            f"AND {NOT_TIER_CONFLICT_SQL} "
            "ORDER BY league, player"):
        out.append({
            "projection_id": pid, "league": league, "stat_type": stat,
            "stat_display_name": stat, "line_score": line,
            "flash_sale_line_score": None, "odds_type": tier,
            "allowed_wager_types": wager, "is_promo": False,
            "description": None, "start_time": start, "board_time": None,
            "status": status, "projection_type": "Single Stat",
            "updated_at": None, "rank": None, "game_id": None,
            "player_display_name": player, "player_team": team,
            "player_team_name": None, "player_position": None,
            "player_combo": "+" in (player or ""), "tier": tier,
            "is_discounted": False, "source": "parlayapi"})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sports", nargs="*", help="ParlayAPI sport keys")
    ap.add_argument("--discover", action="store_true",
                    help="sweep every sport key for prizepicks (slow, free)")
    ap.add_argument("--no-store", action="store_true",
                    help="write board_latest only, not board.db")
    args = ap.parse_args()

    print("Fetching the PrizePicks board from ParlayAPI (no PrizePicks request)")
    client = ParlayClient()
    sports = args.sports
    if args.discover:
        sports = sports_with_prizepicks(client)
        print(f"  prizepicks quoted in {len(sports)} sport keys: {sports}")
    rows, raw = fetch(client, sports)
    print(f"\nBoard summary: {len(rows)} projections")
    print("  By league:", dict(Counter(r["league"] for r in rows).most_common()))
    print("  By tier:  ", dict(Counter(r["tier"] for r in rows)))
    with_team = sum(1 for r in rows if r["player_team"])
    print(f"  With a team: {with_team}/{len(rows)} "
          f"({100 * with_team / max(1, len(rows)):.0f}%)")
    if not rows:
        print("no rows -- board_latest left untouched")
        return 1
    if not args.dry_run:
        if args.no_store:
            save(rows, raw)
        else:
            store(rows, list(raw))
            board = live_rows()
            save(board, raw)
            print(f"board_latest is the live union: {len(board)} rows "
                  f"(this poll saw {len(rows)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
