"""Price a PrizePicks line the books did not quote, from the line they did.

    python -m batch_pickem.line_shift --backtest     # predicted vs actual, history
    python -m batch_pickem.line_shift --calibration  # same, forward-recorded legs
    python -m batch_pickem.line_shift --fit          # the spreads it would use

WHY. On 2026-10-14, 118 of 288 matched standard legs had a PrizePicks line the
books did not quote, and corr_bets drops every one of them (`line_match`
False). Those are the only standard legs where PrizePicks can disagree with
the market at all -- an exact-line standard leg is a coin flip by construction
(FINDINGS.md §2) -- so they are where an edge would have to live.

THREE WAYS TO GET P(over) AT THE PRIZEPICKS LINE, best first:

  bracket  The books quote one point below the PrizePicks line and one above
           (bet365 and DraftKings disagreeing is enough -- 140 of 229 NFL
           yardage markets on 2026-10-14). Interpolate between the two devigged
           probabilities in probit space. Uses no spread at all: the books'
           own prices are the slope.
  normal   One book point, continuous-ish stat (yards, basketball points and
           combos). Treat the devigged price as locating a normal median and
           shift along it. sd = c * sqrt(line), c fitted per stat family on
           EXACT-line closing lines only (fit_spreads), so the backtest -- run
           on mismatched lines -- never sees the rows its spread came from.
  negbin   One book point, small count (receptions, hits, TDs, rebounds).
           Solve the negative-binomial mean that reproduces the book's price at
           its line, then read the PrizePicks line off it. The dispersion r is
           fitted per league on EXACT-line rows by likelihood of the realised
           value (fit_dispersion) -- counts are overdispersed, and the Poisson
           this replaced ran 4-5 points overconfident because of it.
  poisson  The same with r = infinity: used where the fit says the league's
           counts are not overdispersed (NHL, 2026-10-15) or nothing is fitted.

GUARDS (guard()). A big gap is more often news than a mistake -- PrizePicks
moves on injuries and minutes faster than a book's prop board -- so every
shifted leg is still COMPUTED and RECORDED, and guard() names why it is not
trustworthy. Recording the guarded ones too is the point: the backtest is how
we find out whether the guards are right.

WHAT THIS DOES NOT DO. It does not put any of these legs into the report's
plays. MatchedProp.fair_prob_over keeps meaning "at the book's line", line_match
is unchanged, and corr_bets ignores shift_* entirely unless a human sets
`line_shift_legs: true` in config.local.json after reading --calibration. That
is the repo's rule from shared/alerts.py: a simulation may only ever turn
something off, never on.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist

from shared import db

_N = NormalDist()

# ---------- spreads ----------

# sd = c * sqrt(line). Seeds, used when the archive is too thin to fit a
# family (MIN_FIT_GAMES). Measured 2026-10-14 as 1.4826 * MAD of
# (result - book_line) over all closing lines: yards 2.7 (NFL rush) to 4.2
# (CFB receiving); WNBA points family 1.4-1.8. fit_spreads() replaces these
# with exact-line-only fits whenever it can.
SEED_C = {"yards": 3.8, "points": 1.6, "other": 1.6}
MIN_FIT_GAMES = 20

# Lines at or above this are treated as continuous when the stat is not
# obviously a count; below it a Poisson is closer to the truth than a normal.
CONTINUOUS_MIN_LINE = 8.0

_POINTS_WORDS = ("points", "pts", "pra", "fantasy")
_YARDS_WORDS = ("yard", "yds")


def family(stat: str, line: float) -> str:
    """'yards', 'points', 'other' (continuous) or 'count' (Poisson)."""
    s = (stat or "").lower()
    if any(w in s for w in _YARDS_WORDS):
        return "yards"
    if any(w in s for w in _POINTS_WORDS) and line >= CONTINUOUS_MIN_LINE:
        return "points"
    if line >= CONTINUOUS_MIN_LINE:
        return "other"
    return "count"


def _connect(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)


# Outcomes known to be wrong at the source, excluded from every fit and
# backtest. Empty since 2026-10-14, when NHL shots on goal (all 0.0 from
# ESPN's empty SOG column) was fixed in shared/feeds/espn.py and re-settled.
_BAD_OUTCOMES_SQL = "1 = 1"


def _graded_rows(db_path: Path, line_match: int | None) -> list[tuple]:
    where = [_BAD_OUTCOMES_SQL]
    if line_match is not None:
        where.append(f"cl.line_match = {int(line_match)}")
    sql = f"""
        SELECT g.league, cl.stat_key, cl.book_line, cl.fair_prob_over,
               cl.pp_line, cl.pp_tier, o.value, cl.game_id, cl.n_books
        FROM closing_lines cl
        JOIN outcomes o ON o.game_id = cl.game_id
                       AND o.player_id = cl.player_id
                       AND o.stat_key = cl.stat_key
        JOIN games g ON g.game_id = cl.game_id
        WHERE {' AND '.join(where)}
          AND cl.book_line IS NOT NULL AND cl.fair_prob_over IS NOT NULL"""
    con = _connect(db_path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def fit_spreads(db_path: Path | None = None) -> dict[str, dict]:
    """{family: {"c": float, "games": int, "rows": int, "source": str}}.

    EXACT-LINE ROWS ONLY (line_match = 1), so nothing fitted here is later
    graded by backtest(), which runs on the mismatched ones. c is the robust
    spread of (result - book_line) / sqrt(book_line): 1.4826 * MAD, because
    yardage has long tails and the shift only needs the density near the
    median, which a tail-inflated SD would understate.
    """
    db_path = db_path or db.DB_PATH
    out = {f: {"c": c, "games": 0, "rows": 0, "source": "seed"}
           for f, c in SEED_C.items()}
    if not db_path.exists():
        return out
    try:
        rows = _graded_rows(db_path, line_match=1)
    except sqlite3.Error:
        return out
    by: dict[str, list] = defaultdict(list)
    for league, stat, bl, _p, _pp, _tier, value, gid, _nb in rows:
        fam = family(stat, bl)
        if fam == "count" or bl <= 0:
            continue
        by[fam].append(((value - bl) / math.sqrt(bl), gid))
    for fam, xs in by.items():
        games = len({g for _, g in xs})
        if games < MIN_FIT_GAMES:
            out[fam].update(games=games, rows=len(xs))
            continue
        z = [r for r, _ in xs]
        med = statistics.median(z)
        mad = statistics.median(abs(r - med) for r in z) * 1.4826
        if mad > 0:
            out[fam] = {"c": round(mad, 3), "games": games, "rows": len(xs),
                        "source": "fit"}
    return out


# Dispersion candidates for the negative binomial. 1e6 is "Poisson": at that
# r the variance mu + mu^2/r is indistinguishable from mu.
R_GRID = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 20.0, 40.0, 1e6)
POISSON_R = 1e5          # at or above this, price() uses the Poisson path
SEED_R = 3.0             # pooled fit, 2026-10-15: 7,162 exact-line count rows
_FIT_CACHE: dict = {}
FIT_CACHE_S = 3600       # run.poll_board matches 5 leagues every 10 minutes


def fit_dispersion(db_path: Path | None = None) -> dict:
    """{"pooled": r, "by_league": {league: r}, "rows": n, "games": n, "source"}.

    EXACT-LINE ROWS ONLY, like fit_spreads, so backtest() grades on rows the
    fit never saw. Each row contributes log P(X = value) under the negative
    binomial whose mean reproduces the book's price at its own line -- the
    realised VALUE carries the dispersion; the binary over/under at the same
    line would not (any r reproduces p there by construction).

    Measured 2026-10-15: pooled r = 3 (MLB 3; NHL effectively Poisson). On the
    2,195 mismatched count lines this moved Brier 0.1955 -> 0.1935 and the
    0.75+ bucket from predicted 0.81 / hit 0.76 to 0.79 / 0.81.

    Cached for FIT_CACHE_S: the grid costs ~a minute and the matcher calls
    price() for every mismatched leg of every league every poll.
    """
    db_path = db_path or db.DB_PATH
    key = str(db_path)
    hit = _FIT_CACHE.get(key)
    if hit and time.time() - hit[0] < FIT_CACHE_S:
        return hit[1]
    out = {"pooled": SEED_R, "by_league": {}, "rows": 0, "games": 0,
           "source": "seed"}
    try:
        rows = _graded_rows(db_path, line_match=1) if db_path.exists() else []
    except sqlite3.Error:
        rows = []
    data = [(lg, bl, p, v, gid) for lg, stat, bl, p, _pp, _t, v, gid, _nb in rows
            if family(stat, bl) == "count" and v is not None and v >= 0]
    if data:
        games = len({d[4] for d in data})
        out.update(rows=len(data), games=games)
        if games >= MIN_FIT_GAMES:
            out["pooled"] = _best_r(data)
            out["source"] = "fit"
        by = defaultdict(list)
        for d in data:
            by[d[0]].append(d)
        for lg, ds in by.items():
            if len({d[4] for d in ds}) >= MIN_FIT_GAMES:
                out["by_league"][lg] = _best_r(ds)
    _FIT_CACHE[key] = (time.time(), out)
    return out


def _best_r(data) -> float:
    def ll(r):
        tot = 0.0
        for _lg, bl, p, v, _g in data:
            mu = _nb_solve_mu(bl, p, r)
            if mu is None:
                continue
            k = int(v)
            tot += math.log(max(_nb_pmf(mu, r, k)[k], 1e-12))
        return tot
    return max(R_GRID, key=ll)


# ---------- the methods ----------

def _clip(p: float) -> float:
    return min(max(p, 1e-4), 1 - 1e-4)


def bracket(points: dict[float, float], pp_line: float) -> float | None:
    """P(over pp_line) interpolated between the nearest book points either
    side of it, in probit space. None unless both sides exist and the books'
    prices fall as the line rises (a crossed ladder is two books disagreeing
    about more than the line, and interpolating it would invent a slope)."""
    lo = [pt for pt in points if pt < pp_line]
    hi = [pt for pt in points if pt > pp_line]
    if not lo or not hi:
        return None
    a, b = max(lo), min(hi)
    pa, pb = points[a], points[b]
    if pa < pb:
        return None
    za, zb = _N.inv_cdf(_clip(pa)), _N.inv_cdf(_clip(pb))
    z = za + (zb - za) * (pp_line - a) / (b - a)
    return _N.cdf(z)


def normal_shift(book_line: float, p_over: float, pp_line: float,
                 c: float) -> tuple[float, float]:
    """(P(over pp_line), sd). The book's price at its line fixes the median."""
    sd = c * math.sqrt(max(book_line, 1.0))
    mu = book_line + sd * _N.inv_cdf(_clip(p_over))
    return 1 - _N.cdf((pp_line - mu) / sd), sd


