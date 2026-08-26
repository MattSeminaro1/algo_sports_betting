"""Per-sport correlation providers for the fair-line section of the daily job.

Each provider measures same-game correlation from that sport's free data
source and returns today's best pairs. A provider that can't get data fails
soft (empty list + note) so the daily report degrades gracefully. New sports
plug in by implementing top_pairs(); the daily job discovers them via
PROVIDERS -- a league listed there lights up automatically once its board
rows and data source both exist.

Coverage:
  MLB    -- statsapi.mlb.com game logs (in batch_pickem.mlb_stats; wrapped here)
  WNBA   -- stats.wnba.com bulk playergamelogs (one call per day)
  TENNIS -- Sackmann open CSVs; opponents in the SAME match, pooled lifts
  Dota2  -- OpenDota pro-player match logs (per-map kills)
"""

from __future__ import annotations

import csv
import io
import json
import time
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

from curl_cffi import requests

from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "corr_cache"
SHRINK_K = 30


@dataclass
class PairPick:
    league: str
    kind: str          # "same-team" | "opponents"
    lift: float
    n: int             # games/matches the lift was measured on
    joint: float       # fallback joint = 0.25 * lift (both legs assumed 50%)
    a_desc: str
    b_desc: str
    a_team: str        # team of leg A (2+ team rule for completions)
    note: str = ""
    # structured legs so the consumer can look up real devigged book probs
    # and replace the 50%-each assumption in `joint` where a match exists
    a_player: str = ""
    a_stat: str = ""
    a_line: float = 0.0
    b_player: str = ""
    b_stat: str = ""
    b_line: float = 0.0
    side: str = "over"  # providers build over/over (or opponents) stacks


def shrunk_lift(sa: dict, sb: dict, la: float, da: str, lb: float, db: str,
                min_shared: int) -> tuple[float, int] | None:
    """Joint-hit lift for two game-id-keyed series, shrunk toward 1.0."""
    shared = set(sa) & set(sb)
    n = len(shared)
    if n < min_shared:
        return None
    hit = lambda v, line, side: v > line if side == "over" else v < line
    ha = sum(1 for g in shared if hit(sa[g], la, da))
    hb = sum(1 for g in shared if hit(sb[g], lb, db))
    if ha == 0 or hb == 0:
        return None
    j = sum(1 for g in shared if hit(sa[g], la, da) and hit(sb[g], lb, db))
    indep = (ha / n) * (hb / n)
    return ((j + SHRINK_K * indep) / (n + SHRINK_K)) / indep, n


def _get_retry(url: str, attempts: int = 3, **kw):
    """requests.get with retry -- transient TLS resets happen on this box."""
    last = None
    for i in range(attempts):
        try:
            return requests.get(url, **kw)
        except Exception as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"unreachable after {attempts} tries: {url}: {last}")


def _cached_json(name: str, ttl: float, fetch) -> dict | list:
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / name
    if p.exists() and (time.time() - p.stat().st_mtime) < ttl:
        return json.loads(p.read_text(encoding="utf-8"))
    data = fetch()
    p.write_text(json.dumps(data), encoding="utf-8")
    return data


def _standard_rows(board: list[dict], league: str) -> list[dict]:
    return [r for r in board
            if r.get("league") == league
            and (r.get("tier") or "standard") == "standard"
            and r.get("line_score") is not None
            and r.get("player_display_name")]


# ---------------------------------------------------------------- WNBA

WNBA_STAT_COLS = {
    "points": ("PTS",),
    "rebounds": ("REB",),
    "assists": ("AST",),
    "3-pt made": ("FG3M",),
    "pts+rebs+asts": ("PTS", "REB", "AST"),
    "pts+rebs": ("PTS", "REB"),
    "pts+asts": ("PTS", "AST"),
    "rebs+asts": ("REB", "AST"),
    "blocked shots": ("BLK",),
    "steals": ("STL",),
    "turnovers": ("TOV",),
}


