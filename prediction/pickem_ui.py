"""Live slip evaluation in a browser window, updating as you build.

    python -m prediction.pickem_ui        # then open http://127.0.0.1:8789

A SEPARATE WINDOW, NOT AN OVERLAY. Drawing this onto the PrizePicks page would
mean writing to their DOM -- which breaks the read-only rule the rest of this
extension keeps, and is far more detectable than reading, since injected nodes
are visible to any script that looks. A local page costs nothing on either
count: put it on a second monitor, or side by side.

The bridge writes slip_latest.json whenever the slip changes. A worker thread
watches that file, re-prices on change, and the page polls the cached result --
so the HTTP handler never blocks on an MLB API call, and a slow game-log lookup
cannot stall the display.

WHAT IT WILL MOSTLY SAY. On the measured board no standard leg clears the
per-leg bar alone, so the honest answer is usually PASS. The value is being told
that before you submit, not after.
"""

from __future__ import annotations

import argparse
import datetime
import asyncio
import http.server
import json
import re
import socketserver
import statistics
import sys
import threading
import time
from pathlib import Path

from batch_pickem.league_markets import LEAGUES
from batch_pickem.payouts import POWER_MULT
from batch_pickem.price_slip import (MAX_QUOTE_AGE_MIN, PricedLeg, _load_matched,
                                     _quote_age_minutes, attach_push_rates,
                                     price_leg)
from batch_pickem.pushes import LegProbs, entry_ev, from_book_probability
from prediction.pickem_slip import SLIP_LATEST, parse_text

HOST, PORT = "127.0.0.1", 8789
POLL_S = 1.0

_state: dict = {"status": "waiting", "ts": None, "legs": [], "detail": ""}
_lock = threading.Lock()
# Pricing a leg hits the MLB API for push rates, so results are memoised by leg
# identity. A slip being edited re-sends constantly and would otherwise re-query
# on every keystroke.
_cache: dict[tuple, PricedLeg] = {}


def _price_live(side: str, player: str, stat: str, line: float,
                league: str | None) -> PricedLeg | None:
    """Price a leg from the STREAM. Free, current, and preferred.

    Falls back to None -- not to the snapshot -- so the caller decides. A
    355-minute-old price and a 4-second-old one should never be silently
    interchangeable.
    """
    from batch_pickem.league_markets import map_stat_for
    from batch_pickem.pushes import exact_side_prob
    from shared.devig import devig_two_way

    market = map_stat_for((league or "").upper(), stat) if league else None
    if not market:
        return None
    quotes = _live_quotes(player, market)
    if not quotes:
        return None

    per_line: dict[float, list[float]] = {}
    for q in quotes:
        if q["over_american"] is None or q["under_american"] is None:
            continue
        try:
            po = devig_two_way(q["over_american"], q["under_american"]).prob_over
        except Exception:
            continue
        if po is not None and 0 < po < 1:
            per_line.setdefault(q["line"], []).append(po)
    if not per_line:
        return None

    rung = {ln: statistics.median(ps) for ln, ps in per_line.items()}
    leg = PricedLeg(side=side, player=player, stat=stat, line=line)
    for bl in sorted(rung, key=lambda x: abs(x - line)):
        p = exact_side_prob(line, side, bl, rung[bl], stat)
        if p is not None:
            leg.prob = p
            leg.book_line = bl
            leg.n_books = len(per_line[bl])
            ps = per_line[bl]
            leg.dispersion = (max(ps) - min(ps)) if len(ps) > 1 else None
            ages = [q["age_seconds"] for q in quotes
                    if q["age_seconds"] is not None]
            leg.note = (f"live stream, {len(per_line[bl])} book(s)"
                        + (f", {min(ages):.0f}s old" if ages else ""))
            break
    if leg.prob is None:
        # No rung prices this line exactly. The ladder still bounds it -- the
        # rung BELOW caps P(over) from above, the rung ABOVE floors it -- which
        # is often the difference between a useful range and a blank cell. The
        # paid refresh path has done this since it was written; the live path
        # was stricter for no reason.
        below = max((b for b in rung if b < line), default=None)
        above = min((b for b in rung if b > line), default=None)
        if below is None and above is None:
            return None
        p_low = rung[above] if above is not None else 0.0
        p_high = rung[below] if below is not None else 1.0
        if p_high < p_low:
            return None                     # non-monotone: bad data, refuse
        if side == "over":
            leg.prob_low, leg.prob_high = p_low, p_high
        else:
            leg.prob_low, leg.prob_high = 1.0 - p_high, 1.0 - p_low
        src = " and ".join(str(x) for x in (below, above) if x is not None)
        leg.note = (f"live stream, bounded by book line(s) {src} "
                    f"-- no book at {line:g}")
        leg.book_line = below if below is not None else above
        return leg

    lo, hi = line - 0.5, line + 0.5
    if float(line).is_integer() and lo in rung and hi in rung:
        leg.push = max(0.0, round(rung[lo] - rung[hi], 4))
        leg.push_from_books = True
    attach_push_rates([leg])
    return leg


def _price(side: str, player: str, stat: str, line: float,
           league: str | None = None) -> PricedLeg:
    key = (side, player.lower(), stat.lower(), line)
    # Live quotes move, so they are cached only briefly -- long enough to serve
    # one render without re-medianing, not long enough to go stale on screen.
    hit = _cache.get(key)
    if hit is not None and (time.time() - hit[0]) < 5.0:
        return hit[1]

    lg = (league or "").upper()
    if re.search(r"\d(H|Q|P)$|SZN$", lg):
        # A period or season prop. Books quote full-game markets, and a
        # first-half line of 17.0 against a full-game market is a different
        # event -- pricing it that way would show a large edge that is not
        # there. Refuse with the reason rather than fall through to a lookup
        # that will miss anyway and report "no book prices this player".
        leg = PricedLeg(side=side, player=player, stat=stat, line=line)
        leg.note = (f"{lg} is a {'season' if lg.endswith('SZN') else 'period'} "
                    f"prop; books price the full game, which is a different "
                    f"event")
        _cache[key] = (time.time(), leg)
        return leg

    leg = _price_live(side, player, stat, line, league)
    if leg is None:
        leg = PricedLeg(side=side, player=player, stat=stat, line=line)
        price_leg(leg, _load_matched())
        attach_push_rates([leg])
    _cache[key] = (time.time(), leg)
    return leg


def _combo_ev(legs: list[PricedLeg], mult: float) -> dict | None:
    if any(not l.priced for l in legs):
        return None
    # `prob` is OUTRIGHT after attach_push_rates normalises it, so the push must
    # not be applied again here.
    res = entry_ev([l.as_probs() for l in legs])
    base = POWER_MULT.get(len(legs), mult)
    scale = mult / base if base else 1.0
    payout = res["payout"] * scale
    joint = 1.0
    for l in legs:
        joint *= l.prob
    return {"ev": payout - 1.0, "payout": payout, "joint": joint,
            "push_any": res["push_any"],
            "breakeven": (1.0 / joint) if joint > 0 else None}


def evaluate() -> dict:
    """Read, parse and price the current slip."""
    if not SLIP_LATEST.exists():
        return {"status": "waiting",
                "detail": "No slip captured yet. Open PrizePicks with the "
                          "extension loaded and add a player."}
    frame = json.loads(SLIP_LATEST.read_text(encoding="utf-8"))
    slip = parse_text(frame.get("text") or "", frame.get("sides"))
    mult = slip.multiplier or POWER_MULT.get(len(slip.legs)) or 0.0

    age = _quote_age_minutes()
    out = {
        "status": "ok",
        "ts": frame.get("ts"),
        "multiplier": slip.multiplier,
        "n_legs": len(slip.legs),
        "warnings": slip.warnings,
        "book_age_min": round(age) if age is not None else None,
        "stale": bool(age is not None and age > MAX_QUOTE_AGE_MIN),
        "bar": (1.0 / mult) ** (1.0 / len(slip.legs)) if mult and slip.legs else None,
    }
    if not slip.legs:
        out["status"] = "empty"
        out["detail"] = "A slip is on screen but no legs could be read from it."
        out["live"] = live_status()
        return out

    # Start a stream for the BASE sport of every league on the slip, so the
    # next render prices from memory rather than the snapshot -- and so that
    # swapping a period leg for a full-game one on the same sport is priced
    # immediately, off a stream that is already warm, rather than waiting for
    # a connection to open.
    for lg in {base_league(_league_for(l.player, l.stat, l.line))
               for l in slip.legs}:
        sk = _SPORT_KEY.get(lg)
        if sk:
            try:
                start_live(sk)
            except Exception as e:  # noqa: BLE001 -- never break the panel
                print(f"[live] could not start {sk}: {e}", flush=True)

    sides_known = all(l.side for l in slip.legs)
    rows = []
    for l in slip.legs:
        league = _league_for(l.player, l.stat, l.line)
        entry = {"player": l.player, "stat": l.stat, "line": l.line,
                 "side": l.side, "league": league, "sides": {}}
        for s in ("over", "under"):
            p = _price(s, l.player, l.stat, l.line, league)
            entry["sides"][s] = {
                "prob": p.prob, "push": p.push, "n_books": p.n_books,
                "note": p.note, "conditional": p.conditional,
                "low": p.prob_low, "high": p.prob_high,
            }
        rows.append(entry)
    out["legs"] = rows

    lg_of = {(l.player, l.stat): r.get("league") for l, r in zip(slip.legs, rows)}
    if sides_known:
        legs = [_price(l.side, l.player, l.stat, l.line,
                       lg_of.get((l.player, l.stat))) for l in slip.legs]
        out["entry"] = _combo_ev(legs, mult)
        out["combo"] = None
    else:
        # sides unread: price every combination and surface the best, so the
        # display is useful before the selection markers are available
        best = None
        import itertools
        for combo in itertools.product(("over", "under"), repeat=len(slip.legs)):
            legs = [_price(s, l.player, l.stat, l.line,
                           lg_of.get((l.player, l.stat)))
                    for s, l in zip(combo, slip.legs)]
            r = _combo_ev(legs, mult)
            if r and (best is None or r["ev"] > best[1]["ev"]):
                best = (combo, r)
        if best:
            out["entry"] = best[1]
            out["combo"] = list(best[0])
    # Read AFTER the streams have been started, not before: sampling it at the
    # top meant the panel could never show a stream it had just opened, and the
    # worker only re-ran on a slip change, so it never corrected itself.
    out["live"] = live_status()
    return out


# ---------------------------------------------------------------- leg detail
#
# Two levels, kept apart deliberately. Clicking a leg must never spend
# ParlayAPI credits -- the budget is ~1000/month and a refresh is 3 per book per
# league, so an idle click habit would drain it. So `detail` works entirely
# from data already on disk, and `refresh` is a separate, explicit action that
# reports what it cost.

