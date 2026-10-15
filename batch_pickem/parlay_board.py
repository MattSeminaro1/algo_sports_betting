"""The PrizePicks board, read from ParlayAPI instead of scraped.

Usage:
    python -m batch_pickem.parlay_board            # fetch + write board_latest
    python -m batch_pickem.parlay_board --dry-run  # fetch + summarize only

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
    most NFL rows. FILLED from board.db (see team_lookup), because without it
    corr_bets builds NOTHING: every bucket pairs legs by team, a blank team
    equals every other blank team, and the 2026-10-14 20:52 run turned 14
    usable legs into 0 candidate entries for exactly that reason.

WHERE IT WRITES, and deliberately where it does not. board_latest.jsonl/.csv,
which is what daily.py, match.py and the free scan read; and the raw response
as data/raw/parlay_pp_board_<stamp>.json. NOT board.db, and NOT a
data/raw/pp_board_* file: backfill replays pp_board_* and the board table
feeds graded_legs, and rows with no wager_sides and synthetic ids would enter
the graded archive as a second, unsplittable population of the same lines.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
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


def _synthetic_id(r: dict) -> str:
    key = "|".join(str(r.get(k)) for k in (
        "canonical_event_id", "player", "market_key", "period", "line",
        "odds_type"))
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
    A player in neither keeps None, and corr_bets treats that leg as teamless.
    """
    db_path = db_path or db.DB_PATH
    out: dict[tuple[str, str], str] = {}
    if not db_path.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            for league, name, abbr in con.execute(
                    "SELECT p.league, p.name, t.abbr_key FROM players p "
                    "JOIN teams t ON t.team_id = p.team_id "
                    "WHERE t.abbr_key IS NOT NULL AND t.abbr_key != ''"):
                out[(_base_league(league), name_key(name))] = abbr.upper()
            # board last, so PrizePicks' own code wins where both exist
            for league, player, team in con.execute(
                    "SELECT league, player, team FROM board "
                    "WHERE team IS NOT NULL AND team != '' ORDER BY updated"):
                out[(_base_league(league), name_key(player))] = team.upper()
        finally:
            con.close()
    except sqlite3.Error as e:
        print(f"  team lookup unavailable ({e}); legs will be teamless")
    return out


def to_board_row(r: dict, teams: dict | None = None) -> dict:
    """One ParlayAPI prizepicks row, in parse.normalize_page's schema."""
    tier = (r.get("odds_type") or "standard").lower()
    league = _league(r.get("sport_key", ""), r.get("period"))
    team = (teams or {}).get(
        (_base_league(league), name_key(r.get("player") or "")))
    home, away = r.get("home_team") or "", r.get("away_team") or ""
    return {
        "projection_id": _synthetic_id(r),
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
        kept = 0
        for r in got:
            if r.get("bookmaker") != BOOK or r.get("line") is None:
                continue
            # A started game is not on the PrizePicks board; the feed keeps it.
            ct = r.get("commence_time")
            if ct and _ts(ct) is not None and _ts(ct) < now:
                continue
            rows.append(to_board_row(r, teams))
            kept += 1
        print(f"  {sk}: {len(got)} rows, {kept} upcoming")
    print(f"  credits remaining: {client.quota}")
    return rows, raw


def _ts(iso: str) -> float | None:
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def save(rows: list[dict], raw: dict) -> None:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    raw_dir = DATA_DIR / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"parlay_pp_board_{stamp}.json"
    raw_path.write_text(json.dumps({"fetched_at": time.time(),
                                    "responses": raw}), encoding="utf-8")

    jsonl_path = DATA_DIR / "board_latest.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    csv_path = DATA_DIR / "board_latest.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved raw ParlayAPI response -> {raw_path}")
    print(f"Saved {len(rows)} rows -> {jsonl_path} and {csv_path}")
    print("NOT loaded into board.db: no wager_sides, synthetic ids "
          "(see module docstring)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sports", nargs="*", help="ParlayAPI sport keys")
    ap.add_argument("--discover", action="store_true",
                    help="sweep every sport key for prizepicks (slow, free)")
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
        save(rows, raw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