class WNBAProvider:
    league = "WNBA"

    def _logs(self) -> dict[str, dict[str, dict]]:
        """name_key -> {game_id: {col: value}} for the season."""
        def fetch():
            h = {"Referer": "https://stats.wnba.com/", "Origin": "https://stats.wnba.com"}
            r = _get_retry(
                "https://stats.wnba.com/stats/playergamelogs",
                params={"Season": "2026", "SeasonType": "Regular Season", "LeagueID": "10"},
                headers=h, impersonate="chrome", timeout=40)
            if r.status_code != 200:
                raise RuntimeError(f"stats.wnba.com {r.status_code}")
            return r.json()

        data = _cached_json("wnba_gamelogs.json", 6 * 3600, fetch)
        rs = data["resultSets"][0]
        idx = {h: i for i, h in enumerate(rs["headers"])}
        out: dict[str, dict[str, dict]] = {}
        for row in rs["rowSet"]:
            nk = name_key(row[idx["PLAYER_NAME"]])
            g = row[idx["GAME_ID"]]
            out.setdefault(nk, {})[g] = {
                c: row[idx[c]] for c in ("PTS", "REB", "AST", "FG3M", "STL", "BLK", "TOV")
            }
        return out

    def _series(self, logs, name: str, stat: str) -> dict | None:
        cols = WNBA_STAT_COLS.get(stat.strip().lower())
        games = logs.get(name_key(name))
        if not cols or not games:
            return None
        return {g: sum(v[c] for c in cols) for g, v in games.items()}

    def top_pairs(self, board: list[dict], date: str, top_n: int = 6) -> list[PairPick]:
        rows = _standard_rows(board, "WNBA")
        logs = self._logs()
        picks = []
        for a, b in combinations(rows, 2):
            ta, tb = a.get("player_team"), b.get("player_team")
            if not ta or ta != tb or a["player_display_name"] == b["player_display_name"]:
                continue
            sa = self._series(logs, a["player_display_name"], a.get("stat_type", ""))
            sb = self._series(logs, b["player_display_name"], b.get("stat_type", ""))
            if not sa or not sb:
                continue
            res = shrunk_lift(sa, sb, float(a["line_score"]), "over",
                              float(b["line_score"]), "over", min_shared=12)
            if res is None or res[0] <= 1.05:
                continue
            lift, n = res
            picks.append(PairPick(
                "WNBA", "same-team", round(lift, 3), n, round(0.25 * lift, 4),
                f"OVER {a['player_display_name']} ({ta}) {a['stat_type']} {a['line_score']}",
                f"OVER {b['player_display_name']} ({tb}) {b['stat_type']} {b['line_score']}",
                ta,
                a_player=a["player_display_name"], a_stat=a.get("stat_type", ""),
                a_line=float(a["line_score"]), b_player=b["player_display_name"],
                b_stat=b.get("stat_type", ""), b_line=float(b["line_score"]),
                side="over"))
        picks.sort(key=lambda p: p.lift, reverse=True)
        return picks[:top_n]


# ---------------------------------------------------------------- TENNIS

TENNIS_FILES = [
    ("atp", "https://raw.githubusercontent.com/JeffSackmann/tennis_atp/master/atp_matches_{y}.csv"),
    ("wta", "https://raw.githubusercontent.com/JeffSackmann/tennis_wta/master/wta_matches_{y}.csv"),
]
TENNIS_YEARS = [2026, 2025]


def _games_won(score: str, winner: bool) -> float | None:
    """Games won by winner/loser parsed from a score string like 6-4 3-6 7-5."""
    w = l = 0
    try:
        for s in score.split():
            if "-" not in s or "RET" in s or "W/O" in s:
                continue
            a, b = s.split("-")[0], s.split("-")[1].split("(")[0]
            w += int(a)
            l += int(b)
    except (ValueError, IndexError):
        return None
    return float(w if winner else l)