def _nb_pmf(mu: float, r: float, kmax: int) -> list[float]:
    """[P(X=0) .. P(X=kmax)] for a negative binomial with mean mu, size r."""
    q = mu / (r + mu)
    out = [math.exp(r * math.log(r / (r + mu)))]
    for k in range(kmax):
        out.append(out[-1] * (k + r) / (k + 1) * q)
    return out


def _nb_over(mu: float, r: float, line: float) -> float:
    return 1 - sum(_nb_pmf(mu, r, math.floor(line)))


def _nb_solve_mu(book_line: float, p_over: float, r: float) -> float | None:
    p = _clip(p_over)
    lo, hi = 1e-6, max(60.0, book_line * 8)
    if not (_nb_over(lo, r, book_line) <= p <= _nb_over(hi, r, book_line)):
        return None
    for _ in range(70):
        mid = (lo + hi) / 2
        if _nb_over(mid, r, book_line) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def negbin_shift(book_line: float, p_over: float, pp_line: float,
                 r: float) -> float | None:
    """Solve mu so P(X > book_line) = p_over at dispersion r; P(X > pp_line)."""
    mu = _nb_solve_mu(book_line, p_over, r)
    return None if mu is None else _nb_over(mu, r, pp_line)


def _poisson_over(lam: float, line: float) -> float:
    """P(X > line) for X ~ Poisson(lam); a half line has no push."""
    k_max = math.floor(line)
    term = math.exp(-lam)
    cdf = term
    for k in range(1, k_max + 1):
        term *= lam / k
        cdf += term
    return 1 - cdf


