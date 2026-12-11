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

from batch_pickem.pushes import is_pushable
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "corr_cache"
SHRINK_K = 30

# Shared games a pair needs before its series is used in a pooled average. Was
# 12, which is a third of a WNBA season and thin enough that a pair's own
# measurement swings wildly -- acceptable when pooling many of them, and it was
# NOT being pooled.
MIN_SHARED_GAMES = 12
# Pairs a stat combination needs before its average is worth anything. Below
# this the pooled lift is 1.0x -- priced as independent, which is the honest
# answer rather than a number derived from three pairs.
MIN_POOLED_PAIRS = 8

# (league, stat_a, stat_b) -> (pooled lift, pairs averaged). Per process: the
# pooled average is over the pairs on TODAY's board, so it must not outlive the
# run that computed it.
_pooled_cache: dict[tuple, tuple[float, int]] = {}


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
    # What THIS pair measured, kept only so the gap against the pooled lift is
    # visible in the report rather than hidden. Never used to price anything --
    # see WNBAProvider._pooled_lift for the r=0.027 reason.
    measured_lift: float = 0.0
    measured_n: int = 0
    # P(value lands exactly on the line), per leg, measured from the same game
    # logs the lift comes from. Non-zero only for whole-number lines. A push
    # VOIDS the leg and re-prices the entry one rung down; pricing it as a loss
    # understates the entry, and reporting "0 pushable" when a 3-pick contains
    # `Rebounds 7` tells the operator there is no push risk when there is.
    a_push: float = 0.0
    b_push: float = 0.0

    @property
    def pushable(self) -> bool:
        return self.a_push > 0.0 or self.b_push > 0.0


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

    def _push_rate(self, series: dict, line: float, stat: str) -> float:
        """P(the stat lands EXACTLY on the line), from this player's own games.

        Zero for a half-point line, which cannot be landed on. Measured rather
        than assumed because the fallback the edge path uses (a board median)
        exists only for legs with no game log, and this provider always has one
        -- it is holding the series it computed the lift from.
        """
        if not is_pushable(line, stat) or not series:
            return 0.0
        vals = list(series.values())
        if not vals:
            return 0.0
        return round(sum(1 for v in vals if abs(v - line) < 1e-9) / len(vals), 4)

    def _pooled_lift(self, logs, rows: list[dict],
                     stat_a: str, stat_b: str) -> tuple[float, int] | None:
        """Average same-game lift for a STAT COMBINATION, pooled over every
        teammate pair on the board -- not this pair's own measurement.

        WHY POOLED, and this is the same finding batch_pickem/corr_bets.py acts
        on for MLB rather than a new opinion: measured 2026-08-26 on 4,543
        teammate pairs with 30+ shared games, split chronologically in half, the
        split-half correlation of PAIR-SPECIFIC lift is r = +0.027. A pair's
        measured lift carries essentially no information about its own future
        lift. What replicates is the average per stat combination -- rebounds
        with rebounds need not behave like points with assists.

        This provider did the opposite until 2026-09-28: it took each pair's own
        shrunk lift and then `sort(key=lift, reverse=True)`, which is not merely
        using an unreliable number but SELECTING BY IT -- the same shape as the
        ranking rule that once maximised reported edge by choosing the
        worst-quality book. Yesterday it produced a 1.66x "lift (39 games)" on
        the top play, and the archive holds 34 distinct WNBA games in total, so
        the figure could not have come from graded history at all.

        Pooling also fixes the selection: every pair sharing a stat combination
        now gets the same lift, so ranking picks the best COMBINATION -- a real,
        replicating signal -- instead of the luckiest pair.

        WHAT POOLING ACTUALLY FOUND, measured on 2026-09-28 over 2,102 teammate
        pairs on that day's board:

            mean 0.998x   median 1.000x   min 0.578x   max 1.642x
            p90  1.130x   p99    1.282x

        THERE IS NO WNBA SAME-TEAM CORRELATION. Pooled by stat combination it is
        0.984x for points/pts+rebs, 0.986x for points/pts+rebs+asts, 1.010x for
        points/rebounds, 0.957x for rebounds/rebounds -- at or slightly BELOW
        independence over 100-170 pairs each. So this provider now returns
        nothing most days, and that is the correct output rather than a failure.

        It also makes basketball sense, which is the part that should have been
        asked first: teammates share possessions and shots, so one player's big
        night partly comes AT ANOTHER'S EXPENSE. MLB is the opposite -- a team
        scoring runs lifts everyone's counting stats -- and its pooled lift is a
        genuine 1.107x-1.136x. The old code carried MLB's assumption into a
        sport where the mechanism runs backwards.

        For scale on what the old selection did: not one of those 2,102 pairs
        reached 1.66x, the lift printed on yesterday's +87% EV top play. That
        number was the extreme tail of a noise distribution, and
        `sort(key=lift, reverse=True)` existed to find it.
        """
        key = ("WNBA",) + tuple(sorted([stat_a.lower(), stat_b.lower()]))
        if key in _pooled_cache:
            return _pooled_cache[key]

        lifts: list[float] = []
        for x, y in combinations(rows, 2):
            tx, ty = x.get("player_team"), y.get("player_team")
            if not tx or tx != ty:
                continue
            if x["player_display_name"] == y["player_display_name"]:
                continue
            if sorted([(x.get("stat_type") or "").lower(),
                       (y.get("stat_type") or "").lower()]) != list(key[1:]):
                continue
            sx = self._series(logs, x["player_display_name"], x.get("stat_type", ""))
            sy = self._series(logs, y["player_display_name"], y.get("stat_type", ""))
            if not sx or not sy:
                continue
            got = shrunk_lift(sx, sy, float(x["line_score"]), "over",
                              float(y["line_score"]), "over",
                              min_shared=MIN_SHARED_GAMES)
            if got:
                lifts.append(got[0])

        if len(lifts) < MIN_POOLED_PAIRS:
            # Not enough pairs to average over. 1.0x is the honest answer: it
            # prices the stack as independent rather than inventing a lift, and
            # the caller drops anything at or below 1.02x.
            out = (1.0, len(lifts))
        else:
            out = (round(sum(lifts) / len(lifts), 3), len(lifts))
        _pooled_cache[key] = out
        return out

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
                              float(b["line_score"]), "over",
                              min_shared=MIN_SHARED_GAMES)
            if res is None:
                continue
            measured, n = res
            # THE POOLED VALUE PRICES IT; the pair's own measurement is carried
            # for display only. See _pooled_lift.
            pooled = self._pooled_lift(logs, rows, a.get("stat_type", ""),
                                       b.get("stat_type", ""))
            if pooled is None:
                continue
            lift, pooled_n = pooled
            if lift <= 1.05:
                continue      # this stat combination shows no pooled correlation
            picks.append(PairPick(
                "WNBA", "same-team", round(lift, 3), pooled_n, round(0.25 * lift, 4),
                f"OVER {a['player_display_name']} ({ta}) {a['stat_type']} {a['line_score']}",
                f"OVER {b['player_display_name']} ({tb}) {b['stat_type']} {b['line_score']}",
                ta,
                a_player=a["player_display_name"], a_stat=a.get("stat_type", ""),
                a_line=float(a["line_score"]), b_player=b["player_display_name"],
                b_stat=b.get("stat_type", ""), b_line=float(b["line_score"]),
                side="over",
                measured_lift=round(measured, 3), measured_n=n,
                a_push=self._push_rate(sa, float(a["line_score"]),
                                       a.get("stat_type", "")),
                b_push=self._push_rate(sb, float(b["line_score"]),
                                       b.get("stat_type", ""))))
        # Ranked by pooled lift, so this now selects the best STAT COMBINATION
        # rather than the luckiest pair. A tie-break on the pooled sample size
        # prefers the combination measured on more pairs.
        picks.sort(key=lambda p: (p.lift, p.n), reverse=True)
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
    sums, so lines are halved per map -- an approximation, flagged in note.

    CARRIES THE DEFECT WNBAProvider WAS FIXED FOR ON 2026-09-28, deliberately
    left in place rather than changed blind. It takes each pair's OWN shrunk
    lift and then `sort(key=lift, reverse=True)`, which selects the maximum of a
    distribution whose split-half reliability was measured at r = 0.027. For
    WNBA that turned out to be selecting pure noise: pooled, the lift is 0.998x.

    It is NOT fixed here because the mechanism genuinely differs by sport and
    this file has no esports data to measure with. In Dota2 and LoL a team that
    wins snowballs -- gold, objectives and kills accrue together -- so a real
    positive teammate correlation is plausible in a way it is not in basketball,
    where teammates substitute for each other. Pooling without being able to
    verify the result would be swapping one unverified number for another.

    What is needed is the same pooled measurement run against the OpenDota/LoL
    history: if the pooled lift is ~1.0x, this provider should return nothing
    like the WNBA one now does; if it is genuinely above 1.0x, it should price
    at the pooled value and stop ranking by the per-pair figure either way.
    Same for LoLProvider and CS2Provider.
    """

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