class TennisProvider:
    """Opponents in the same match. Individual pairs meet ~once, so lifts are
    POOLED per stat combo across every match in the dataset."""

    league = "TENNIS"
    STATS = {"aces": ("ace", "over"), "double faults": ("df", "over"),
             "total games won": ("games", "over")}

    def _matches(self) -> list[dict]:
        def fetch():
            rows = []
            for tour, tpl in TENNIS_FILES:
                for y in TENNIS_YEARS:
                    r = _get_retry(tpl.format(y=y), timeout=40)
                    if r.status_code != 200:
                        continue
                    for m in csv.DictReader(io.StringIO(r.text)):
                        rows.append({
                            "w_ace": m.get("w_ace"), "l_ace": m.get("l_ace"),
                            "w_df": m.get("w_df"), "l_df": m.get("l_df"),
                            "score": m.get("score", ""),
                        })
                    break  # newest available year per tour
            return rows
        return _cached_json("tennis_matches.json", 24 * 3600, fetch)

    def _pooled_lift(self, stat: str) -> tuple[float, int] | None:
        """Lift of BOTH opponents beating their own median for a stat."""
        matches = self._matches()
        col = {"ace": ("w_ace", "l_ace"), "df": ("w_df", "l_df")}.get(
            self.STATS[stat][0])
        vals_w, vals_l = [], []
        for m in matches:
            if col:
                try:
                    a, b = float(m[col[0]]), float(m[col[1]])
                except (TypeError, ValueError):
                    continue
            else:  # games won
                a = _games_won(m["score"], True)
                b = _games_won(m["score"], False)
                if a is None or b is None:
                    continue
            vals_w.append(a)
            vals_l.append(b)
        n = len(vals_w)
        if n < 300:
            return None
        med_w = sorted(vals_w)[n // 2]
        med_l = sorted(vals_l)[n // 2]
        pa = sum(1 for v in vals_w if v > med_w) / n
        pb = sum(1 for v in vals_l if v > med_l) / n
        joint = sum(1 for i in range(n)
                    if vals_w[i] > med_w and vals_l[i] > med_l) / n
        if pa == 0 or pb == 0:
            return None
        return joint / (pa * pb), n

    def top_pairs(self, board: list[dict], date: str, top_n: int = 6) -> list[PairPick]:
        rows = _standard_rows(board, "TENNIS")
        by_player = {r["player_display_name"]: r for r in rows}
        picks, seen = [], set()
        for r in rows:
            stat = (r.get("stat_type") or "").lower()
            if stat not in self.STATS:
                continue
            opp = r.get("description") or ""
            o = by_player.get(opp)
            if not o or (o.get("stat_type") or "").lower() != stat:
                continue
            key = frozenset([r["player_display_name"], opp])
            if key in seen:
                continue
            seen.add(key)
            pooled = self._pooled_lift(stat)
            if pooled is None or pooled[0] <= 1.05:
                continue
            lift, n = pooled
            picks.append(PairPick(
                "TENNIS", "opponents", round(lift, 3), n, round(0.25 * lift, 4),
                f"OVER {r['player_display_name']} {r['stat_type']} {r['line_score']}",
                f"OVER {opp} {o['stat_type']} {o['line_score']}",
                r["player_display_name"],
                note="pooled tour-wide lift (opponents share match length)"))
        picks.sort(key=lambda p: p.lift, reverse=True)
        return picks[:top_n]


# ---------------------------------------------------------------- Dota2

class Dota2Provider:
    """Same-team pairs on per-map kills. Board lines are 'Maps 1-2 Kills'
    sums, so lines are halved per map -- an approximation, flagged in note."""

    league = "Dota2"

    def _pro_ids(self) -> dict[str, int]:
        data = _cached_json(
            "opendota_pros.json", 24 * 3600,
            lambda: _get_retry("https://api.opendota.com/api/proPlayers",
                               timeout=40).json())
        return {name_key(p.get("name") or ""): p["account_id"]
                for p in data if p.get("name")}

    def _kills(self, account_id: int) -> dict[int, float]:
        def fetch():
            r = _get_retry(
                f"https://api.opendota.com/api/players/{account_id}/matches",
                params={"limit": 80}, timeout=40)
            if r.status_code != 200:
                raise RuntimeError(f"opendota {r.status_code}")
            time.sleep(1.05)  # free-tier rate limit
            return r.json()
        data = _cached_json(f"dota_{account_id}.json", 12 * 3600, fetch)
        return {m["match_id"]: float(m.get("kills", 0)) for m in data}

    def top_pairs(self, board: list[dict], date: str, top_n: int = 6) -> list[PairPick]:
        rows = [r for r in _standard_rows(board, "Dota2")
                if "kills" in (r.get("stat_type") or "").lower()]
        pros = self._pro_ids()
        picks = []
        for a, b in combinations(rows, 2):
            ta, tb = a.get("player_team"), b.get("player_team")
            if not ta or ta != tb or a["player_display_name"] == b["player_display_name"]:
                continue
            ia = pros.get(name_key(a["player_display_name"]))
            ib = pros.get(name_key(b["player_display_name"]))
            if not ia or not ib:
                continue
            try:
                sa, sb = self._kills(ia), self._kills(ib)
            except RuntimeError:
                continue
            res = shrunk_lift(sa, sb, float(a["line_score"]) / 2, "over",
                              float(b["line_score"]) / 2, "over", min_shared=15)
            if res is None or res[0] <= 1.05:
                continue
            lift, n = res
            picks.append(PairPick(
                "Dota2", "same-team", round(lift, 3), n, round(0.25 * lift, 4),
                f"OVER {a['player_display_name']} ({ta}) {a['stat_type']} {a['line_score']}",
                f"OVER {b['player_display_name']} ({tb}) {b['stat_type']} {b['line_score']}",
                ta, note="per-map kills at line/2 (approximates Maps 1-2 sum)"))
        picks.sort(key=lambda p: p.lift, reverse=True)
        return picks[:top_n]


# ---------------------------------------------------------------- LoL

class LoLProvider:
    """Same-team pairs on per-game kills via Leaguepedia's cargo API.

    Board lines come as 'MAP 1 Kills' (single game: line used as-is) or
    'MAPS 1-3 Kills' (Bo3 sum: line / 2.4 expected maps, approximation).
    Leaguepedia rate-limits hard: 2s between calls, 24h cache per player.
    """

    league = "LoL"
    _API = "https://lol.fandom.com/api.php"

    def __init__(self):
        # Circuit breaker: once the rate limit persists through backoff,
        # every further lookup this run fails instantly instead of each
        # pair re-stalling for minutes of retries.
        self._dead: str | None = None

    def _player_kills(self, handle: str) -> dict[str, float]:
        if self._dead:
            raise RuntimeError(self._dead)
        safe = "".join(c if c.isalnum() else "_" for c in handle)

        def fetch():
            def cargo(params: dict) -> dict:
                """Cargo call with rate-limit backoff. NEVER returns a
                rate-limited body -- raising instead keeps failures out of
                the cache (an earlier bug cached empty rate-limited results
                as real data)."""
                for attempt in range(3):
                    r = _get_retry(self._API,
                                   params={"action": "cargoquery", "format": "json",
                                           **params},
                                   impersonate="chrome", timeout=30)
                    time.sleep(2.5)
                    d = r.json()
                    if d.get("error", {}).get("code") == "ratelimited":
                        time.sleep(30 * (attempt + 1))
                        continue
                    return d
                raise RuntimeError("leaguepedia rate limit persisted")

            def query(where: str) -> list[dict]:
                d = cargo({"tables": "ScoreboardPlayers",
                           "fields": "Link,Kills,GameId",
                           "where": where, "limit": "120",
                           "order_by": "DateTime_UTC DESC"})
                return [row["title"] for row in d.get("cargoquery", [])]

            esc = handle.replace("'", "''")
            rows = query(f"Link='{esc}'")
            if not rows:
                # resolve alias -> canonical page, then retry
                d = cargo({"tables": "PlayerRedirects", "fields": "OverviewPage",
                           "where": f"AllName='{esc}'", "limit": "1"})
                hits = d.get("cargoquery", [])
                if hits:
                    page = hits[0]["title"]["OverviewPage"].replace("'", "''")
                    rows = query(f"Link='{page}'")
            return rows

        try:
            rows = _cached_json(f"lol_{safe}.json", 24 * 3600, fetch)
        except RuntimeError as e:
            self._dead = f"leaguepedia unavailable this run: {e}"
            raise RuntimeError(self._dead) from e
        out = {}
        for row in rows:
            gid, k = row.get("GameId"), row.get("Kills")
            if gid and k not in (None, ""):
                out[gid] = float(k)
        return out

    def top_pairs(self, board: list[dict], date: str, top_n: int = 6) -> list[PairPick]:
        rows = [r for r in _standard_rows(board, "LoL")
                if "kills" in (r.get("stat_type") or "").lower()
                and "combo" not in (r.get("stat_type") or "").lower()]
        picks = []
        for a, b in combinations(rows, 2):
            ta, tb = a.get("player_team"), b.get("player_team")
            if not ta or ta != tb or a["player_display_name"] == b["player_display_name"]:
                continue
            div_a = 1.0 if "map 1" in a["stat_type"].lower() else 2.4
            div_b = 1.0 if "map 1" in b["stat_type"].lower() else 2.4
            sa = self._player_kills(a["player_display_name"])
            sb = self._player_kills(b["player_display_name"])
            if not sa or not sb:
                continue
            res = shrunk_lift(sa, sb, float(a["line_score"]) / div_a, "over",
                              float(b["line_score"]) / div_b, "over", min_shared=15)
            if res is None or res[0] <= 1.05:
                continue
            lift, n = res
            picks.append(PairPick(
                "LoL", "same-team", round(lift, 3), n, round(0.25 * lift, 4),
                f"OVER {a['player_display_name']} ({ta}) {a['stat_type']} {a['line_score']}",
                f"OVER {b['player_display_name']} ({tb}) {b['stat_type']} {b['line_score']}",
                ta, note="per-game kills; Bo3 lines approximated at line/2.4"))
        picks.sort(key=lambda p: p.lift, reverse=True)
        return picks[:top_n]


# ---------------------------------------------------------------- CS2

class CS2Provider:
    """Stub: no free per-map player-kills source exists yet (HLTV blocks
    scraping; bo3.gg's public API lacks per-player game stats; Liquipedia has
    no cargo API for CS). Fails soft with this explanation so CS2 shows its
    status in the report instead of silently missing. Same 'Maps 1-2 Kills'
    format as Dota2, whose lifts run 1.4-1.7x -- worth wiring when a source
    appears."""

    league = "CS2"

    def top_pairs(self, board: list[dict], date: str, top_n: int = 6) -> list[PairPick]:
        raise RuntimeError(
            "no free CS2 per-map kills data source available "
            "(HLTV blocks, bo3.gg API lacks player game stats)")


# Providers the daily job iterates. MLB is handled by its dedicated section
# (richer: lineups + PA adjustment); add new sports here.
PROVIDERS = [WNBAProvider(), TennisProvider(), Dota2Provider(), LoLProvider(),
             CS2Provider()]