def poisson_shift(book_line: float, p_over: float, pp_line: float) -> float | None:
    """Solve lam so P(X > book_line) = p_over, then return P(X > pp_line)."""
    p = _clip(p_over)
    lo, hi = 1e-6, max(50.0, book_line * 6)
    if not (_poisson_over(lo, book_line) <= p <= _poisson_over(hi, book_line)):
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if _poisson_over(mid, book_line) < p:
            lo = mid
        else:
            hi = mid
    return _poisson_over((lo + hi) / 2, pp_line)


# ---------- guards ----------

MAX_REL_GAP = 0.25       # |pp - book| / book beyond which a gap is news
SMALL_REL_GAP = 0.10     # beyond this, one book is not corroboration enough
ONE_STEP = 1.0           # a one-unit move is never "large", whatever the line
MAX_QUOTE_AGE_S = 3600   # a book quote older than this may predate the news


def guard(pp_line: float, book_line: float, method: str, n_books: int,
          one_sided: bool = False, max_age_s: float | None = None) -> str | None:
    """Why this shifted price should not be trusted, or None if it can be."""
    if one_sided:
        return "one_sided"
    if float(pp_line).is_integer():
        return "push_unpriced"
    if max_age_s is not None and max_age_s > MAX_QUOTE_AGE_S:
        return "stale_quote"
    if method == "bracket":
        return None          # the books' own prices span the PrizePicks line
    gap = abs(pp_line - book_line)
    rel = gap / max(abs(book_line), 1.0)
    if gap > ONE_STEP and rel > MAX_REL_GAP:
        return "gap_too_large"
    if gap > ONE_STEP and rel > SMALL_REL_GAP and n_books < 2:
        return "single_book_large_gap"
    return None