def _quantiles(vals: list[float]) -> dict:
    import statistics
    s = sorted(vals)
    q = statistics.quantiles(s, n=4) if len(s) >= 4 else [s[0], s[len(s)//2], s[-1]]
    return {"min": s[0], "p25": q[0], "median": statistics.median(s),
            "p75": q[2], "max": s[-1], "mean": statistics.mean(s)}


def leg_detail(player: str, stat: str, line: float) -> dict:
    """Everything already known about one leg. Costs nothing."""
    from batch_pickem.price_slip import _series_for
    from batch_pickem.pushes import exact_side_prob, outcome
    from shared.names import name_key

    out: dict = {"player": player, "stat": stat, "line": line}

    # --- every book rung on this player/stat ---
    nk = name_key(player)
    rungs = {}
    for m in _load_matched():
        if (name_key(m.get("player") or "") != nk
                or (m.get("pp_stat") or "").lower() != stat.lower()
                or m.get("fair_prob_over") is None
                or m.get("book_line") is None):
            continue
        bl = float(m["book_line"])
        rungs.setdefault(bl, {
            "book_line": bl, "p_over": float(m["fair_prob_over"]),
            "n_books": m.get("n_books", 0), "dispersion": m.get("dispersion"),
            "one_sided": bool(m.get("one_sided")), "league": m.get("league"),
            # which books priced it -- carried in the matched file already, so
            # this costs nothing and answers "who says so" before any refresh
            "books": m.get("books") or [],
        })
    out["rungs"] = [rungs[k] for k in sorted(rungs)]
    # The matched file only knows legs the last match priced, so fall back to
    # the board -- a leg it never saw has no league here and would drop the
    # live prices below, which are exactly what such a leg has instead.
    out["league"] = (next((r["league"] for r in out["rungs"] if r.get("league")),
                          None)
                     or _league_for(player, stat, line))

    # --- the odds each book is actually posting, free ---
    # The rungs above are medians written at match time. These are the
    # individual two-sided prices behind a line, live off the stream.
    try:
        out["live_books"] = _live_book_detail(player, stat, out.get("league"))
    except Exception as e:  # noqa: BLE001 -- a free extra must never break detail
        out["live_books"], out["live_books_why"] = [], f"{type(e).__name__}: {e}"

    # --- exact three-way decomposition where the rungs allow it ---
    dec = {}
    for side in ("over", "under"):
        for bl in sorted(rungs, key=lambda b: abs(b - line)):
            p = exact_side_prob(line, side, bl, rungs[bl]["p_over"], stat)
            if p is not None:
                dec[side] = {"prob": p, "from_line": bl}
                break
    lo, hi = line - 0.5, line + 0.5
    if float(line).is_integer() and lo in rungs and hi in rungs:
        dec["push"] = {"prob": rungs[lo]["p_over"] - rungs[hi]["p_over"],
                       "from_line": f"{lo:g}/{hi:g}", "exact": True}
    out["decomposition"] = dec

    # --- Kalshi, free ---
    # An independent exchange price, no key and no credits. It covers ~6% of the
    # board's (league, stat) combinations, so it is usually silent -- but where
    # it speaks it is a genuine sharp reference and costs nothing to ask.
    try:
        from prediction.kalshi_props import price_pp_line
        out["kalshi"] = price_pp_line(player, stat, line, out.get("league"))
    except Exception as e:  # noqa: BLE001 -- a free extra must never break detail
        out["kalshi"] = {"covered": False, "why": f"{type(e).__name__}: {e}"}

    # --- the player's own games, and whether recent form differs ---
    vals = _series_for(PricedLeg(side="over", player=player, stat=stat, line=line))
    if vals:
        n = len(vals)
        form = []
        for k in (n, 20, 10, 5):
            if k > n:
                continue
            w = vals[-k:]
            c = {"win": 0, "push": 0, "loss": 0}
            for v in w:
                c[outcome(v, line, "over", stat)] += 1
            form.append({"window": "season" if k == n else f"last {k}",
                         "n": k, "over": c["win"] / k, "push": c["push"] / k,
                         "under": c["loss"] / k,
                         "median": _quantiles(w)["median"]})
        out["form"] = form
        out["dist"] = _quantiles(vals)
        out["recent"] = vals[-12:]
        # The check that caught a stale season median earlier tonight: does the
        # book agree with recent form, or is one of them describing a player who
        # no longer exists?
        #
        # Compared against the smallest window with at least 10 games, not the
        # newest one. A last-5 window swings 20 points per game, so it flags
        # disagreements that are pure noise -- Juskaite's last 5 read 80% over
        # against a 42.6% book price, which says more about n=5 than about the
        # book.
        if len(form) >= 2:
            out["drift"] = form[-1]["over"] - form[0]["over"]
            book_over = dec.get("over", {}).get("prob")
            usable = [f for f in form if f["n"] >= 10]
            ref = usable[-1] if usable else None
            if book_over is not None and ref:
                out["book_vs_recent"] = book_over - ref["over"]
                out["compared_to"] = ref["window"]
    return out


# DERIVED, not restated. This was a second hand-written copy of the league ->
# sport_key mapping that `league_markets.LEAGUES` already owns, and the two had
# drifted: LEAGUES gained CFB with a full stat_map, this copy never did, so CFB
# legs could be priced by the batch but never started a stream. The failure was
# silent -- `_SPORT_KEY.get(lg)` returns None and the caller's `if sk:` skips.
# 308 CFB rows sat on the board on 2026-09-07 unable to open a connection.
#
# A league configured in LEAGUES is now streamable by construction, so the next
# one cannot be added in one place only.
#
# .get(), not ["sport_key"]: this runs at IMPORT time, so a future LEAGUES
# entry without the key would be an ImportError for the whole UI service --
# and for shared/alerts.py, which imports this module inside its functions.
# Deriving must not make the page more fragile than the copy it replaced.
_SPORT_KEY = {lg: cfg["sport_key"] for lg, cfg in LEAGUES.items()
              if cfg.get("sport_key")}
_refresh_lock = threading.Lock()


def _league_for(player: str, stat: str,
                line: float | None = None) -> str | None:
    """League for a leg.

    THE LINE IS PART OF THE IDENTITY. PrizePicks lists the same player and stat
    under several leagues at once -- Caitlin Clark has Pts+Rebs+Asts at 16.5,
    19.5 and 22.5 under WNBA1H and at 29.5 through 56.5 under WNBA. Looking up
    without the line returned whichever row came first, so a full-game 36.5 leg
    was tagged WNBA1H and refused as a period prop: the exact opposite of the
    mistake the period guard exists to prevent.

    Deliberately NOT leg_detail(): that pulls game logs from the MLB/WNBA APIs
    to build form windows, which is far too heavy for something the page asks
    about repeatedly. Preflight only needs the league.

    The matched file only knows legs ParlayAPI priced, so a leg it never saw
    reported "league unknown" and could not be refreshed -- the very legs a
    refresh is for. The boards know every leg on the board, so they are asked
    first.
    """
    from prediction.pickem_slip import league_for
    lg = league_for(player, stat, line)
    if lg:
        return lg
    from shared.names import name_key
    nk = name_key(player)
    st = stat.lower()
    for m in _load_matched():
        if (name_key(m.get("player") or "") == nk
                and (m.get("pp_stat") or "").lower() == st
                and m.get("league")):
            return m["league"]
    return None


# Books put most player props up on the morning of the game. Asking much
# earlier than this returns almost nothing -- measured: a 21:45 pull for the
# next evening's games kept 22 of 6827 rows.
EARLY_HOURS = 14.0


def _hours_to_start(start_time) -> float | None:
    if not start_time:
        return None
    try:
        st = datetime.datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
    except ValueError:
        return None
    now = datetime.datetime.now(st.tzinfo) if st.tzinfo else datetime.datetime.now()
    return (st - now).total_seconds() / 3600.0


def _started(start_time) -> bool | None:
    """Has this game already begun? None when the start time is unknown."""
    h = _hours_to_start(start_time)
    return None if h is None else h <= 0


def _slip_legs() -> list[dict]:
    """Legs of the current slip with their league and game state."""
    from prediction.pickem_slip import board_row_for
    with _lock:
        legs = list(_state.get("legs") or [])
    out = []
    for l in legs:
        row = board_row_for(l["player"], l["stat"], l["line"]) or {}
        h = _hours_to_start(row.get("start_time"))
        out.append({"player": l["player"], "stat": l["stat"], "line": l["line"],
                    "league": row.get("league") or _league_for(
                        l["player"], l["stat"], l["line"]),
                    "start_time": row.get("start_time"),
                    "hours_to_start": round(h, 1) if h is not None else None,
                    "early": bool(h is not None and h > EARLY_HOURS),
                    "started": _started(row.get("start_time"))})
    return out


_preflight_cache: tuple[str, dict] | None = None


def _slip_sig() -> str:
    with _lock:
        legs = _state.get("legs") or []
        return "|".join(f"{l.get('player')}~{l.get('stat')}~{l.get('line')}"
                        for l in legs)


def preflight() -> dict:
    """Can we refresh, and what would it cost? Spends nothing.

    Exists because a button that just fails is useless: the cost and the reason
    it cannot run should be visible BEFORE the click, not after.

    Cached on the slip's own signature. The page used to ask once a second, and
    each ask re-walked the matched file for every leg -- pure waste while a slip
    sits unchanged, which is most of the time.
    """
    global _preflight_cache
    sig = _slip_sig()
    if _preflight_cache and _preflight_cache[0] == sig:
        return _preflight_cache[1]
    from batch_pickem.league_markets import map_stat_for
    from batch_pickem.match import DAILY_BOOKS
    from shared.config import get_parlay_api_key

    key = bool(get_parlay_api_key())
    legs = _slip_legs()
    rows, leagues = [], set()
    for l in legs:
        lg = (l.get("league") or "").upper()
        # PERIOD PROPS ARE NOT FULL-GAME PROPS. PrizePicks posts leagues like
        # WNBA1H and WNBA1Q -- first half, first quarter. A 17.0 first-half
        # Pts+Rebs+Asts line is a different event from the full-game market,
        # so mapping WNBA1H onto basketball_wnba would price it against roughly
        # double the production and read as an enormous edge that is not there.
        # The feed does carry a few period markets (player_1st_half_points) but
        # nothing for the combination stats, so these are refused outright.
        period = bool(re.search(r"\d(H|Q|P)$|SZN$", lg))
        sport = None if period else _SPORT_KEY.get(lg)
        market = map_stat_for(lg, l["stat"]) if (lg and not period) else None
        # A game already under way is the one case where the fetch SUCCEEDS and
        # still returns nothing: the feed drops in-play rows, so the leg comes
        # back looking unquoted. Spending 9 credits to learn that is waste, and
        # it is exactly what happened -- 6283 of 6747 rows dropped, both legs
        # among them.
        # A started game is NOT a blocker any more. PrizePicks offers live
        # props and the books quote them -- 2983 two-sided in-play rows on one
        # MLB pull -- so refusing to fetch them made live betting impossible.
        # The risk in-play is staleness, which is reported per quote instead.
        ok = bool(sport and market)
        if ok:
            leagues.add(sport)
        rows.append({**l, "sport_key": sport, "market": market, "ready": ok,
                     "live": l.get("started") is True,
                     "why": (None if ok else
                             (f"{lg} is a period/season prop, not a full-game "
                              f"one -- the books' full-game market is a "
                              f"different event and pricing against it would "
                              f"be badly wrong" if period else
                              "league unknown for this leg" if not lg else
                              f"no ParlayAPI sport for {lg}" if not sport else
                              f"no book market maps to {l['stat']!r}"))})
    # One fetch per LEAGUE, not per leg: two WNBA legs share the same pull.
    cost = 3 * len(DAILY_BOOKS) * len(leagues)
    early = [r for r in rows if r["ready"] and r.get("early")]
    res = {"key_present": key, "books": DAILY_BOOKS, "leagues": sorted(leagues),
           "credits": cost, "legs": rows,
           # Not a block -- the books MIGHT have posted -- but the odds are
           # poor and it costs the same as a useful pull, so say so first.
           "early_warning": (
               f"{len(early)} leg(s) start more than {EARLY_HOURS:.0f}h from "
               f"now; books usually post player props on the morning of the "
               f"game, so this may return nothing." if early else None),
           "ready": bool(key and leagues),
           "why": (None if key else
                   "No ParlayAPI key. Add \"parlay_api_key\" to "
                   "config.local.json or set PARLAY_API_KEY, then restart "
                   "this server.")}
    _preflight_cache = (sig, res)
    return res


# ---------- recommendations ----------
#
# THE BAR IS NOT 50%.
#
# A standard leg is a coin flip, but a 3-pick pays 6x, so three coin flips
# return 6 * 0.5^3 = 0.75 -- a 25% loss. The probability a leg must clear to
# make a 3-pick breakeven is (1/6)^(1/3) = 55.03%, and that is the number every
# "edge" below is measured against. Ranking by distance from 50% would put a
# 52% leg at the top of a page whose entire purpose is to find 55%+ ones.
#
# Only line-matched rows are eligible. A devigged probability is a probability
# AT the line the book priced; against a different PrizePicks rung it is not a
# probability at all, and treating it as one is how you manufacture an edge out
# of a line difference you never measured.

RECS_TTL_S = 120.0
MEASURED_TTL_S = 600.0
_recs_cache: tuple = (None, None, 0.0)
_measured_cache: tuple = (None, 0.0)

ROOT_DIR = Path(__file__).resolve().parent.parent

# Module-level so tests can point the scan at a fixture. The alternative --
# patching Path resolution inside the function -- is fragile enough that the
# test ends up asserting on the patch rather than on the scan.
_MATCHED_PATH = ROOT_DIR / "data" / "matched_latest.jsonl"


def _leg_bar(n_legs: int = 3) -> float:
    """Per-leg probability that makes an n-pick power play breakeven."""
    from batch_pickem.payouts import POWER_MULT

    mult = POWER_MULT.get(n_legs)
    return (1.0 / mult) ** (1.0 / n_legs) if mult else 0.5


def _measured_block() -> dict:
    """What the graded archive says, for context beside today's candidates.

    Cached: it changes only when settlement runs, and the page polls every 30
    seconds. Recomputing a 30k-row tally each poll would be pure waste.
    """
    global _measured_cache

    def _board_edge():
        try:
            from shared import boardedge
            s = boardedge.summary()
            return {"verdict": s["verdict"], "flagged": s["flagged"],
                    "testable": s["testable"], "note": s["note"],
                    "required": s["required"],
                    # Only the rows worth reading: testable, worst first.
                    "top": sorted((r for r in s["by_stat"] if not r["thin"]),
                                  key=lambda r: -abs(r["z"] or 0))[:6]}
        except Exception as e:  # noqa: BLE001 -- context must not break a page
            return {"error": f"{type(e).__name__}: {e}"}

    block, at = _measured_cache
    if block is not None and (time.time() - at) < MEASURED_TTL_S:
        return block
    try:
        from batch_pickem.payouts import entry_multiplier
        from batch_pickem.pushes import outcome
        from shared import outcomestore

        legs = outcomestore.graded_legs(limit=2_000_000)
        # Keyed by (tier, sides), NOT tier alone. `over_hit` is the rate the
        # OVER landed, which is the rate YOUR BET landed only where the over
        # was the side the board let you take. Blended by tier, demons read
        # 19.4% -- an average of an over-only population at 9.1% and a
        # both-sides one at 27.7%, describing neither.
        tiers: dict[tuple, list[int]] = {}
        # sqlite3.Row supports indexing but NOT .get(), and indexing a column
        # it does not have raises. So the presence check happens once, against
        # the row's own keys, rather than per row with a method Row lacks.
        has_sides = bool(legs) and "wager_sides" in legs[0].keys()
        for leg in legs:
            key = (leg["tier"] or "standard",
                   (leg["wager_sides"] if has_sides else None) or "unknown")
            b = tiers.setdefault(key, [0, 0])
            # DECIDED legs only. A push voids the leg and re-prices the entry
            # a size down, so it can never reach the numerator -- counting it
            # in the denominator drags every rate down by the push rate. It
            # also put this block at odds with v_tier_sides, which carries
            # `is_push = 0` and is what Datasette and Grafana render from the
            # same archive: the page and the dashboard disagreed about the
            # standard tier's over rate by half a point.
            r = outcome(leg["value"], leg["line"], "over")
            if r == "push":
                continue
            b[1] += 1
            if r == "win":
                b[0] += 1
        # Standard tier across every side: they agree to within a point
        # (49.9% both-sides, 53.7% over-only), so pooling them is safe here in
        # a way it emphatically is not for demons.
        std_hits = sum(b[0] for k, b in tiers.items() if k[0] == "standard")
        std_n = sum(b[1] for k, b in tiers.items() if k[0] == "standard")
        p_std = std_hits / max(1, std_n)
        ev = []
        if legs and std_n:
            from shared import payoutaudit
            for n in (2, 3, 4, 5):
                mult = entry_multiplier(n, 0)
                if not mult:
                    continue
                joint = p_std ** n
                # Only 2- and 3-picks have ever been quoted to this account.
                # 4 and 5 use the published table, which is demonstrably not a
                # constant even where it CAN be checked -- 3-picks priced at
                # 6.00x were quoted 3.25x to 6.20x. An EV built on an
                # unobserved multiplier must not read like the two beside it.
                corr = payoutaudit.corroboration(n)
                ev.append({"label": f"{n}-pick", "joint": joint,
                           "breakeven": (1 / joint) if joint else None,
                           "pays": mult, "ev": mult * joint - 1,
                           "corroborated": corr["corroborated"],
                           "quotes": corr["quotes"],
                           "quote_note": corr["why"]})
        block = {
            "legs": len(legs),
            "dates": len({l["commence_time"][:10] for l in legs
                          if l["commence_time"]}),
            "tiers": [{"tier": k[0], "sides": k[1],
                       "over_rate": b[0] / b[1], "n": b[1],
                       # On an over-only line the over IS the bet. Where both
                       # sides were takeable the better one is reported, and
                       # labelled, so a 27.7% over is not mistaken for a bet
                       # nobody had to make.
                       "forced": k[1] == "over",
                       "best_side_rate": (b[0] / b[1] if k[1] == "over"
                                          else max(b[0] / b[1],
                                                   1 - b[0] / b[1]))}
                      for k, b in sorted(tiers.items(), key=lambda kv: -kv[1][1])
                      if b[1] >= 50],
            "ev": ev,
            "leg_bar": _leg_bar(3),
            # The cheapest edge search there is, beside the bar it would have
            # to clear. Either alone misleads: a deviation without the bar
            # looks like a strategy, and the bar without the search looks
            # arbitrary.
            "edge": _board_edge(),
        }
    except Exception as e:  # noqa: BLE001 -- context must never break the page
        block = {"legs": 0, "dates": 0, "tiers": [], "ev": [],
                 "leg_bar": _leg_bar(3), "error": f"{type(e).__name__}: {e}"}
    _measured_cache = (block, time.time())
    return block


CORR_TTL_S = 900.0
_corr_cache: tuple = (None, 0.0)


def _correlation_block() -> dict:
    """What the archive says about legs moving together, and how much of it
    survives a replication test.

    Shown because the numbers change what an entry is worth, and because the
    honest half -- that same-team stat-pair detail does NOT replicate -- is
    exactly the half a builder is tempted to use.
    """
    global _corr_cache
    block, at = _corr_cache
    if block is not None and (time.time() - at) < CORR_TTL_S:
        return block
    try:
        from shared import correlations
        s = correlations.stats()
        block = {
            "lifts": s["lifts"], "pairs": s["pairs"],
            "tier": s["tier"], "by_tier": s["by_tier"], "note": s["note"],
            # Each lift measured twice, on the two halves of the archive. The
            # pooled figure cannot say whether a 1.05 is a small real effect
            # or a wobble around independence.
            "stability": s["stability"],
            "replicates": sorted(correlations.REPLICATES),
            # Which (relationship, tier) pairs are actually LICENSED to use
            # stat-pair detail, with the r that earned it. The pooled r=0.971
            # is a demon result, so this is the table that says the standard
            # tier has not earned it.
            "replication": [
                {**r, "licensed": correlations.replicates(r["rel"], r["tier"])}
                for r in correlations.replication_table()],
            "min_r": correlations.MIN_REPLICATION_R,
            # Stat-pair rows for the tier the builder actually bets. Pooled
            # rows would rank demon pairs, whose 21% base rate lets lift reach
            # values a standard pair cannot -- the ordering would be by tier,
            # dressed up as by strength.
            "top_pairs": [
                dict(r) for r in db_rows(
                    "SELECT rel, stat_a, stat_b, pairs, ROUND(lift,3) AS lift "
                    f"FROM {correlations.TABLE} "
                    "WHERE tier = ? AND stat_a <> '*' AND pairs >= ? "
                    "ORDER BY lift DESC LIMIT 8",
                    (s["tier"], correlations.MIN_PAIRS))],
        }
    except Exception as e:  # noqa: BLE001
        block = {"error": f"{type(e).__name__}: {e}"}
    _corr_cache = (block, time.time())
    return block


def db_rows(sql: str, args=()) -> list:
    from shared import db
    return db.connect().execute(sql, args).fetchall()


def _scan_recommendations(top: int = 25) -> dict:
    """Today's board legs the books think clear the per-leg bar.

    Reads matched_latest.jsonl -- the artifact the 5PM scan already produces,
    board rows joined to the devigged book consensus. Cached on the file's
    mtime and size, because the page polls every 30 seconds and the file is
    rewritten once a day.
    """
    global _recs_cache
    matched = _MATCHED_PATH
    try:
        st = matched.stat()
        sig = (st.st_mtime, st.st_size)
    except OSError:
        return {"error": "no match data on disk",
                "how": "run the daily scan: python -m batch_pickem.daily"}
    cached_sig, cached, at = _recs_cache
    if cached is not None and cached_sig == sig and (time.time() - at) < RECS_TTL_S:
        return cached

    bar = _leg_bar(3)
    rows, scanned, unpriceable, thin = [], 0, 0, 0
    with matched.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            scanned += 1
            p = m.get("fair_prob_over")
            # line_match is the whole reason this number means anything.
            if p is None or not m.get("line_match") or m.get("one_sided"):
                continue

            # STANDARD TIER ONLY, and this is not a preference.
            #
            # `edge` and every EV below are computed against POWER_MULT, the
            # standard payout. A demon or goblin pays a DIFFERENT multiplier
            # which is not in the feed at all -- `adjusted_odds` is a boolean
            # flag, confirmed against the raw payloads. Pricing a demon at the
            # standard 6x is not an approximation, it is a different question.
            #
            # The first build of this scan did exactly that and recommended a
            # 3-pick at +416% EV: three demon UNDERs at 0.5 stolen bases, which
            # the book correctly called ~94% and PrizePicks would never pay 6x
            # for. Every one of those legs is a real probability; the multiplier
            # attached to it was fiction.
            if (m.get("pp_tier") or "standard") != "standard":
                unpriceable += 1
                continue

            # One book is a quote, not a consensus. It cannot be checked
            # against anything, and dispersion -- the signal that catches a
            # stale or mispriced book -- is undefined for a single source.
            if (m.get("n_books") or 0) < 2:
                thin += 1
                continue

            side, prob = ("over", p) if p >= 0.5 else ("under", 1.0 - p)
            rows.append({
                "player": m.get("player"), "league": m.get("league"),
                "stat": m.get("pp_stat"), "line": m.get("pp_line"),
                "tier": m.get("pp_tier"), "side": side, "prob": prob,
                "edge": prob - bar, "n_books": m.get("n_books"),
                "dispersion": m.get("dispersion"), "team": m.get("player_team"),
            })

    rows.sort(key=lambda r: -r["edge"])
    clears = [r for r in rows if r["edge"] > 0]
    res = {
        "scanned_at": st.st_mtime, "age_seconds": time.time() - st.st_mtime,
        "n_scanned": scanned, "n_priceable": len(rows), "leg_bar": bar,
        "n_unpriceable": unpriceable, "n_thin": thin,
        "singles": rows[:top],
        "singles_note": (
            f"{len(clears)} of {len(rows):,} priceable legs clear the "
            f"{bar:.1%} a 3-pick needs. Edge is measured against THAT, not "
            f"50% -- three 50% legs at 6x return 0.75. "
            f"Excluded: {unpriceable:,} demon/goblin (multiplier is not in the "
            f"feed, so EV is not computable) and {thin:,} single-book quotes."),
        # Built from the best legs available, NOT only from those clearing the
        # bar. On a night when nothing clears -- which is most nights -- an
        # empty card says "no data" when the truth is "here is the best
        # possible entry and it loses 23%". The EV field carries that.
        "slips": _best_slips(rows[:16]),
        "slips_note": (
            "Two shapes per size. `spread` is one leg per team, which the "
            "archive measures as genuinely independent (opponent lift 0.996). "
            "`stacked` puts n-1 legs on one team, where the measured lift is "
            "1.064 per pair -- correlation RAISES the joint for an "
            "all-must-hit entry, and also raises variance the payout does not "
            "pay for."),
        "correlations": _correlation_block(),
        "measured": _measured_block(),
    }
    _recs_cache = (sig, res, time.time())
    return res


def _best_slips(clears: list[dict], sizes=(2, 3)) -> list[dict]:
    """Best entry per size, spread across teams and stacked on one.

    TWO CANDIDATES PER SIZE, because correlation cuts both ways and the
    archive now says by how much:

      spread   one leg per team. Measured opponent lift is 0.996, so these
               really are independent and the plain product is right.
      stacked  same-team legs. Measured lift 1.064 per pair, which RAISES the
               joint for an all-must-hit entry -- every leg has to land, and
               teammates land together when the team scores.

    The stacked version is not automatically better: it buys joint probability
    with variance the payout does not compensate, and PrizePicks requires two
    teams anyway. Both are offered with their EV so the trade is visible
    instead of assumed.
    """
    from batch_pickem.payouts import entry_multiplier
    from shared import correlations, payoutaudit

    out = []
    for n in sizes:
        mult = entry_multiplier(n, 0)
        if not mult:
            continue
        for shape, legs in (("spread", _pick_spread(clears, n)),
                            ("stacked", _pick_stacked(clears, n))):
            if len(legs) < n:
                continue
            j = correlations.joint(legs)
            cand = {"n_legs": n, "shape": shape, "mult": mult,
                    "joint": j["joint"], "independent": j["independent"],
                    "boost": j["boost"], "correlated_pairs": j["pairs"],
                    "ev": mult * j["joint"] - 1,
                    "ev_independent": mult * j["independent"] - 1,
                    "legs": legs}
            # `mult` is what POWER_MULT says this size pays. The account was
            # quoted that exact number on only 48% of its 3-picks, and two
            # identically-composed all-standard 3-picks came back 6.00x and
            # 5.50x -- so the headline EV assumes the best quote in a spread
            # this engine cannot predict. Price it across that spread too.
            cand["ev_band"] = payoutaudit.ev_band(j["joint"], n)
            out.append(cand)
    # Best first, and a shape that is strictly worse than its sibling still
    # appears -- seeing that stacking gained 7 points of EV and cost nothing
    # is the point of showing both.
    out.sort(key=lambda c: -c["ev"])
    return out


def _pick_spread(clears: list[dict], n: int) -> list[dict]:
    """Highest-edge legs, at most one per team: uncorrelated by construction."""
    picked, seen = [], set()
    for r in clears:
        key = (r["league"], r["team"])
        if key in seen:
            continue
        seen.add(key)
        picked.append(r)
        if len(picked) == n:
            break
    return picked


def _pick_stacked(clears: list[dict], n: int) -> list[dict]:
    """The best n-1 legs from one team, one per player, plus a leg elsewhere.

    PrizePicks requires at least two teams, so a pure stack is not placeable;
    this is the most correlated entry the rules allow.

    ONE LEG PER PLAYER, which this did not enforce. The board carries several
    stats for the same hitter, so `best_team[:n-1]` could quietly return two
    legs on one player -- a same_player pair, priced here at the coarse
    standard-tier lift of 1.337.

    That number is wrong in both directions at once. The true correlation
    between a hitter's Hits and Total Bases is mechanical and far above 1.337,
    so the joint is understated; and the pairwise product is least accurate
    exactly where correlation is strongest, so what it does capture is the
    least trustworthy. Worse, iteration 9 established there is no licence to
    use stat-pair detail for standard tier -- zero testable pairs -- so the
    engine cannot price a same-player double at all.

    A shape it cannot price is a shape it should not offer. `stacked` now means
    what its name says: distinct players on one team.
    """
    by_team: dict = {}
    for r in clears:
        by_team.setdefault((r["league"], r["team"]), []).append(r)

    def distinct_players(rows):
        seen, out = set(), []
        for r in rows:
            key = r.get("player_id") or r.get("player")
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
        return out

    # Pick the team with the most DISTINCT players, not the most rows: a team
    # with six legs across two players cannot fill a 4-stack.
    best_team = max((distinct_players(v) for v in by_team.values()),
                    key=len, default=[])
    if len(best_team) < n - 1:
        return []
    stack = best_team[:n - 1]
    key = (stack[0]["league"], stack[0]["team"])
    other = next((r for r in clears
                  if (r["league"], r["team"]) != key), None)
    return stack + [other] if other else []


HEALTH_TTL_S = 30.0
_health_cache: tuple = (None, 0.0)

# BATCH vs STREAM vs SERVICE -- three things that fail differently and were
# previously shown in one undifferentiated list.
#
#   batch    runs once, on a schedule, and is LATE if it has not run today.
#            Absence is the failure.
#   stream   holds a connection and should always be up. Its failure is
#            silence, measured in seconds since the last event, not "did it
#            run" -- a websocket that reconnected an hour ago and has since
#            delivered nothing looks identical to a healthy one from a run log.
#   service  a long-lived process that answers requests. It is either
#            listening or it is not.
#
# Judging a stream by "did it run today" says yes forever after one start, and
# judging a batch by "is the process alive" says no always. Same list, opposite
# meanings.
# Moved to shared.runlog so Grafana and Datasette can classify jobs too --
# they read SQLite directly and cannot call Python, so shared/views.py builds
# a CASE from the same dict. Two copies would drift, and the drift would show
# up as a job reading "batch" on one screen and "stream" on another.
from shared.runlog import JOB_KIND  # noqa: E402,F401

# A venue in the event log that has gone quiet for longer than this is not
# streaming, whatever its process says.
STREAM_QUIET_S = 900.0


def explore_url() -> str:
    """A Datasette link that actually opens from wherever the UI was opened.

    The first version pointed at <tailnet-host>:8790, which could never work:
    Datasette binds to localhost, and `tailscale serve` was proxying only / to
    the UI. Nothing was listening on 8790 off-box.

    It is now published as a PATH on the same tailnet hostname
    (`run.explore --setup-tailscale`), so the correct link is the UI's own base
    URL with /explore appended -- same host, same certificate, already
    authenticated by Tailscale.
    """
    return _proxied("/explore/board/graded_legs", 8790)


def dashboards_url() -> str:
    """Grafana, published at /grafana on the same hostname."""
    return _proxied("/grafana/d/algo-pipeline", 3000)


def _proxied(path: str, local_port: int) -> str:
    """A link that works from wherever the UI was opened.

    Off-box everything is one hostname and one certificate, with tailscale
    serve routing by path. On the box there is no proxy in front of anything,
    so the same service is a port on localhost. Getting this wrong ships a
    button that opens a connection error -- which the first Datasette link did,
    by pointing at <tailnet-host>:8790 where nothing was listening.
    """
    base = (getattr(AUTH, "base_url", None) or "").rstrip("/") if AUTH else ""
    if base:
        return f"{base}{path}"
    return f"http://127.0.0.1:{local_port}{path}"


def _health() -> dict:
    """Everything about whether the pipeline is working, in one payload.

    Three questions, in the order they matter:

      is it RUNNING   -- per-job age and status. A job that silently stopped
                         is the failure this whole layer exists for.
      is it WORKING   -- failures, and runs killed mid-flight, which nothing
                         else in the system can see.
      is it GROWING   -- row counts and freshness. A job can run, exit 0, and
                         write nothing; only the data says otherwise.
    """
    global _health_cache
    cached, at = _health_cache
    if cached is not None and (time.time() - at) < HEALTH_TTL_S:
        return cached

    from batch_pickem import daily
    from shared import (db, identity, linestore, outcomestore,  # noqa: F401
                        quotestore, runlog, views)

    con = db.connect()

    def _n(sql, *a):
        try:
            return con.execute(sql, a).fetchone()[0]
        except Exception:  # noqa: BLE001
            return None

    jobs = []
    for s in runlog.summary(days=14.0):
        last = runlog.last(s["job"]) or {}
        jobs.append({**s, "kind": JOB_KIND.get(s["job"], "batch"),
                     "last_status": last.get("status"),
                     "last_error": last.get("error"),
                     "last_metrics": last.get("metrics")})

    # Streams are judged on SILENCE, not on whether a process started. Asking
    # the event log is the only way to tell a live connection from one that
    # reconnected an hour ago and has delivered nothing since.
    streams = []
    for r in con.execute(
            "SELECT sport AS venue, COUNT(*) n, MAX(ingest_ts) newest "
            "FROM quotes GROUP BY sport ORDER BY newest DESC"):
        quiet = time.time() - (r["newest"] or 0)
        streams.append({"venue": r["venue"] or "?", "rows": r["n"],
                        "quiet_s": round(quiet, 1),
                        "live": quiet < STREAM_QUIET_S})

    # One row per SOCKET, not per venue -- see v_stream_health. The venue
    # table above reads "live" the moment any one of 30+ sports is busy, the
    # same blind spot run.doctor's check_collector names for itself: one busy
    # sport hides every silent one behind an aggregate.
    stream_sports = []
    board_age_h = None
    try:
        for r in con.execute("SELECT * FROM v_stream_health"):
            stream_sports.append({
                "sport": r["sport"], "rows": r["rows"], "closes": r["closes"],
                "refused": r["refused"], "resyncs": r["resyncs"],
                "useful_pct": r["useful_pct"], "age_m": r["age_m"],
            })
            board_age_h = r["board_age_h"]  # same value on every row
    except Exception:  # noqa: BLE001 -- a fresh install has no stream history yet
        pass

    def _age_h(sql):
        v = _n(sql)
        return round((time.time() - v) / 3600.0, 1) if v else None

    events = ROOT_DIR / "data" / "events"
    ev_mb = None
    try:
        ev_mb = round(sum(f.stat().st_size for f in events.rglob("*")
                          if f.is_file()) / 1e6, 1)
    except Exception:  # noqa: BLE001
        pass

    # The ledger, which is NOT the balance snapshot. Snapshots are written by
    # the live bridge and stay fresh with no signed-in session, so they hid a
    # daily batch that had been failing with NOT SIGNED IN for days.
    account = {}
    try:
        from shared import accountstore
        a = accountstore.stats()
        account = {
            "entries": a.get("entries"),
            "entries_age_h": round(a["entries_age_s"] / 3600, 1)
            if a.get("entries_age_s") is not None else None,
            "snapshot_age_h": round(a["snapshot_age_s"] / 3600, 1)
            if a.get("snapshot_age_s") is not None else None,
        }
    except Exception:  # noqa: BLE001
        pass

    res = {
        "generated_at": time.time(),
        "host": __import__("socket").gethostname(),
        "explore_url": explore_url(),
        "dashboards_url": dashboards_url(),
        "jobs": jobs,
        "streams": streams,
        "stream_sports": stream_sports,
        "stream_board_age_h": board_age_h,
        "account": account,
        "orphans": runlog.orphans(min_age_s=3600),
        "failures": [r for r in runlog.recent(60) if r["status"] == "failed"][:8],
        "data": {
            "graded_legs": _n("SELECT COUNT(*) FROM v_graded_legs"),
            "board_rows": _n("SELECT COUNT(*) FROM board"),
            "outcomes": _n("SELECT COUNT(*) FROM outcomes"),
            "closing_lines": _n("SELECT COUNT(*) FROM closing_lines"),
            "games": _n("SELECT COUNT(*) FROM games"),
            "players": _n("SELECT COUNT(*) FROM players"),
            "quotes": _n("SELECT COUNT(*) FROM quotes"),
            "identity_conflicts": _n("SELECT COUNT(*) FROM identity_conflicts"),
            "db_mb": db.db_mb(),
            "events_mb": ev_mb,
        },
        "freshness": {
            # The board is the input everything else derives from, and it is
            # the one that has actually gone stale in production.
            "board_age_h": round(daily._board_age_hours() or 0, 1)
            if daily._board_age_hours() is not None else None,
            "board_fresh": daily._board_fresh(),
            "outcomes_age_h": _age_h("SELECT MAX(ingest_ts) FROM outcomes"),
            "closing_age_h": _age_h("SELECT MAX(observed_ts) FROM closing_lines"),
        },
    }
    _health_cache = (res, time.time())
    return res


# In-play quotes go stale fast: the game moves under them. Measured on a live
# MLB pull, book quotes ran to a 20-minute median age with only 4% fresher than
# two minutes. Pre-game that is irrelevant; live it is the whole ball game.
LIVE_FRESH_S = 120.0
LIVE_STALE_S = 600.0


def _index_raw(rows: list[dict]) -> dict:
    """Index raw ParlayAPI rows keeping age and game time.

    index_props() returns BookLine objects, which carry neither -- fine
    pre-game, useless live, where how old a price is decides whether it means
    anything. It also drops in-play rows by design, which is precisely the set
    live betting needs.
    """
    from shared.feeds.parlayapi import normalize_market
    from shared.names import name_key

    out: dict = {}
    for r in rows:
        line = r.get("line")
        if line is None or not r.get("player"):
            continue
        if r.get("is_dfs_flat_payout"):
            continue          # PrizePicks/Underdog echoing back: circular
        market = normalize_market(r.get("market_key") or "", float(line))
        if not market:
            continue
        out.setdefault((name_key(r["player"]), market), []).append({
            "book": r.get("bookmaker", "?"),
            "line": float(line),
            "over_american": r.get("over_price"),
            "under_american": r.get("under_price"),
            "age_seconds": r.get("age_seconds"),
            "commence_time": r.get("commence_time"),
            "last_update": r.get("last_update"),
        })
    return out


# --------------------------------------------------------------- live store
#
# The websocket runs inside this process, on its own loop in a background
# thread, and keeps the newest quote per (player, market, line, book). The UI
# then prices legs from memory at zero cost and zero latency, instead of the
# 355-minute-old matched snapshot or a 9-credit fetch.
#
# Streams are started on demand for whatever leagues the slip actually needs,
# and stopped when nothing needs them, so an idle session holds no connections
# against the concurrent cap.

LIVE_TTL_S = 300.0        # a quote older than this is dropped, not shown
# The pick'em products this system is betting INTO. Quoting them back as a
# reference is circular no matter how their prices are shaped. Everything else
# is judged on whether it produces a two-sided price, not on its brand.
_CIRCULAR_BOOKS = frozenset({"prizepicks", "pick6"})
# How often to re-price an unchanged slip while streaming. Costs nothing --
# it re-reads memory -- and is what makes the panel track the market.
LIVE_REPRICE_S = 3.0
_live_lock = threading.Lock()
_live: dict[tuple, dict] = {}      # (name_key, market) -> {(line, book): quote}
_live_sports: dict[str, dict] = {}  # sport_key -> {"task":..., "ws":...}
_live_loop: "asyncio.AbstractEventLoop | None" = None
_live_thread: threading.Thread | None = None

# Quotes changed since the last flush to SQLite: (player_key, market, line, book)
_live_dirty: set[tuple] = set()
LIVE_FLUSH_S = 5.0
# How recently the store must have been WRITTEN for a warm start to count --
# ingest, not price age. The question is whether something was maintaining this
# store until moments ago, not whether the prices are fresh: a line no book has
# moved in an hour is still the current price, and a REST pull would return
# exactly it. Measured on one pull, quote ages ran 490s to 3535s.
WARM_MAX_AGE_S = 900.0
# Below this many usable rows the warm start is not a real seed; the REST pull
# that seeded MLB returned ~11,300, so a few hundred means a half-written store.
WARM_MIN_ROWS = 500


# Moved to shared/leagues.py -- run.stream needs the same rule to turn a board
# league into a sport key, and run/coverage_audit.py already held a second copy
# of the regex. Re-exported so existing callers here are unaffected.
from shared.leagues import base_league  # noqa: E402,F401


def _live_on_row(payload: dict, sport: str | None = None,
                 source_ts: float | None = None) -> None:
    """Record one streamed quote. Called from the websocket thread."""
    from shared.names import name_key

    from shared.feeds.parlayapi import normalize_market

    player, raw_market = payload.get("player"), payload.get("market")
    book, line = payload.get("book"), payload.get("line")
    if not player or not raw_market or not book or line is None:
        return          # game lines (h2h, totals) carry no player; not ours
    # What disqualifies a source is FLAT PAYOUT, not brand. PrizePicks pays a
    # fixed multiplier whatever the line, so quoting it back at itself is
    # circular. A two-sided American price is a priced market, whoever carries
    # it.
    #
    # Measured on this feed: Underdog sends 42 two-sided rows with 154 distinct
    # over-prices (-120/-125, -130/-115) -- that is their sportsbook product,
    # not the pick'em, and excluding it by name threw away the largest single
    # source of live WNBA quotes. Betr, by contrast, sent 70 rows and not one
    # two-sided: genuinely flat, and dropped by the two-sided requirement below
    # without needing a name at all.
    #
    # So: honour the per-row flag, keep only the pick'em products we are
    # actually betting against out by name, and require a two-sided quote --
    # which is what a devig needs anyway.
    if payload.get("is_dfs_flat_payout"):
        return
    if str(book).lower() in _CIRCULAR_BOOKS:
        return
    if payload.get("over_american") is None or \
            payload.get("under_american") is None:
        return          # one-sided: cannot be devigged, so it is not a price

    # NORMALISE THE MARKET KEY. parlay_ws is a generic producer and publishes
    # the feed's own key, which is right for it -- but the store is then keyed
    # on player_pts_rebs_asts while pricing looks up the canonical
    # player_points_rebounds_assists, and every lookup misses. The REST path
    # normalised and the stream did not, so the same leg priced one way and not
    # the other.
    market = normalize_market(raw_market, float(line))
    if not market:
        return          # a market we do not map; not an error, just not ours
    now = time.time()
    # The feed times the PRICE, `at` times US -- shared/envelope.py makes the
    # argument for keeping them apart. `price_age_s` is only a fallback, and a
    # poor one to keep verbatim: it is the age AT DELIVERY, so a row that then
    # sits in the store for ten minutes goes on reporting the age it arrived
    # with. Stored as an absolute source_ts, age is a subtraction against now
    # and stays correct however long the row sits.
    if source_ts is None:
        age = payload.get("price_age_s")
        source_ts = (now - float(age)) if age is not None else now

    pkey = name_key(player)
    key = (pkey, market)
    with _live_lock:
        _live.setdefault(key, {})[(float(line), book)] = {
            "book": book, "line": float(line),
            "over_american": payload.get("over_american"),
            "under_american": payload.get("under_american"),
            "source_ts": source_ts,
            "commence_time": payload.get("commence_time"),
            "player": player, "sport": sport,
            "at": now,
        }
        # Written to SQLite by the flusher rather than here: the seed alone
        # calls this 11,000 times in a loop, and a transaction each would turn
        # one REST pull into 11,000 commits on the websocket's own thread.
        _live_dirty.add((pkey, market, float(line), book))


def _flush_live(limit: int | None = None) -> int:
    """Write changed quotes through to SQLite. Returns rows written.

    Write-behind rather than write-through. The store in memory stays the hot
    path for pricing -- it is read per leg per side every three seconds -- and
    SQLite is its durable mirror, which is what lets a restart come back
    without paying for a REST reseed.
    """
    from shared import quotestore

    with _live_lock:
        if not _live_dirty:
            return 0
        keys = list(_live_dirty)
        if limit is not None and len(keys) > limit:
            keys, keep = keys[:limit], keys[limit:]
            _live_dirty.clear()
            _live_dirty.update(keep)
        else:
            _live_dirty.clear()
        rows = []
        for pkey, market, line, book in keys:
            q = _live.get((pkey, market), {}).get((line, book))
            if q is None:
                continue                # pruned between dirtying and flushing
            rows.append({**q, "market": market,
                         "player": q.get("player") or pkey})
    by_sport: dict[str | None, list[dict]] = {}
    for r in rows:
        by_sport.setdefault(r.get("sport"), []).append(r)
    n = 0
    for sport, rs in by_sport.items():
        n += quotestore.upsert(rs, sport)
    return n


def _flusher(stop: threading.Event) -> None:
    while not stop.wait(LIVE_FLUSH_S):
        try:
            _flush_live()
        except Exception as e:  # noqa: BLE001 -- persistence must not kill pricing
            print(f"[live] flush failed: {type(e).__name__}: {e}", flush=True)


def warm_live(sport: str) -> int:
    """Refill the in-memory store from SQLite. Free, and the point of the table.

    A restart used to lose the whole store and pay 3 credits x 3 books to pull
    it back from REST. That was tolerable when restarts were a development
    accident; it is not once the thing runs in a container, where a rebuild or
    a crash loop makes restarts routine and the quota is 1000 a month.
    """
    from shared import quotestore

    n = 0
    for q in quotestore.all_quotes(max_age_s=WARM_MAX_AGE_S):
        if sport and q.get("sport") and q["sport"] != sport:
            continue
        # `at` is set to now so the row survives LIVE_TTL_S, which gates on
        # ingest recency. Its real staleness is not hidden: age_seconds still
        # measures from source_ts, and the UI colours it red past ten minutes.
        key = (q["player_key"], q["market"])
        with _live_lock:
            _live.setdefault(key, {})[(float(q["line"]), q["book"])] = {
                "book": q["book"], "line": float(q["line"]),
                "over_american": q["over_american"],
                "under_american": q["under_american"],
                # None stays None: a quote whose pricing time was never
                # recorded must not acquire one by being reloaded.
                "source_ts": (time.time() - q["age_seconds"]
                              if q["age_seconds"] is not None else None),
                "commence_time": q["commence_time"],
                "player": q["player"], "sport": q["sport"],
                "at": time.time(),
            }
        n += 1
    return n


def _live_quotes(player: str, market: str) -> list[dict]:
    """Fresh streamed quotes for one player/market, newest state per book.

    `age_seconds` is derived here, against now, rather than read off the row.
    The feed's `price_age_s` used to be stored verbatim and handed to callers,
    which froze it at delivery: a quote sitting in the store for ten minutes
    still reported the age it arrived with, in the one column the live UI says
    is the number that matters in play.

    Two clocks, and they answer different questions: `at` is ingest, and gates
    the TTL below, while `age_seconds` is how long ago the BOOK set the price.
    """
    from shared.names import name_key

    now = time.time()
    with _live_lock:
        rows = list(_live.get((name_key(player), market), {}).values())
    return [{**r, "age_seconds": (now - r["source_ts"]
                                  if r.get("source_ts") is not None else None)}
            for r in rows if now - r["at"] <= LIVE_TTL_S]


def _live_book_detail(player: str, stat: str, league: str | None) -> list[dict]:
    """Per-book prices behind each rung, from the stream. Costs nothing.

    The snapshot rungs in `matched_latest.jsonl` carry only book NAMES -- the
    matcher medians the prices away before writing the row, so "who quotes
    this" could be answered and "at what odds" could not. The stream store
    keeps the raw two-sided American price per book, which is the number that
    separates three books agreeing on a price from one book quoting alone.

    Same shape as the per-rung `books` list the paid refresh builds, so the
    page renders both with one function.
    """
    from batch_pickem.league_markets import map_stat_for
    from shared.devig import devig_two_way

    market = map_stat_for((league or "").upper(), stat) if league else None
    if not market:
        return []

    per_line: dict[float, list[dict]] = {}
    for q in _live_quotes(player, market):
        po = None
        if q["over_american"] is not None and q["under_american"] is not None:
            try:
                po = devig_two_way(q["over_american"],
                                   q["under_american"]).prob_over
            except Exception:  # noqa: BLE001
                po = None
        age = q.get("age_seconds")
        per_line.setdefault(float(q["line"]), []).append({
            "book": q["book"], "p_over": po,
            "over_american": q["over_american"],
            "under_american": q["under_american"],
            "age_seconds": age,
            "one_sided": q["over_american"] is None or q["under_american"] is None,
            "stale": bool(age is not None and age > LIVE_STALE_S),
            "fresh": bool(age is not None and age <= LIVE_FRESH_S),
        })

    out = []
    for ln, bs in sorted(per_line.items()):
        ps = [b["p_over"] for b in bs if b["p_over"] is not None]
        med = statistics.median(ps) if ps else None
        for b in bs:
            # how far this book sits from its peers -- what marks a quote as an
            # outlier rather than a price. Meaningless against a single book.
            b["delta"] = (b["p_over"] - med if len(ps) > 1
                          and med is not None and b["p_over"] is not None
                          else None)
        bs.sort(key=lambda b: b["book"] or "")
        out.append({"book_line": ln, "p_over": med, "n_books": len(bs),
                    "dispersion": (max(ps) - min(ps)) if len(ps) > 1 else None,
                    "books": bs})
    return out


def _ensure_live_thread() -> None:
    global _live_loop, _live_thread
    if _live_thread and _live_thread.is_alive():
        return
    import asyncio as _a

    loop = _a.new_event_loop()

    def _run():
        _a.set_event_loop(loop)
        loop.run_forever()

    _live_loop = loop
    _live_thread = threading.Thread(target=_run, daemon=True,
                                    name="parlay-ws")
    _live_thread.start()


def seed_live(sport: str) -> int:
    """Fill the store from one REST pull, then let the stream maintain it.

    The websocket's initial_state carries only the LAST 500 props for a sport
    -- measured, exactly 500 -- and after that only props whose price CHANGES
    are pushed. A line that is sitting still therefore never arrives: Kelsey
    Mitchell's DraftKings points line was on the board and visible in the app
    while the stream had sent 90 DraftKings rows, none of them hers.

    Snapshot plus deltas is how this project already handles Kalshi order books
    (see prediction/book.py). One /props pull is 3 credits per book, spent once
    per sport per session against a million-credit budget, and the stream keeps
    it current for nothing thereafter.
    """
    from batch_pickem.match import DAILY_BOOKS
    from shared.feeds.parlayapi import ParlayClient

    n = 0
    try:
        c = ParlayClient()
        for b in DAILY_BOOKS:
            try:
                rows = c.props(sport, b)
            except Exception as e:  # noqa: BLE001
                print(f"[live] seed {sport}/{b} failed: "
                      f"{type(e).__name__}: {str(e)[:80]}", flush=True)
                continue
            for r in rows:
                _live_on_row({
                    "player": r.get("player"), "market": r.get("market_key"),
                    "book": r.get("bookmaker"), "line": r.get("line"),
                    "over_american": r.get("over_price"),
                    "under_american": r.get("under_price"),
                    "price_age_s": r.get("age_seconds"),
                    "commence_time": r.get("commence_time"),
                    "is_dfs_flat_payout": r.get("is_dfs_flat_payout"),
                }, sport=sport)
                n += 1
    except Exception as e:  # noqa: BLE001 -- a failed seed must not stop the stream
        print(f"[live] seed {sport} failed: {type(e).__name__}: {e}", flush=True)
    print(f"[live] seeded {sport} with {n} rows from REST", flush=True)
    return n


def start_live(sport: str) -> None:
    """Subscribe to a sport's stream if not already running."""
    if sport in _live_sports:
        return
    _ensure_live_thread()
    from prediction.parlay_ws import ParlayWS

    class _Sink:
        """Minimal bus stand-in: hand each row straight to the store.

        The real Bus is for multi-consumer fan-out with backpressure. Here
        there is exactly one consumer in the same process, so a callback keeps
        the hot path short -- and, importantly, unbounded: nothing queues up to
        be drained late and mistaken for current.
        """
        def publish(self, env):
            try:
                if env.kind == "quote":
                    # env.source_ts is the feed's own last_update WHEN IT SENT
                    # ONE -- and `envelope.make` defaults it to ingest_ts when
                    # it did not, so it is never None and a quote the book
                    # never timestamped reads as priced this instant. Equal
                    # stamps therefore mean "not timestamped", not "zero
                    # latency": fall back to price_age_s, which ParlayAPI does
                    # send per row.
                    src = getattr(env, "source_ts", None)
                    if src is not None and src >= getattr(env, "ingest_ts", 0):
                        src = None
                    _live_on_row(env.payload, sport=sport, source_ts=src)
            except Exception:
                pass

    ws = ParlayWS(sport, bus=_Sink())
    fut = asyncio.run_coroutine_threadsafe(ws.run(), _live_loop)
    _live_sports[sport] = {"ws": ws, "future": fut, "started": time.time(),
                           "seeded": 0}
    print(f"[live] streaming {sport}", flush=True)

    # Seed off-thread: the REST pull takes seconds and must not block the
    # render that asked for the stream.
    def _seed():
        from shared import quotestore

        # Warm from SQLite first. A restart used to lose the whole store and
        # pay 3 credits x 3 books to pull back prices it had held moments
        # earlier -- affordable as a development accident, not as the routine
        # cost of a container rebuild.
        warmed = warm_live(sport)
        held = quotestore.sport_coverage(WARM_MAX_AGE_S).get(sport, 0)
        if warmed >= WARM_MIN_ROWS:
            _live_sports[sport]["warmed"] = warmed
            _live_sports[sport]["seeded"] = 0
            print(f"[live] warmed {sport} with {warmed} rows from the store "
                  f"-- no REST seed, 0 credits", flush=True)
            return
        if warmed:
            print(f"[live] store held only {warmed} rows for {sport} "
                  f"({held} written recently); seeding from REST", flush=True)
        _live_sports[sport]["warmed"] = warmed
        _live_sports[sport]["seeded"] = seed_live(sport)

    threading.Thread(target=_seed, daemon=True,
                     name=f"seed-{sport}").start()


def live_tracked(limit: int = 60) -> list[dict]:
    """What the stream is currently quoting. Diagnostics, not pricing.

    The store lives in the server process, so "is this player streaming?" is
    otherwise unanswerable from outside -- which made the swap test unable to
    pick a player it knew would be covered.
    """
    now = time.time()
    out = []
    with _live_lock:
        items = list(_live.items())
    for (nk, market), rows in items:
        fresh = [r for r in rows.values() if now - r["at"] <= LIVE_TTL_S]
        two = [r for r in fresh if r["over_american"] is not None
               and r["under_american"] is not None]
        if not two:
            continue
        out.append({"player_key": nk, "market": market,
                    "lines": sorted({r["line"] for r in two}),
                    "books": sorted({r["book"] for r in two}),
                    "min_age": min((now - r["source_ts"] for r in two
                                    if r.get("source_ts") is not None),
                                   default=None)})
        if len(out) >= limit:
            break
    return out


def why_no_price(player: str, stat: str, line: float) -> dict:
    """Every step of the live-pricing path for one leg, with its result."""
    from batch_pickem.league_markets import map_stat_for
    from batch_pickem.pushes import exact_side_prob
    from shared.devig import devig_two_way
    from shared.names import name_key

    out: dict = {"player": player, "stat": stat, "line": line,
                 "name_key": name_key(player)}
    league = _league_for(player, stat, line)
    out["league"] = league
    out["is_period"] = bool(re.search(r"\d(H|Q|P)$|SZN$", (league or "").upper()))
    market = map_stat_for((league or "").upper(), stat) if league else None
    out["market"] = market
    if not market:
        out["stopped_at"] = ("no market mapping for this league/stat"
                             if league else "no league resolved")
        return out

    out["books_in_store"] = sorted({
        r["book"] for rows in _live.values() for r in rows.values()})
    quotes = _live_quotes(player, market)
    out["live_quotes"] = len(quotes)
    out["quotes"] = [{"book": q["book"], "line": q["line"],
                      "over": q["over_american"], "under": q["under_american"],
                      "age_s": q["age_seconds"]} for q in quotes]
    if not quotes:
        with _live_lock:
            same_player = sorted({m for (nk, m) in _live if nk == name_key(player)})
        out["other_markets_for_player"] = same_player
        out["stopped_at"] = "store holds nothing for this (player, market)"
        return out

    per_line: dict[float, list[float]] = {}
    for q in quotes:
        if q["over_american"] is None or q["under_american"] is None:
            continue
        try:
            po = devig_two_way(q["over_american"], q["under_american"]).prob_over
        except Exception as e:  # noqa: BLE001
            out.setdefault("devig_errors", []).append(str(e)[:80])
            continue
        if po is not None and 0 < po < 1:
            per_line.setdefault(q["line"], []).append(po)
    out["rungs"] = {str(k): [round(x, 4) for x in v] for k, v in per_line.items()}
    if not per_line:
        out["stopped_at"] = "no two-sided quote could be devigged"
        return out

    import statistics as _s
    rung = {ln: _s.median(ps) for ln, ps in per_line.items()}
    tried = []
    for bl in sorted(rung, key=lambda x: abs(x - line)):
        p = exact_side_prob(line, "over", bl, rung[bl], stat)
        tried.append({"book_line": bl, "p_over_at_rung": round(rung[bl], 4),
                      "prices_the_pp_line": p is not None,
                      "result": None if p is None else round(p, 4)})
        if p is not None:
            out["priced"] = True
            out["p_over"] = round(p, 4)
            out["from_line"] = bl
            break
    out["attempts"] = tried
    if not out.get("priced"):
        out["stopped_at"] = ("no rung can price this line -- "
                             f"have {sorted(rung)}, need {line}")
    return out


def priced_lineups(limit: int = 20) -> list[dict]:
    """Open entries, with the still-live legs priced against the book stream.

    Only the live legs are priced. A decided leg needs no probability, and
    showing a book price beside one invites reading it as still in play. `still_needed` is the product over the live legs, which is
    what the entry actually turns on now rather than what it was worth when it
    was placed.
    """
    from shared import accountstore

    out = []
    for entry in accountstore.open_lineups(limit):
        joint = 1.0
        unpriced = 0
        for leg in entry["legs"]:
            if leg["status"] != "live":
                leg["prob"] = None
                continue
            priced = _price(leg.get("side") or "over", leg.get("player") or "",
                            leg.get("stat") or "",
                            float(leg["line"]) if leg.get("line") is not None else 0.0,
                            leg.get("league"))
            leg["prob"] = priced.prob
            leg["n_books"] = priced.n_books
            leg["book_line"] = priced.book_line
            leg["note"] = priced.note
            leg["books"] = _live_book_detail(leg.get("player") or "",
                                             leg.get("stat") or "",
                                             leg.get("league"))
            if priced.prob is None:
                unpriced += 1
            else:
                joint *= priced.prob
        entry["still_needed"] = None if (unpriced or entry["n_live"] == 0) else joint
        entry["unpriced_live_legs"] = unpriced
        # A missed leg kills the entry outright; say so rather than leaving a
        # probability on screen beside a dead ticket.
        entry["dead"] = entry["n_missed"] > 0
        out.append(entry)
    return out


def live_status() -> dict:
    from shared import quotestore

    with _live_lock:
        keys = len(_live)
        rows = sum(len(v) for v in _live.values())
        pending = len(_live_dirty)
    try:
        store = quotestore.stats()
    except Exception as e:  # noqa: BLE001 -- diagnostics must not throw
        store = {"error": f"{type(e).__name__}: {e}"}
    return {
        "sports": [{"sport": s, "connected": d["ws"].connected,
                    "frames": d["ws"].frames, "rows": d["ws"].rows,
                    "cap_hits": d["ws"].cap_hits,
                    # `seeded` is rows bought from REST, `warmed` rows read back
                    # free from SQLite. seeded=0 with warmed>0 is a restart that
                    # cost nothing, which is the whole point of the table.
                    "seeded": d.get("seeded", 0),
                    "warmed": d.get("warmed", 0)}
                   for s, d in _live_sports.items()],
        "players_tracked": keys, "quotes": rows,
        "store": store, "unflushed": pending,
    }


def _slip_multiplier(n_legs: int) -> tuple[float, str]:
    """The multiplier to price against, and where it came from.

    The DISPLAYED number wins over the table whenever it is known: this session
    already found the table saying 5.5x where the app paid 6.0x, and a promo
    entry paying 3.6x. Reading it off the page ends that guessing.
    """
    with _lock:
        m = _state.get("multiplier")
    if m:
        return float(m), "as displayed on the slip"
    t = POWER_MULT.get(n_legs)
    return (float(t), "from the measured payout table") if t else (0.0, "unknown")


def _fresh_verdict(legs: list[dict]) -> dict:
    """PLACE / PASS from the prices just fetched.

    Sides are usually unreadable from the page, so every side combination is
    priced and the BEST is reported -- clearly labelled as the best case, not
    as the entry you actually built. If a side is known it is used directly.
    """
    import itertools

    from batch_pickem.pushes import LegProbs, entry_ev

    n = len(legs)
    mult, mult_src = _slip_multiplier(n)
    unpriced = [l for l in legs
                if not (l.get("decomposition") or {}).get("over")
                and not (l.get("decomposition") or {}).get("over_bounds")]
    if unpriced or not n or not mult:
        return {"entry": None, "verdict": None,
                "verdict_why": (
                    f"{len(unpriced)} of {n} legs have no fresh book price, so "
                    f"an entry EV cannot be computed. A missing leg is unknown, "
                    f"not a coin flip." if unpriced else
                    "no multiplier known for this entry size")}

    with _lock:
        known = {(l.get("player"), l.get("stat")): l.get("side")
                 for l in (_state.get("legs") or [])}

    def leg_probs(l: dict, side: str, edge: str) -> LegProbs | None:
        """`edge` picks the optimistic or pessimistic end of a bounded leg."""
        d = l.get("decomposition") or {}
        push = (d.get("push") or {}).get("prob", 0.0) or 0.0
        if side in d:
            p = d[side]["prob"]
        else:
            b = d.get(f"{side}_bounds")
            if not b:
                return None
            p = b["high"] if edge == "high" else b["low"]
        return LegProbs(p, push, max(0.0, 1.0 - p - push))

    bounded = any((l.get("decomposition") or {}).get("over_bounds")
                  and not (l.get("decomposition") or {}).get("over")
                  for l in legs)

    def price(combo, edge):
        lps = []
        for l, side in zip(legs, combo):
            fixed = known.get((l.get("player"), l.get("stat")))
            if fixed and fixed != side:
                return None
            lp = leg_probs(l, side, edge)
            if lp is None:
                return None
            lps.append(lp)
        res = entry_ev(lps)
        base = POWER_MULT.get(n, mult)
        payout = res["payout"] * (mult / base if base else 1.0)
        joint = 1.0
        for lp in lps:
            joint *= lp.win
        return {"combo": list(combo), "ev": payout - 1.0, "payout": payout,
                "joint": joint, "push_any": res["push_any"], "mult": mult,
                "mult_source": mult_src,
                "breakeven": (1.0 / joint) if joint > 0 else None,
                "per_leg_bar": (1.0 / mult) ** (1.0 / n) if mult > 0 else None}

    best = None
    for combo in itertools.product(("over", "under"), repeat=n):
        # Rank on the OPTIMISTIC end: if even the best case fails to clear, the
        # verdict is a confident PASS rather than a maybe.
        cand = price(combo, "high")
        if cand is None:
            continue
        if bounded:
            low = price(combo, "low")
            cand["ev_low"] = low["ev"] if low else None
            cand["ev_high"] = cand["ev"]
            cand["joint_low"] = low["joint"] if low else None
        if best is None or cand["ev"] > best["ev"]:
            best = cand

    if best is None:
        return {"entry": None, "verdict": None,
                "verdict_why": "no side combination could be priced"}

    n_free = sum(1 for l in legs
                 if not known.get((l.get("player"), l.get("stat"))))
    sides_known = n_free == 0
    # A live entry priced on quotes minutes old is not a verdict worth acting
    # on, however good the number looks.
    ages = [q.get("min_age") for l in legs for q in (l.get("quotes") or [])
            if q.get("min_age") is not None]
    freshest = min(ages) if ages else None
    live = any(l.get("live") for l in legs)
    # With a bounded leg the verdict is only decisive when BOTH ends agree.
    lo_ev = best.get("ev_low")
    if bounded and lo_ev is not None and (lo_ev > 0) != (best["ev"] > 0):
        verdict = "UNCLEAR"
    else:
        verdict = "PLACE" if best["ev"] > 0 else "PASS"

    return {
        "entry": best,
        "verdict": verdict,
        "bounded": bounded,
        "bounded_why": (
            "one leg has no book at its exact line, so its probability is "
            "constrained by the neighbouring rungs rather than measured "
            "(P(over) falls as the line rises). The EV is a range; the verdict "
            "only commits when both ends agree. A one-sided constraint -- every "
            "book on the same side of the PrizePicks line -- leaves the other "
            "end open at 0% or 100%, which is why a range can be very wide."
            if bounded else None),
        "sides_known": sides_known,
        "freshest_quote_s": freshest,
        # Count only the sides actually left free. Some legs' sides DO read off
        # the page, and claiming "best of 4" when three are pinned overstates
        # how little is known.
        "verdict_why": (
            None if sides_known else
            f"{n_free} of {len(legs)} sides could not be read from the page, so "
            f"this is the best of {2 ** n_free} remaining combination(s), not "
            f"necessarily the one you built"),
        "stale_warning": (
            f"the freshest quote behind this is {freshest/60:.0f} minutes old "
            f"and the game is in play -- the number describes a game state that "
            f"has already moved"
            if live and freshest is not None and freshest > LIVE_FRESH_S else None),
    }


def refresh_slip() -> dict:
    """Fresh book prices for EVERY leg in the slip. SPENDS CREDITS.

    Fetches each distinct league ONCE and serves all its legs from that pull --
    two WNBA legs cost one league fetch, not two. Per-leg refreshing would have
    charged twice for identical data.
    """
    from batch_pickem.league_markets import map_stat_for
    from batch_pickem.match import DAILY_BOOKS
    from shared.feeds.parlayapi import ParlayClient, index_props
    from shared.names import name_key

    pre = preflight()
    print(f"[refresh] requested: {len(pre['legs'])} legs, "
          f"leagues={pre['leagues']}, ready={pre['ready']}, "
          f"cost={pre['credits']}", flush=True)
    if not pre["ready"]:
        print(f"[refresh] REFUSED: {pre['why']}", flush=True)
        return {"error": pre["why"] or "nothing in this slip can be refreshed",
                "preflight": pre}

    with _refresh_lock:
        c = ParlayClient()
        by_sport, errs, nrows, dropped, all_idx = {}, [], 0, {}, {}
        for sport in pre["leagues"]:
            rows = []
            for b in DAILY_BOOKS:
                try:
                    rows.extend(c.props(sport, b))
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{sport}/{b}: {type(e).__name__}: {str(e)[:90]}")
            nrows += len(rows)
            # Keep EVERY row, in play or not, with its age. Dropping in-play
            # rows is right for a pre-game report and exactly wrong here: a
            # live leg can only be priced by a live quote. Staleness is then
            # reported per quote rather than used as a reason to discard.
            by_sport[sport] = _index_raw(rows)
            dropped[sport] = 0

    out = []
    for l in pre["legs"]:
        if not l["ready"]:
            out.append({**l, "quotes": [], "books": [], "why": l.get("why")})
            continue
        idx = by_sport.get(l["sport_key"], {})

        # PER BOOK, not just the consensus. Which book posted what is the thing
        # that tells you whether an edge is real: three books within a cent is
        # a price, one book alone against two others is usually a broken quote,
        # and that distinction has produced several false signals here.
        from shared.devig import devig_two_way
        books = []
        for q in idx.get((name_key(l["player"]), l["market"]), []):
            po = None
            if q["over_american"] is not None and q["under_american"] is not None:
                try:
                    po = devig_two_way(q["over_american"],
                                       q["under_american"]).prob_over
                except Exception:
                    po = None
            age = q.get("age_seconds")
            books.append({
                **q, "p_over": po,
                "one_sided": q["over_american"] is None or q["under_american"] is None,
                "stale": bool(age is not None and age > LIVE_STALE_S),
                "fresh": bool(age is not None and age <= LIVE_FRESH_S),
            })
        books.sort(key=lambda b: ((b["line"] if b["line"] is not None else 0),
                                  b["book"] or ""))

        # aggregate to a rung per line, with the spread across books visible
        per_line: dict[float, list[dict]] = {}
        for b in books:
            if b["p_over"] is None or b["line"] is None:
                continue
            per_line.setdefault(float(b["line"]), []).append(b)

        quotes, rung = [], {}
        for ln, bs in sorted(per_line.items()):
            ps = [b["p_over"] for b in bs]
            med = statistics.median(ps)
            rung[ln] = med
            ages = [b["age_seconds"] for b in bs if b.get("age_seconds") is not None]
            quotes.append({
                "book_line": ln, "p_over": med, "n_books": len(bs),
                "dispersion": (max(ps) - min(ps)) if len(ps) > 1 else None,
                "min_age": min(ages) if ages else None,
                "median_age": statistics.median(ages) if ages else None,
                "books": [{"book": b["book"], "p_over": b["p_over"],
                           "over_american": b["over_american"],
                           "under_american": b["under_american"],
                           "age_seconds": b.get("age_seconds"),
                           "stale": b.get("stale"), "fresh": b.get("fresh"),
                           # how far this book sits from its peers, which is
                           # what marks a quote as an outlier rather than a price
                           "delta": (b["p_over"] - med) if len(bs) > 1 else None}
                          for b in bs],
            })

        # what the fresh rungs say about THIS PrizePicks line
        dec = {}
        from batch_pickem.pushes import exact_side_prob
        for side in ("over", "under"):
            for b in sorted(rung, key=lambda x: abs(x - l["line"])):
                p = exact_side_prob(l["line"], side, b, rung[b], l["stat"])
                if p is not None:
                    dec[side] = {"prob": p, "from_line": b,
                                 "n_books": len(per_line[b])}
                    break

        # No exact rung -- routine in play, where PrizePicks moves its line
        # faster than the books move theirs. The ladder still BOUNDS the answer:
        # P(over L) falls as L rises, so a rung below and a rung above pin it
        # between their two prices. That is a real constraint, not an
        # interpolation, and it is often tight enough to decide the entry.
        # Reported as an interval; nothing pretends to a point estimate.
        if "over" not in dec and rung:
            lo = max((b for b in rung if b < l["line"]), default=None)
            hi = min((b for b in rung if b > l["line"]), default=None)
            # Monotonicity gives a bound from whichever side exists. A rung
            # ABOVE the line bounds P(over) from below; a rung BELOW bounds it
            # from above. One-sided is weaker but often still decisive: it was
            # the only information available when both books sat above the
            # PrizePicks line, and it rules one side out outright.
            p_low = rung[hi] if hi is not None else 0.0
            p_high = rung[lo] if lo is not None else 1.0
            if p_high >= p_low:
                dec["over_bounds"] = {
                    "low": p_low, "high": p_high,
                    "from": [x for x in (lo, hi) if x is not None],
                    "one_sided": lo is None or hi is None,
                }
                dec["under_bounds"] = {
                    "low": 1 - p_high, "high": 1 - p_low,
                    "from": [x for x in (lo, hi) if x is not None],
                    "one_sided": lo is None or hi is None,
                }
        lo, hi = l["line"] - 0.5, l["line"] + 0.5
        if float(l["line"]).is_integer() and lo in rung and hi in rung:
            dec["push"] = {"prob": rung[lo] - rung[hi], "exact": True}
        why = None
        if not books:
            # Every row is kept now, so an empty result is a real absence.
            # Say whether the player is quoted on ANY market, which separates
            # "books have not posted him" from "wrong market mapping".
            any_market = [k for k in idx
                          if k[0] == name_key(l["player"])]
            if any_market:
                mk = sorted({k[1] for k in any_market})
                why = (f"books quote {l['player']} on {', '.join(mk[:5])}"
                       f"{'...' if len(mk) > 5 else ''} but not "
                       f"{l['market']!r}")
            elif l.get("early"):
                why = (f"no book has posted {l['player']} yet (game "
                       f"{str(l['start_time'])[:16]}); props usually go up on "
                       f"the morning of the game")
            else:
                why = f"no book quoted {l['player']} at all in this pull"
        out.append({**l, "quotes": quotes, "decomposition": dec,
                    "books": books, "n_book_rows": len(books), "why": why})

    # ---- EV from the FRESH prices ----
    #
    # The verdict card at the top of the page is computed from
    # matched_latest.jsonl, a pre-game snapshot. That is the right input for a
    # pre-game slip and the wrong one the moment a leg is in play: it prices a
    # game that has since moved. A fetch that returns live prices and then
    # leaves the verdict on stale numbers is worse than no fetch, so the
    # verdict is recomputed here from what was just pulled.
    verdict = _fresh_verdict(out)

    print(f"[refresh] done: {nrows} rows, {len(errs)} error(s), "
          f"quota_remaining={getattr(c.quota, 'remaining', None)}", flush=True)
    if verdict.get("entry"):
        e = verdict["entry"]
        print(f"[refresh] EV {e['ev']*100:+.1f}% at {e['mult']}x "
              f"({verdict.get('verdict')})", flush=True)
    for e in errs:
        print(f"[refresh]   {e}", flush=True)
    return {"legs": out, "credits_spent": pre["credits"],
            "quota_remaining": getattr(c.quota, "remaining", None),
            "books": DAILY_BOOKS, "leagues": pre["leagues"], "rows": nrows,
            "errors": errs, "fetched_at": time.time(), **verdict}


def refresh_books(player: str, stat: str, line: float, league: str | None) -> dict:
    """Pull FRESH book quotes for this leg's league. SPENDS CREDITS.

    ParlayAPI charges 3 credits per book per league against a ~1000/month
    budget, so this is never triggered by a click -- only by an explicit button,
    and it reports what it spent.
    """
    from batch_pickem.league_markets import map_stat_for
    from batch_pickem.match import DAILY_BOOKS
    from shared.feeds.parlayapi import ParlayClient, index_props
    from shared.names import name_key

    sport = _SPORT_KEY.get((league or "").upper())
    if not sport:
        return {"error": f"no ParlayAPI sport key for league {league!r}"}
    market = map_stat_for((league or "").upper(), stat)
    if not market:
        return {"error": f"no book market maps to the stat {stat!r}"}

    with _refresh_lock:                    # never two paid pulls at once
        c = ParlayClient()
        rows, errs = [], []
        for b in DAILY_BOOKS:
            try:
                rows.extend(c.props(sport, b))
            except Exception as e:  # noqa: BLE001
                errs.append(f"{b}: {type(e).__name__}: {str(e)[:80]}")
        idx = index_props(rows)

    quotes = []
    for bl in idx.get((name_key(player), market), []):
        po = bl.devigged_over()
        quotes.append({"book_line": bl.point, "p_over": po,
                       "book": getattr(bl, "book", None),
                       "over": getattr(bl, "over", None),
                       "under": getattr(bl, "under", None)})
    quotes.sort(key=lambda q: (q["book_line"] if q["book_line"] is not None else 0))
    return {"player": player, "stat": stat, "line": line, "league": league,
            "sport_key": sport, "market": market, "books": DAILY_BOOKS,
            "credits_spent": 3 * len(DAILY_BOOKS),
            "quota_remaining": getattr(c.quota, "remaining", None),
            "rows": len(rows), "quotes": quotes, "errors": errs,
            "fetched_at": time.time()}


def _worker(stop: threading.Event) -> None:
    """Re-price on a slip change, and on a timer while streaming.

    Watching the slip file alone was enough when prices came from a static
    snapshot. With a live stream the prices move underneath an unchanged slip,
    so a panel that only re-ran on a slip change would show the first quote it
    ever saw and then freeze -- which is worse than the snapshot, because it
    looks live.
    """
    last_mtime = None
    last_eval = 0.0
    while not stop.is_set():
        try:
            mt = SLIP_LATEST.stat().st_mtime if SLIP_LATEST.exists() else None
            now = time.time()
            streaming = any(d["ws"].connected for d in _live_sports.values())
            due = streaming and (now - last_eval) >= LIVE_REPRICE_S
            if mt != last_mtime or due:
                last_mtime = mt
                last_eval = now
                res = evaluate()
                with _lock:
                    _state.clear()
                    _state.update(res)
        except Exception as e:  # noqa: BLE001 -- the display must survive anything
            with _lock:
                _state.clear()
                _state.update({"status": "error",
                               "detail": f"{type(e).__name__}: {e}"})
        stop.wait(POLL_S)


# The page markup, styles and scripts moved to prediction/static/ when
# the UI became three pages. See STATIC_DIR and _ROUTES below.


AUTH = None     # set in main(); None means "loopback, no auth" for direct use
_BOUND_PORT = PORT   # the port actually bound, so /pair builds a URL that works

# The UI became three pages -- slip, recommendations, performance -- and 25KB of
# JavaScript in a Python string was already the wrong container for one. Assets
# live on disk now and are edited as HTML, CSS and JS.
STATIC_DIR = Path(__file__).resolve().parent / "static"
_ROUTES = {
    "/": "slip.html",
    "/recommendations": "recommendations.html",
    "/performance": "performance.html",
    "/coverage": "coverage.html",
    "/health": "health.html",
    "/ops": "ops.html",
    "/docs": "docs.html",
}
_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
          ".json": "application/json", ".ico": "image/x-icon"}


_MARKETS_CACHE: dict[str, tuple[float, dict]] = {}
_MARKETS_TTL_S = 900.0


def _sport_markets_cached(sport_key: str) -> dict:
    """One sport's market catalogue, cached briefly.

    Cached because a tap on the phone is cheap to repeat and the answer moves
    with the season, not the minute. 15 minutes keeps an idle browse from
    re-fetching 500 rows every time a row is collapsed and reopened.
    """
    hit = _MARKETS_CACHE.get(sport_key)
    if hit and (time.time() - hit[0]) < _MARKETS_TTL_S:
        return hit[1]

    from run.coverage_report import build  # noqa: F401  (shared normalisation)
    from shared.feeds.parlayapi import normalize_market
    from run.coverage_audit import sport_markets

    rows = sport_markets(sport_key)
    out = []
    for m in rows:
        raw = m.get("key")
        try:
            canon = normalize_market(raw, None)
        except Exception:  # noqa: BLE001
            canon = None
        books = m.get("bookmakers") or []
        out.append({
            "market_key": canon or raw,
            "feed_key": raw,
            "canonical": canon,
            "label": m.get("label"),
            "books": books,
            "n_books": len(books),
            "snapshots": m.get("total_snapshots") or 0,
        })
    out.sort(key=lambda m: -(m["snapshots"] or 0))
    res = {"sport_key": sport_key, "market_count": len(out), "markets": out}
    _MARKETS_CACHE[sport_key] = (time.time(), res)
    return res


def _daemon_age_s() -> float | None:
    """Seconds since the agent daemon last wrote its log, or None if never.

    The daemon logs on start and on every command, so a recent mtime means it
    is at least alive. Crude, but it is the difference between "queued, being
    worked on" and "queued, and nothing is running" -- which the page must not
    render identically.
    """
    p = STATIC_DIR.parent.parent / "data" / "logs" / "agent_daemon.log"
    if not p.exists():
        return None
    return time.time() - p.stat().st_mtime


def _static_path(rel: str) -> Path | None:
    """Resolve a /static/ request inside STATIC_DIR, or None.

    Resolved and then checked for containment rather than filtered for "..":
    a blocklist misses encodings, symlinks and Windows short names, whereas
    asking the OS where the path actually lands and refusing anything outside
    the directory cannot be talked around.
    """
    try:
        p = (STATIC_DIR / rel.lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    if p.is_file() and p.is_relative_to(STATIC_DIR.resolve()):
        return p
    return None

_PAIR_CSS = """
  :root{--bg:#f6f7f9;--fg:#14161a;--dim:#666e7a;--card:#fff;--line:#e2e5ea;
        --accent:#2f6feb;--bad:#b3261e}
  @media (prefers-color-scheme:dark){:root:not([data-theme=light]){
        --bg:#0f1115;--fg:#e8eaed;--dim:#9aa3af;--card:#171a20;--line:#262b33;
        --accent:#6f9dff;--bad:#ff6b5e}}
  *{box-sizing:border-box}
  body{margin:0;padding:24px;background:var(--bg);color:var(--fg);
       font:14px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
       display:flex;justify-content:center}
  .wrap{width:100%;max-width:420px}
  h1{font-size:16px;margin:0 0 4px}
  .sub{color:var(--dim);font-size:13px;margin-bottom:18px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;
        padding:18px;margin-bottom:14px}
  ol{margin:0;padding-left:18px}  li{margin-bottom:7px}
  code{background:var(--bg);border:1px solid var(--line);border-radius:5px;
       padding:1px 5px;font-size:12px}
  /* The QR keeps its own white plate: scanners want dark-on-light, and an
     inverted code fails to decode on many of them. */
  .qr{background:#fff;padding:12px;border-radius:10px;display:inline-block;
      line-height:0}
  .qr svg{width:100%;height:auto;max-width:260px;display:block}
  form{display:flex;gap:8px;margin-top:10px}
  input{flex:1;min-width:0;padding:9px 10px;border-radius:8px;
        border:1px solid var(--line);background:var(--bg);color:var(--fg);
        font:13px ui-monospace,SFMono-Regular,Menlo,monospace}
  button{padding:9px 14px;border-radius:8px;border:0;background:var(--accent);
         color:#fff;font-weight:600;cursor:pointer}
  .dim{color:var(--dim)}  .bad{color:var(--bad)}
  .note{font-size:12px;color:var(--dim);margin-top:10px}
"""

# Shown to a device that has no valid token. It must NOT contain the QR or the
# token: this page is served to whoever asked, which is the one audience that
# must not be handed the key. It can only say where the code is.
PAIR_PAGE = f"""<title>Pair this device</title><style>{_PAIR_CSS}</style>
<div class="wrap">
  <h1>This device isn't paired</h1>
  <div class="sub">The slip monitor is private to devices you've paired.</div>
  <div class="card">
    <ol>
      <li>Look at the terminal running <code>pickem_ui</code> on your
          computer â€” it printed a QR code at startup.</li>
      <li>Scan it with your phone's camera.</li>
      <li>You'll land straight in, and stay paired across restarts.</li>
    </ol>
    <div class="note">Can't see the terminal? Open
      <code>http://127.0.0.1:8789/pair</code> on the computer itself to show
      the code again.</div>
  </div>
  <div class="card">
    <div class="dim">Or paste the token from the terminal:</div>
    <form method="GET" action="/">
      <input name="t" placeholder="token" autocomplete="off"
             autocapitalize="off" autocorrect="off" spellcheck="false">
      <button type="submit">Pair</button>
    </form>
  </div>
</div>"""


def pair_page() -> str:
    """The QR, for a browser on the host machine. Never served off-machine."""
    from shared import lanauth

    if AUTH is None or not AUTH.enabled:
        return (f"<title>Pairing not needed</title><style>{_PAIR_CSS}</style>"
                "<div class='wrap'><h1>Pairing isn't on</h1><div class='sub'>"
                "This server is bound to loopback, so it's already private to "
                "this machine. Start it with <code>--host 0.0.0.0</code> to "
                "reach it from a phone.</div></div>")
    url = AUTH.url(_BOUND_PORT)
    svg = lanauth.qr_svg(url) or ""
    return f"""<title>Pair a device</title><style>{_PAIR_CSS}</style>
<div class="wrap">
  <h1>Scan to pair</h1>
  <div class="sub">The code carries the token, so scanning is all it takes.</div>
  <div class="card" style="text-align:center">
    <div class="qr">{svg or '<span class="bad">install segno for a QR</span>'}</div>
  </div>
  <div class="card">
    <div class="dim">Or open this on the device:</div>
    <div style="word-break:break-all;margin-top:6px"><code>{url}</code></div>
    <div class="note">Anyone who gets this link is paired. Rotate it with
      <code>--rotate-token</code>, which unpairs every device.</div>
  </div>
</div>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def _guard(self) -> bool:
        """True if the request may proceed. Otherwise a reply has been sent.

        Runs before every route, GET and POST alike. Putting it in one place
        rather than per-endpoint is deliberate: the next four pages will add
        routes, and a scheme where a new endpoint is public until someone
        remembers to protect it fails in exactly the direction that matters --
        `/api/refresh_all` spends credits.
        """
        if AUTH is None or not AUTH.enabled:
            return True
        from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

        u = urlparse(self.path)
        q = parse_qs(u.query)
        from_url = q.get("t", [None])[0]
        supplied = (from_url
                    or AUTH.cookie_token(self.headers.get("Cookie"))
                    or self.headers.get("X-Auth-Token"))
        if not AUTH.valid(supplied):
            # A JSON caller gets JSON; a browser gets a page that says what to
            # do next. The bare text this used to return was a dead end -- it
            # named the QR code without offering any way to act on it.
            if u.path.startswith("/api/"):
                return self._json({"error": "unauthorised",
                                   "how": "scan the QR the server printed, or "
                                          "open /pair on the host machine"}, 401)
            self._html(PAIR_PAGE, code=401)
            return False
        if from_url:
            # Swap the token for a cookie and redirect to the clean URL. A
            # token left in the address bar lingers in history and phone
            # autocomplete, and would ride along in any Referer sent later.
            q.pop("t", None)
            clean = urlunparse(("", "", u.path or "/", u.params,
                                urlencode(q, doseq=True), u.fragment))
            self.send_response(302)
            self.send_header("Location", clean or "/")
            self.send_header("Set-Cookie", AUTH.cookie_header())
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def _json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, page: str, code: int = 200):
        body = page.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path):
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         _TYPES.get(path.suffix, "application/octet-stream"))
        # no-store while this is under active development: a cached slip.js
        # from before an edit is a bug that looks like the edit not working.
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _client_is_local(self) -> bool:
        """True when the request came from this machine.

        Gates the page that renders the QR. Loopback already implies you are
        sitting at the machine, which is the same access the terminal banner
        assumes -- so showing the token there gives away nothing that was not
        already available. Serving it to anyone else would hand out the key.
        """
        from shared.lanauth import is_loopback
        return is_loopback((self.client_address or ("",))[0])

    def _args(self):
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(self.path).query)
        return {k: v[0] for k, v in q.items()}

    def do_POST(self):  # noqa: N802
        # Credit-spending lives behind POST so nothing can trigger it by
        # navigation, prefetch or a refresh of the page.
        if not self._guard():
            return
        if self.path.startswith("/api/instruct"):
            # Queue a typed instruction for the agent daemon. POST only, and
            # behind the same pairing token as everything else -- this is the
            # authenticated channel that ntfy cannot be, which is the whole
            # reason typed instructions come in here rather than over a topic.
            try:
                from shared import jobs
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                kind = str(body.get("kind") or "instruct")
                if kind == "restart":
                    # Text is required by the queue and irrelevant here, so it
                    # carries the reason rather than an instruction.
                    jid = jobs.enqueue("restart the daemon", source="ui",
                                       kind="restart")
                    return self._json({"ok": True, "id": jid})
                jid = jobs.enqueue(str(body.get("text", "")), source="ui")
                return self._json({"ok": True, "id": jid})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        try:
            if self.path.startswith("/api/refresh_all"):
                return self._json(refresh_slip())
            if self.path.startswith("/api/refresh"):
                a = self._args()
                return self._json(refresh_books(
                    a.get("player", ""), a.get("stat", ""),
                    float(a.get("line", 0)), a.get("league")))
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"{type(e).__name__}: {e}"})
        return self._json({"error": "not found"}, 404)

    def do_GET(self):  # noqa: N802
        # /pair is the one route ahead of the guard, and only from this
        # machine: its whole job is to show the token to someone who does not
        # have it yet, which the guard would otherwise make impossible.
        if self.path.startswith("/pair"):
            if not self._client_is_local():
                self._html(PAIR_PAGE, code=401)
                return
            self._html(pair_page())
            return
        if not self._guard():
            return
        if self.path.startswith("/api/ops"):
            try:
                from shared import jobs
                from run import watchdog
                return self._json({
                    "jobs": jobs.recent(15),
                    "findings": watchdog.run_checks(),
                    # Whether anything is listening. A queued instruction with
                    # no daemon running just sits there, and the page has to be
                    # able to say so rather than look like it is thinking.
                    "daemon_seen_s": _daemon_age_s(),
                })
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/health"):
            try:
                return self._json(_health())
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        if self.path.startswith("/api/recommendations"):
            try:
                res = _scan_recommendations()
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            # A shaped error rather than a 404 when there is no match data: the
            # page has to say "nothing scanned yet" rather than "not
            # reachable", which look identical from a browser and mean very
            # different things.
            return self._json(res, 200 if "error" not in res else 501)
        if self.path.startswith("/api/sport_markets"):
            # Fetched live rather than baked into the report: there are 343
            # sports and the four configured ones alone list 1,771 markets, so
            # including every sport's catalogue would be a multi-megabyte file
            # rebuilt daily to answer a question asked about one sport at a
            # time. /props/markets is free, so on-demand costs nothing.
            try:
                key = self._args().get("key", "")
                if not key or not re.fullmatch(r"[a-z0-9_]+", key):
                    return self._json({"error": "bad sport key"}, 400)
                return self._json(_sport_markets_cached(key))
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/coverage"):
            # Served from the file the report job writes, not rebuilt per
            # request: building it walks the whole board and calls the feed
            # once per sport, which is far too heavy for a page load.
            try:
                p = STATIC_DIR.parent.parent / "data" / "coverage_report.json"
                if not p.is_file():
                    return self._json(
                        {"error": "no report yet -- run "
                                  "`python -m run.coverage_report`"}, 404)
                return self._json(json.loads(p.read_text(encoding="utf-8")))
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/lineups"):
            try:
                return self._json({"lineups": priced_lineups()})
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/performance"):
            try:
                from shared import accountstore
                rng = self._args().get("range", "30d")
                from shared import behavior, perfstats, payoutaudit
                return self._json({
                    **accountstore.performance(rng),
                    # The analysis, alongside the money. Deliberately NOT
                    # windowed by `rng`: a confidence interval computed over
                    # "last 7 days" of parlays is a number with no content,
                    # and letting the range picker shrink the sample invites
                    # finding a window where the record looks good.
                    "insights": {
                        "summary": perfstats.summary(),
                        "verdict": perfstats.verdict(),
                        "reconcile": perfstats.reconcile(),
                        "cumulative": perfstats.cumulative(),
                        "streaks": perfstats.streaks(),
                        "by_size": perfstats.by("size"),
                        "by_sport": perfstats.by("sport"),
                        # ROI by hour placed, WITH the test that tries to
                        # kill it -- 17:00 is when the unattended scan runs
                        # and its entries look far better than the rest.
                        "by_hour": perfstats.by_hour(),
                        "bankroll": perfstats.bankroll(),
                        # Whether the multiplier every EV on this site is
                        # computed with is the one the app actually quotes.
                        "payout": payoutaudit.stats(),
                        "leg_gap": accountstore.missing_legs(),
                        # How the betting behaved, as opposed to how it did.
                        "behavior": behavior.summary(),
                        # The account balance after every ledger row -- the
                        # only bankroll record that is not an inference.
                        "credit": accountstore.credit_stats(),
                        "credit_series": accountstore.credit_series(300),
                    },
                    "ranges": [{"key": k, "label": accountstore.RANGE_LABELS[k]}
                               for k in accountstore.RANGES],
                    # Derived from the data, so the dropdown offers exactly
                    # the months that exist and grows when an older one is
                    # fetched. A hardcoded twelve would offer ten that return
                    # nothing, which reads as a broken filter.
                    "months": accountstore.months(),
                    "transactions": accountstore.transactions(rng),
                    "coverage": accountstore.ledger_coverage(),
                    "account": accountstore.pnl().get("account"),
                    "stats": accountstore.stats(),
                })
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/account"):
            try:
                from shared import accountstore
                return self._json({**accountstore.pnl(),
                                   "series": accountstore.balance_series(200),
                                   "stats": accountstore.stats()})
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/slip"):
            with _lock:
                return self._json(_state)
        if self.path.startswith("/api/why"):
            # Trace the live-pricing path for one leg, step by step. "No price"
            # can come from the league lookup, the market mapping, an empty
            # store or a line that no rung can price -- and from outside the
            # process they are indistinguishable.
            a = self._args()
            try:
                return self._json(why_no_price(
                    a.get("player", ""), a.get("stat", ""),
                    float(a.get("line", 0))))
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/live"):
            return self._json({**live_status(), "tracked": live_tracked()})
        if self.path.startswith("/api/preflight"):
            try:
                return self._json(preflight())
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/detail"):
            a = self._args()
            try:
                return self._json(leg_detail(a.get("player", ""),
                                             a.get("stat", ""),
                                             float(a.get("line", 0))))
            except Exception as e:  # noqa: BLE001
                return self._json({"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/api/"):
            # Anything else under /api/ is an error, not the page. Without this
            # a GET to /api/refresh returned 200 and the HTML, which made the
            # POST-only rule look weaker than it is -- no credits could ever be
            # spent that way, but a caller could not tell that from the reply.
            return self._json({"error": "unknown endpoint; /api/refresh is POST"},
                              404)

        from urllib.parse import urlparse
        path = urlparse(self.path).path
        if path.startswith("/static/"):
            f = _static_path(path[len("/static/"):])
            if f is None:
                return self._json({"error": "not found"}, 404)
            return self._file(f)

        page = _ROUTES.get(path.rstrip("/") or "/")
        if page is None:
            return self._json({"error": "not found"}, 404)
        f = STATIC_DIR / page
        if not f.is_file():
            return self._json(
                {"error": f"{page} is missing from {STATIC_DIR.name}/"}, 500)
        return self._file(f)

    def log_message(self, *a):  # keep the console for slip events only
        pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    global AUTH
    from shared import lanauth

    ap = argparse.ArgumentParser(description="live slip monitor")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--host", default=HOST,
                    help="bind address; 0.0.0.0 to reach it from a phone. "
                         "Anything but loopback turns token auth on.")
    ap.add_argument("--no-auth", action="store_true",
                    help="serve a non-loopback bind with NO token. This puts "
                         "your positions and the credit-spending endpoints on "
                         "the network for anyone to use.")
    ap.add_argument("--auth", action="store_true",
                    help="force token auth ON even when bound to loopback. "
                         "REQUIRED behind a reverse proxy such as `tailscale "
                         "serve`, where the bind is 127.0.0.1 but the page is "
                         "reachable by every device on the tailnet.")
    ap.add_argument("--rotate-token", action="store_true",
                    help="mint a new token, unpairing every device")
    ap.add_argument("--url-base", default=None,
                    help="public base URL a phone should use, e.g. "
                         "https://host.tailnet.ts.net -- used for the QR and "
                         "the pairing link when that differs from the bind "
                         "address (as it does behind `tailscale serve`)")
    args = ap.parse_args()

    # Auth follows the bind address, so exposing the UI cannot silently skip
    # it. --no-auth is the only way past, and it says what it costs.
    #
    # --auth exists because that heuristic has one blind spot: a reverse proxy.
    # `tailscale serve` forwards to 127.0.0.1, so the bind looks private while
    # every device on the tailnet can reach the page -- exposure with no
    # non-loopback bind to infer it from. Left to the heuristic, the setup that
    # makes the UI reachable from OUTSIDE the house is exactly the one that
    # would serve positions and the credit-spending POST with no token at all.
    global _BOUND_PORT
    _BOUND_PORT = args.port
    if args.auth and args.no_auth:
        raise SystemExit("--auth and --no-auth contradict each other")
    forced = True if args.auth else (False if args.no_auth else None)
    AUTH = lanauth.Auth(args.host, enabled=forced, base_url=args.url_base)
    if args.rotate_token:
        AUTH.rotate()
        print("[auth] token rotated; every paired device must scan again")

    stop = threading.Event()
    t = threading.Thread(target=_worker, args=(stop,), daemon=True)
    t.start()
    threading.Thread(target=_flusher, args=(stop,), daemon=True,
                     name="quote-flush").start()
    with Server((args.host, args.port), Handler) as srv:
        print(lanauth.banner(args.port, args.host, AUTH))
        print("keep `python -m prediction.pickem_bridge` running alongside this.")
        print("Ctrl-C to stop.")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            # A clean shutdown is the one restart whose quotes are worth the
            # most: flush what the last interval collected so the next start
            # warms instead of paying for a reseed.
            try:
                n = _flush_live()
                from shared import db
                db.checkpoint()
                print(f"[live] flushed {n} quotes on exit", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[live] final flush failed: "
                      f"{type(e).__name__}: {e}", flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()