# ---------- the entry point the matcher calls ----------

@dataclass
class Shift:
    prob_over: float
    method: str            # bracket | normal | poisson
    sd: float | None
    guard: str | None


def price(stat: str, pp_line: float, nearest_line: float, nearest_p: float,
          points: dict[float, float], n_books: int, spreads: dict,
          one_sided: bool = False, max_age_s: float | None = None,
          league: str | None = None,
          dispersion: dict | None = None) -> Shift | None:
    """P(over pp_line) for a leg the books quoted only at other lines.

    `points` is {book point: devigged consensus P(over)} across every point
    the books quoted for this player and market; `nearest_*` is the one the
    matcher already chose.
    """
    p = bracket(points, pp_line)
    sd = None
    method = "bracket"
    if p is None:
        fam = family(stat, nearest_line)
        if fam == "count":
            disp = dispersion or {}
            r = (disp.get("by_league") or {}).get(
                league or "", disp.get("pooled", SEED_R))
            if r >= POISSON_R:
                p, method = poisson_shift(nearest_line, nearest_p, pp_line), "poisson"
            else:
                p, method = negbin_shift(nearest_line, nearest_p, pp_line, r), "negbin"
        else:
            p, sd = normal_shift(nearest_line, nearest_p, pp_line,
                                 spreads[fam]["c"])
            method = "normal"
    if p is None:
        return None
    return Shift(round(p, 4), method, None if sd is None else round(sd, 2),
                 guard(pp_line, nearest_line, method, n_books, one_sided,
                       max_age_s))


# ---------- did it work ----------

BUCKETS = [(0.50, 0.55), (0.55, 0.60), (0.60, 0.65), (0.65, 0.75), (0.75, 1.01)]


def _report(graded: list[dict], title: str) -> str:
    """Bucket by predicted best-side probability; compare to what landed."""
    lines = [title]
    if not graded:
        return title + "\n  nothing graded yet"
    for gname, sel in (("all", lambda r: True),
                       ("guard passed", lambda r: r["guard"] is None)):
        rows = [r for r in graded if sel(r)]
        lines.append(f"\n  {gname}: {len(rows)} legs over "
                     f"{len({r['game'] for r in rows})} games")
        lines.append(f"    {'predicted':>11} {'legs':>6} {'games':>6} "
                     f"{'pred avg':>9} {'hit':>7}   {'book-line p':>11}")
        for lo, hi in BUCKETS:
            b = [r for r in rows if lo <= r["pred"] < hi]
            if not b:
                continue
            hit = sum(r["hit"] for r in b) / len(b)
            pred = sum(r["pred"] for r in b) / len(b)
            naive = sum(r["naive"] for r in b) / len(b)
            lines.append(f"    {lo:.2f}-{min(hi, 1):.2f} {len(b):6} "
                         f"{len({r['game'] for r in b}):6} {pred:9.3f} "
                         f"{hit:7.3f}   {naive:11.3f}")
        if rows:
            brier = sum((r["pred"] - r["hit"]) ** 2 for r in rows) / len(rows)
            brier_naive = sum((r["naive"] - r["hit"]) ** 2
                              for r in rows) / len(rows)
            lines.append(f"    Brier {brier:.4f} vs {brier_naive:.4f} using "
                         f"the book-line price unshifted (lower is better)")
    lines.append("\n  'hit' is how often the predicted side landed at the "
                 "PrizePicks line;\n  sample size is GAMES, not legs "
                 "(FINDINGS.md §2).")
    return "\n".join(lines)


def _grade(pred_over: float, naive_over: float, value: float, pp_line: float,
           game: str, guard_reason: str | None, method: str) -> dict | None:
    if value == pp_line:
        return None                         # push: neither side landed
    over = value > pp_line
    side_over = pred_over >= 0.5
    return {"pred": pred_over if side_over else 1 - pred_over,
            "naive": naive_over if side_over else 1 - naive_over,
            "hit": int(over == side_over), "game": game,
            "guard": guard_reason, "method": method}


def backtest(db_path: Path | None = None) -> str:
    """Re-price every graded MISMATCHED closing line, any tier, and grade it.

    Tier is irrelevant to the question asked -- "does the result land above
    the PrizePicks line as often as predicted" -- so goblin and demon rows
    count, which is what makes the sample usable at all (standard mismatches
    graded so far: ~46). Bracket cannot be re-run here: closing_lines keeps
    only the nearest book point, so history tests normal and poisson only.
    """
    db_path = db_path or db.DB_PATH
    spreads = fit_spreads(db_path)
    disp = fit_dispersion(db_path)
    graded = []
    for league, stat, bl, p, pp, tier, value, gid, nb in _graded_rows(
            db_path, line_match=0):
        if pp is None or pp == bl:
            continue
        s = price(stat, pp, bl, p, {bl: p}, nb or 1, spreads, league=league,
                  dispersion=disp)
        if s is None:
            continue
        g = _grade(s.prob_over, p, value, pp, gid, s.guard, s.method)
        if g:
            graded.append(g)
    fams = ", ".join(f"{f} c={v['c']} ({v['source']}, {v['games']} games)"
                     for f, v in spreads.items())
    out = [_report(graded, "LINE-SHIFT BACKTEST (mismatched closing lines, "
                           "all tiers)"), f"\n  spreads: {fams}"]
    out.append(f"  dispersion: pooled r={disp['pooled']} ({disp['source']}, "
               f"{disp['games']} games), by league {disp['by_league']}")
    for m in ("normal", "negbin", "poisson"):
        sub = [r for r in graded if r["method"] == m]
        if sub:
            out.append(_report(sub, f"\n--- method: {m} ---"))
    return "\n".join(out)


def calibration(db_path: Path | None = None) -> str:
    """Grade the shifted prices recorded FORWARD by run.snapshot_lines.

    This, not backtest(), is the evidence for setting `line_shift_legs`: these
    probabilities were fixed before the games, with bracket included, using the
    spreads of the day.
    """
    db_path = db_path or db.DB_PATH
    sql = f"""
        SELECT cl.shift_prob_over, cl.fair_prob_over, o.value, cl.pp_line,
               cl.game_id, cl.shift_guard, cl.shift_method
        FROM closing_lines cl
        JOIN outcomes o ON o.game_id = cl.game_id
                       AND o.player_id = cl.player_id
                       AND o.stat_key = cl.stat_key
        JOIN games g ON g.game_id = cl.game_id
        WHERE {_BAD_OUTCOMES_SQL} AND cl.shift_prob_over IS NOT NULL"""
    try:
        con = _connect(db_path)
        try:
            rows = con.execute(sql).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return f"no forward record yet ({e})"
    graded = [g for g in (_grade(sp, p, v, pp, gid, gr, m)
                          for sp, p, v, pp, gid, gr, m in rows) if g]
    return _report(graded, "LINE-SHIFT FORWARD CALIBRATION (recorded pre-game)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Line-shift pricing and its record")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--calibration", action="store_true")
    ap.add_argument("--fit", action="store_true")
    a = ap.parse_args()
    if a.fit or not (a.backtest or a.calibration):
        for f, v in fit_spreads().items():
            print(f"  {f:7} c={v['c']:<6} {v['source']:4} "
                  f"{v['games']} games, {v['rows']} rows")
    if a.backtest:
        print(backtest())
    if a.calibration:
        print(calibration())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
