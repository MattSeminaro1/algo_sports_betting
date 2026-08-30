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


_SPORT_KEY = {"MLB": "baseball_mlb", "WNBA": "basketball_wnba",
              "NBA": "basketball_nba", "NFL": "americanfootball_nfl",
              "NHL": "icehockey_nhl", "WORLD CUP": "soccer_fifa_world_cup"}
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


_PERIOD_RE = re.compile(r"(\d(?:H|Q|P)|SZN|LIVE)$")


def base_league(league: str | None) -> str:
    """WNBA1H -> WNBA, NFLSZN -> NFL, MLBLIVE -> MLB.

    Which sport to STREAM and which leg to PRICE are different questions, and
    conflating them was why an all-period slip showed nothing at all: no leg
    mapped, so no stream ever started, so the page sat empty even though the
    feed was one call away.

    Streaming is free, so it is generous -- warm the base sport for anything on
    the slip. Pricing stays strict and still refuses period props, because a
    first-half line against a full-game market is a different event.
    """
    lg = (league or "").upper()
    return _PERIOD_RE.sub("", lg) or lg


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


PAGE = """<!doctype html>
<meta charset="utf-8"><title>Slip Monitor</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  :root{--bg:#f6f7f9;--fg:#14161a;--dim:#666e7a;--card:#fff;--line:#e2e5ea;
        --good:#0a7d3f;--bad:#b3261e;--warn:#8a6d00;--accent:#2f6feb}
  @media (prefers-color-scheme:dark){:root:not([data-theme=light]){
        --bg:#0f1115;--fg:#e8eaed;--dim:#9aa3af;--card:#171a20;--line:#262b33;
        --good:#38d17a;--bad:#ff6b5e;--warn:#e8b923;--accent:#6f9dff}}
  *{box-sizing:border-box}
  body{margin:0;padding:18px;background:var(--bg);color:var(--fg);
       font:14px/1.45 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
  h1{font-size:15px;margin:0 0 2px;letter-spacing:.02em}
  .sub{color:var(--dim);font-size:12px;margin-bottom:14px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:14px;margin-bottom:12px}
  .verdict{font-size:30px;font-weight:700;letter-spacing:.06em}
  .ev{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
  .good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
  .dim{color:var(--dim)}
  table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
  th{text-align:left;font-weight:600;font-size:11px;text-transform:uppercase;
     letter-spacing:.06em;color:var(--dim);padding:0 8px 6px 0;
     border-bottom:1px solid var(--line)}
  td{padding:8px 8px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
  tr:last-child td{border-bottom:0}
  .num{text-align:right;font-variant-numeric:tabular-nums}
  .pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
        border:1px solid var(--line)}
  .sel{background:var(--accent);color:#fff;border-color:transparent;font-weight:600}
  .grid{display:flex;gap:22px;flex-wrap:wrap}
  .kv{min-width:120px}.kv .k{font-size:11px;color:var(--dim);text-transform:uppercase;
      letter-spacing:.06em}.kv .v{font-size:17px;font-variant-numeric:tabular-nums}
  .banner{border-left:3px solid var(--warn);padding:8px 12px;margin-bottom:12px;
          background:var(--card);border-radius:0 8px 8px 0;font-size:13px}
  .note{font-size:11px;color:var(--dim)}
  .wrap{overflow-x:auto}
  tr.leg{cursor:pointer}
  tr.leg:hover td{background:color-mix(in srgb,var(--accent) 8%,transparent)}
  .detail{background:color-mix(in srgb,var(--accent) 5%,transparent)}
  .detail td{padding:12px 8px}
  button{font:inherit;font-size:12px;padding:5px 11px;border-radius:7px;
         border:1px solid var(--line);background:var(--card);color:var(--fg);
         cursor:pointer}
  button:hover{border-color:var(--accent)}
  button[disabled]{opacity:.5;cursor:default}
  .spend{border-color:var(--warn)}
  .mini{width:auto;font-size:12px;margin-top:8px}
  .mini th,.mini td{padding:3px 12px 3px 0;border:0}
  .bars{display:flex;gap:2px;align-items:flex-end;height:34px;margin-top:4px}
  .bars i{flex:1;background:var(--accent);opacity:.55;min-height:2px;border-radius:1px}
  .bars i.hit{opacity:1}
</style>
<h1>Slip Monitor</h1>
<div class="sub" id="sub">connecting…</div>
<!-- Bankroll, outside #root for the same reason the refresh card is: render()
     replaces #root every second and would wipe it. -->
<div id="acct"></div>
<!-- The refresh card lives OUTSIDE #root because render() replaces #root every
     second. It used to be rebuilt on every tick, which wiped "fetching…" and
     wiped the result a fraction of a second after it arrived -- so a click that
     worked looked like a click that did nothing. -->
<div class="card" id="rf">
  <button class="spend" id="rfb" disabled onclick="refreshAll()">Fetch fresh book prices</button>
  <span class="note" id="rfs"> · checking…</span>
  <div id="rfo"></div>
</div>
<div id="root"></div>
<script>
const pct = v => v==null ? "—" : (v*100).toFixed(1)+"%";
const sgn = v => (v>=0?"+":"")+(v*100).toFixed(1)+"%";
const am = v => v==null ? "—" : (v>0?"+"+v:""+v);
// Age is the number that decides whether an in-play quote means anything.
const ageTxt = s => s==null ? "—"
  : (s<90 ? s.toFixed(0)+"s" : (s<5400 ? (s/60).toFixed(0)+"m"
                                       : (s/3600).toFixed(1)+"h"));
// One rung's per-book prices: who posted what, and how far each sits from its
// peers. Shared by the free detail panel and the paid refresh.
function bookRows(q){
  let h="";
  q.books.forEach((b,i)=>{
    const dl = b.delta==null ? '<span class="dim">—</span>'
      : `<span class="${Math.abs(b.delta)>0.04?'bad':'dim'}">${sgn(b.delta)}</span>`;
    // Green under 2 min, red past 10.
    const ac = b.fresh?"good":(b.stale?"bad":"dim");
    if(i) h+=`<tr>`;
    h+=`<td>${b.book}</td><td>${am(b.over_american)}</td>
        <td>${am(b.under_american)}</td>
        <td>${b.p_over==null?'<span class="dim">one-sided</span>':pct(b.p_over)}</td>
        <td>${dl}</td>
        <td class="${ac}">${ageTxt(b.age_seconds)}</td></tr>`;
  });
  return h;
}
function render(d){
  const sub=document.getElementById("sub"), root=document.getElementById("root");
  if(d.status!=="ok"){
    sub.textContent = new Date().toLocaleTimeString();
    root.innerHTML = `<div class="card dim">${d.detail||d.status}</div>`;
    return;
  }
  const when = d.ts ? new Date(d.ts).toLocaleTimeString() : "—";
  sub.textContent = `slip read ${when} · ${d.n_legs} legs · `
    + (d.multiplier?`${d.multiplier}× displayed`:"multiplier unread");
  let h="";
  // The snapshot's age only matters for legs the stream is NOT covering.
  const lv=d.live||{};
  const streaming=(lv.sports||[]).filter(s=>s.connected);
  if(streaming.length){
    h += `<div class="banner" style="border-left-color:var(--good)">
      <b>streaming live</b> — ${streaming.map(s=>s.sport).join(", ")} ·
      ${lv.quotes||0} quotes on ${lv.players_tracked||0} players, free.
      Legs priced from the stream say so in their note.</div>`;
  } else if((lv.sports||[]).length){
    h += `<div class="banner">connecting to the live stream
      (${(lv.sports||[]).map(s=>s.sport).join(", ")})…</div>`;
  }
  if(d.stale && !streaming.length)
    h += `<div class="banner"><b>Book quotes are ${d.book_age_min} min old.</b>
     Pre-game prices do not describe a game already under way.</div>`;
  (d.warnings||[]).forEach(w=>{h+=`<div class="banner">${w}</div>`});
  if(d.combo) h += `<div class="banner">Sides not readable from the page — showing the
     <b>best</b> of ${1<<d.n_legs} combinations. Reload the extension for the real one.</div>`;

  const e=d.entry;
  // Only ONE verdict is ever shown. A fresh fetch supersedes the snapshot
  // entirely -- showing both meant two cards with the same labels and
  // different numbers, and no indication which one to act on.
  if(freshVerdict){
    h += `<div class="card"><div class="note dim">superseded by the fresh
      fetch below — that is the number to read</div></div>`;
  } else if(e){
    const good=e.ev>0;
    h += `<div class="card"><div class="grid">
      <div class="kv"><div class="k">verdict</div>
        <div class="verdict ${good?'good':'bad'}">${good?'PLACE':'PASS'}</div></div>
      <div class="kv"><div class="k">EV</div>
        <div class="ev ${good?'good':'bad'}">${sgn(e.ev)}</div></div>
      <div class="kv"><div class="k">P(all hit)</div><div class="v">${pct(e.joint)}</div></div>
      <div class="kv"><div class="k">breakeven</div>
        <div class="v">${e.breakeven?e.breakeven.toFixed(2)+"×":"—"}</div></div>
      <div class="kv"><div class="k">displayed</div>
        <div class="v">${d.multiplier?d.multiplier.toFixed(2)+"×":"—"}</div></div>
      <div class="kv"><div class="k">P(any push)</div><div class="v">${pct(e.push_any)}</div></div>
    </div></div>`;
  } else {
    h += `<div class="card"><span class="bad" style="font-weight:600">
      NO PRICE</span> — at least one leg has no usable book quote, so an entry EV
      cannot be computed. A missing leg is unknown, not 50/50.</div>`;
  }

  h += `<div class="card wrap"><table><thead><tr>
    <th>leg</th><th>stat</th><th class="num">line</th>
    <th class="num">MORE</th><th class="num">LESS</th>
    <th class="num">push</th><th class="num">bar</th><th>note</th>
    </tr></thead><tbody>`;
  const bar=d.bar;
  d.legs.forEach((l,i)=>{
    const chosen = l.side || (d.combo?d.combo[i]:null);
    const cell=(s)=>{
      const o=l.sides[s]||{}, on=(chosen===s);
      const c = o.conditional;
      const cls = c==null?"dim":(bar&&c>bar?"good":"bad");
      return `<td class="num"><span class="${on?'pill sel':''} ${cls}">${pct(c)}</span></td>`;
    };
    const push=l.sides.over&&l.sides.over.push;
    const note=(l.sides[chosen||"over"]||{}).note||"";
    const key=`${l.player}|${l.stat}|${l.line}`;
    h+=`<tr class="leg" data-key="${encodeURIComponent(key)}">
        <td><b>${l.player}</b></td><td>${l.stat}</td>
        <td class="num">${l.line}</td>${cell("over")}${cell("under")}
        <td class="num">${push?pct(push):"—"}</td>
        <td class="num dim">${bar?pct(bar):"—"}</td>
        <td class="note">${note}</td></tr>
        <tr class="detail" id="d-${i}" style="display:none"><td colspan="8"
          id="dc-${i}"><span class="dim">loading…</span></td></tr>`;
  });
  h+=`</tbody></table><div class="note" style="margin-top:8px">
     Click a leg for the full picture. Percentages are conditional on a decision
     being reached (pushes removed). Green clears the per-leg bar for this entry
     size; a push demotes the entry one size rather than refunding.</div></div>`;
  root.innerHTML=h;
  root.querySelectorAll("tr.leg").forEach((tr,i)=>{
    tr.onclick=()=>toggle(i, decodeURIComponent(tr.dataset.key));
  });
  // keep an expanded row open across the 1s refresh
  if(openLeg!=null && openHtml){
    const c=document.getElementById("dc-"+openLeg);
    if(c){ c.innerHTML=openHtml; document.getElementById("d-"+openLeg).style.display=""; }
  }
  // Preflight only when the SLIP changes. It was on the 1s render loop, which
  // re-asked every second for a slip that had not moved -- and each ask walked
  // the matched file per leg.
  //
  // The signature deliberately EXCLUDES the line. Live lines tick constantly --
  // one leg went 27.5 -> 28.5 -> 29.5 within minutes -- so keying on the line
  // meant the slip "changed" every few seconds and the fetched result was wiped
  // almost as soon as it appeared. Which players and stats are on the slip is
  // what decides whether a previous fetch still describes it.
  const sig=(d.legs||[]).map(l=>`${l.player}~${l.stat}`).join("|");
  const lineSig=(d.legs||[]).map(l=>`${l.line}`).join("|");
  if(sig!==preflightSig){
    preflightSig=sig;
    // different legs entirely, so a previous fetch is about something else
    if(!busy){
      refreshOut=null; freshVerdict=false;
      document.getElementById("rfo").innerHTML="";
    }
    updatePreflight();
  } else if(refreshOut && lineSig!==refreshLineSig && refreshLineSig!=null){
    // same legs, moved lines: keep the numbers but say they have drifted
    const n=document.getElementById("rfmoved");
    if(n) n.innerHTML=`<span class="warn">the line moved since this fetch `
      +`(now ${lineSig.split("|").join(", ")}) — refetch to reprice</span>`;
  }
}

// --- fresh book prices for the whole slip -------------------------------
let refreshOut=null, busy=false, preflightSig=null, lastPreflight=null;
let refreshLineSig=null;
// true once a fetch has produced a verdict, so the snapshot card stands down
let freshVerdict=false;

function applyPreflight(p){
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(!s||!b) return;
  if(!p.key_present){
    b.disabled=true; s.innerHTML=` · <span class="bad">${p.why}</span>`; return;
  }
  if(!p.ready){
    b.disabled=true;
    const bad=(p.legs||[]).filter(l=>!l.ready).map(l=>`${l.player}: ${l.why}`);
    s.innerHTML=` · <span class="warn">nothing refreshable${bad.length?" — "+bad.join("; "):""}</span>`;
    return;
  }
  b.disabled=false;
  const bad=(p.legs||[]).filter(l=>!l.ready);
  s.innerHTML=` · ${p.credits} credits — ${p.leagues.length} league(s) × `
    + `${p.books.length} books, one pull per league. Each pull is a whole `
    + `sport's props, so it takes a few seconds.`
    + (bad.length?`<div class="note warn">skipping ${bad.length} leg(s): `
        + bad.map(l=>`${l.player} — ${l.why}`).join("; ")+`</div>`:"")
    + (p.early_warning?`<div class="note warn">${p.early_warning}</div>`:"");
}

async function updatePreflight(){
  if(busy) return;
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(!s||!b) return;
  try{
    const p=await (await fetch("/api/preflight")).json();
    lastPreflight=p;
    applyPreflight(p);
  }catch(e){ s.textContent=" · preflight unavailable"; }
}

async function refreshAll(){
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(busy) return;
  // Spending is deliberate: confirm the cost before the call, so a stray click
  // cannot quietly consume credits.
  const cost=lastPreflight? lastPreflight.credits : "?";
  if(!confirm(`Fetch fresh book prices?\n\nThis spends ${cost} ParlayAPI `
             +`credits (3 per book per league).`)) return;
  busy=true; b.disabled=true;
  s.innerHTML=' · <b>fetching from books…</b>';
  document.getElementById("rfo").innerHTML="";
  try{
    const r=await fetch("/api/refresh_all",{method:"POST"});
    if(!r.ok){
      s.innerHTML=` · <span class="bad">HTTP ${r.status} from the server</span>`;
      busy=false; b.disabled=false; return;
    }
    const d=await r.json();
    if(d.error){
      s.innerHTML=` · <span class="bad">${d.error}</span>`;
      busy=false; b.disabled=false; return;
    }
    s.innerHTML=` · spent ${d.credits_spent} credits`
      + (d.quota_remaining!=null?`, <b>${d.quota_remaining}</b> left`:"")
      + ` · ${d.rows} rows · ${new Date().toLocaleTimeString()}`;
    let h="";
    // ---- verdict from the prices just fetched ----
    if(d.entry){
      const e=d.entry, good=e.ev>0;
      const cls=d.verdict==="PLACE"?"good":(d.verdict==="PASS"?"bad":"warn");
      const evTxt = (e.ev_low!=null && e.ev_low!==e.ev)
        ? `${sgn(e.ev_low)} … ${sgn(e.ev)}` : sgn(e.ev);
      h+=`<div class="card" style="margin-top:12px"><div class="grid">
        <div class="kv"><div class="k">verdict (fresh)</div>
          <div class="verdict ${cls}">${d.verdict}</div></div>
        <div class="kv"><div class="k">EV</div>
          <div class="ev ${cls}">${evTxt}</div></div>
        <div class="kv"><div class="k">P(all hit)</div><div class="v">${pct(e.joint)}</div></div>
        <div class="kv"><div class="k">breakeven</div>
          <div class="v">${e.breakeven?e.breakeven.toFixed(2)+"×":"—"}</div></div>
        <div class="kv"><div class="k">pays</div>
          <div class="v">${e.mult.toFixed(2)}×</div></div>
        <div class="kv"><div class="k">per-leg bar</div>
          <div class="v">${pct(e.per_leg_bar)}</div></div>
      </div>`;
      h+=`<div class="note">${e.mult_source}`
       + (e.push_any>0?` · P(any push) ${pct(e.push_any)}`:"")
       + (d.freshest_quote_s!=null?` · freshest quote ${d.freshest_quote_s<90
            ?d.freshest_quote_s.toFixed(0)+"s":(d.freshest_quote_s/60).toFixed(0)+"m"}`:"")
       + `</div>`;
      if(!d.sides_known)
        h+=`<div class="note warn">${d.verdict_why} — sides shown as `
          +`<b>${(e.combo||[]).map(s=>s==="over"?"MORE":"LESS").join(" / ")}</b></div>`;
      if(d.bounded_why)
        h+=`<div class="note warn">${d.bounded_why}</div>`;
      if(d.stale_warning)
        h+=`<div class="note bad">${d.stale_warning}</div>`;
      h+=`</div>`;
    } else if(d.verdict_why){
      h+=`<div class="card" style="margin-top:12px"><span class="bad"
          style="font-weight:600">NO VERDICT</span>
          <div class="note">${d.verdict_why}</div></div>`;
    }

    d.legs.forEach(l=>{
      const dec=l.decomposition||{};
      h+=`<div style="margin-top:14px"><b>${l.player}</b> · ${l.stat} ${l.line}
          <span class="note">${l.league||""} · ${l.n_book_rows||0} book quotes`
        + (l.live?` · <b class="warn">IN PLAY</b>`:"")+`</span>`;
      // Staleness is stated once, in the verdict card. Repeating the same
      // paragraph under every leg buried the numbers it was warning about --
      // the age column already carries it per quote, colour-coded.
      if(dec.over_bounds&&!dec.over){
        const ob=dec.over_bounds, ub=dec.under_bounds;
        const src = ob.one_sided
          ? `only book line(s) ${ob.from.join(", ")} — one-sided constraint`
          : `bounded by book lines ${ob.from.join(" and ")}`;
        h+=`<table class="mini"><tr><th>PrizePicks ${l.line}</th><th></th><th></th></tr>
            <tr><td>MORE</td><td><b>${pct(ob.low)}–${pct(ob.high)}</b></td>
              <td class="dim">${src}</td></tr>
            <tr><td>LESS</td><td><b>${pct(ub.low)}–${pct(ub.high)}</b></td>
              <td class="dim">no book at ${l.line} exactly</td></tr></table>`;
      }
      if(dec.over||dec.under){
        h+=`<table class="mini"><tr><th>PrizePicks ${l.line}</th><th></th><th></th></tr>`;
        if(dec.over)  h+=`<tr><td>MORE</td><td><b>${pct(dec.over.prob)}</b></td>
            <td class="dim">from book line ${dec.over.from_line}, ${dec.over.n_books} book(s)</td></tr>`;
        if(dec.push)  h+=`<tr><td>PUSH</td><td><b>${pct(dec.push.prob)}</b></td>
            <td class="dim">exact, from the straddling rungs</td></tr>`;
        if(dec.under) h+=`<tr><td>LESS</td><td><b>${pct(dec.under.prob)}</b></td>
            <td class="dim">from book line ${dec.under.from_line}, ${dec.under.n_books} book(s)</td></tr>`;
        h+=`</table>`;
      }
      if(!(l.quotes||[]).length){
        h+=`<div class="note warn">${l.why||"no book quoted this player/market"}</div></div>`;
        return;
      }
      // per-book detail: which book posted what, and how far each sits from
      // its peers -- a lone book against two others is usually a broken quote
      h+=`<table class="mini"><tr><th>line</th><th>book</th><th>over</th>
          <th>under</th><th>P(over)</th><th>vs median</th><th>age</th></tr>`;
      (l.quotes||[]).forEach(q=>{
        const disp = q.dispersion!=null
          ? ` <span class="${q.dispersion>0.03?'warn':'dim'}">±${(q.dispersion*100).toFixed(1)}c</span>` : "";
        h+=`<tr><td rowspan="${q.books.length}"><b>${q.book_line}</b>${disp}</td>`
         + bookRows(q);
      });
      h+=`</table></div>`;
    });
    if(d.errors&&d.errors.length) h+=`<div class="note bad">${d.errors.join("<br>")}</div>`;
    h+=`<div class="note">Live book prices, fetched just now. The leg table
        further down still shows the last daily match until it re-runs.</div>`;
    h=`<div class="note" id="rfmoved"></div>`+h;
    refreshOut=h;
    freshVerdict=!!d.entry;
    refreshLineSig=(d.legs||[]).map(l=>`${l.line}`).join("|");
    document.getElementById("rfo").innerHTML=h;
  }catch(e){
    // A thrown exception used to leave a blank panel, which read as "nothing
    // happened" when the fetch had in fact succeeded.
    s.innerHTML=` · <span class="bad">refresh failed: ${e}</span>`;
    document.getElementById("rfo").innerHTML=
      `<div class="note bad">the fetch returned but could not be rendered: `
      +`${e}. The data is at /api/refresh_all.</div>`;
  }
  busy=false; b.disabled=false;
}

let openLeg=null, openHtml=null;
async function toggle(i,key){
  const row=document.getElementById("d-"+i);
  if(openLeg===i){ row.style.display="none"; openLeg=null; openHtml=null; return; }
  if(openLeg!=null){ const p=document.getElementById("d-"+openLeg); if(p) p.style.display="none"; }
  openLeg=i; row.style.display="";
  const [player,stat,line]=key.split("|");
  const c=document.getElementById("dc-"+i);
  c.innerHTML='<span class="dim">analysing…</span>';
  const q=`player=${encodeURIComponent(player)}&stat=${encodeURIComponent(stat)}&line=${line}`;
  try{
    const d=await (await fetch("/api/detail?"+q)).json();
    openHtml=detailHtml(d,q,i); c.innerHTML=openHtml;
  }catch(e){ c.innerHTML='<span class="bad">detail failed</span>'; }
}

function detailHtml(d,q,i){
  if(d.error) return `<span class="bad">${d.error}</span>`;
  let h="";
  const dec=d.decomposition||{};
  h+=`<b>${d.player} — ${d.stat} ${d.line}</b>`
   + (d.league?` <span class="dim">· ${d.league}</span>`:"")+`<br>`;

  if(d.rungs&&d.rungs.length){
    h+=`<table class="mini"><tr><th>book line</th><th>P(over)</th><th>books</th>
        <th>dispersion</th><th>who</th></tr>`;
    d.rungs.forEach(r=>{
      const disp = r.dispersion!=null
        ? `<span class="${r.dispersion>0.03?'warn':''}">${(r.dispersion*100).toFixed(1)}c</span>`
        : '<span class="dim">—</span>';
      const who = (r.books&&r.books.length) ? r.books.join(", ")
        : '<span class="dim">—</span>';
      h+=`<tr><td>${r.book_line}</td><td>${pct(r.p_over)}</td>
          <td>${r.n_books}${r.one_sided?' <span class="warn">1-sided</span>':''}</td>
          <td>${disp}</td><td class="dim">${who}</td></tr>`;
    });
    h+=`</table><div class="note">snapshot from the last match. Dispersion over
        3c is flagged: books that far apart are not agreeing on a price.</div>`;
  } else h+=`<span class="dim">no book prices this player/stat</span><br>`;

  // What each book is posting, not just the median of them. The snapshot above
  // names its books but cannot show their odds -- the matcher medians them away
  // before writing the row -- so these come live off the stream, free.
  if(d.live_books&&d.live_books.length){
    h+=`<div style="margin-top:10px"><b>Odds by book</b>
        <span class="note">· live stream, no credits</span>
        <table class="mini"><tr><th>line</th><th>book</th><th>over</th>
        <th>under</th><th>P(over)</th><th>vs median</th><th>age</th></tr>`;
    d.live_books.forEach(q=>{
      const disp = q.dispersion!=null
        ? ` <span class="${q.dispersion>0.03?'warn':'dim'}">±${(q.dispersion*100).toFixed(1)}c</span>` : "";
      h+=`<tr><td rowspan="${q.books.length}"><b>${q.book_line}</b>${disp}</td>`
       + bookRows(q);
    });
    h+=`</table></div>`;
  } else if(d.rungs&&d.rungs.length){
    h+=`<div class="note">no live quote for this player right now, so the
        snapshot's book names above come without their odds — the match stores
        the median, not the individual prices.</div>`;
  }

  if(dec.over||dec.under){
    h+=`<div style="margin-top:10px"><b>Exact decomposition of ${d.line}</b><table class="mini">`;
    if(dec.over)  h+=`<tr><td>MORE</td><td>${pct(dec.over.prob)}</td>
                      <td class="dim">from book ${dec.over.from_line}</td></tr>`;
    if(dec.push)  h+=`<tr><td>PUSH</td><td>${pct(dec.push.prob)}</td>
                      <td class="dim">exact, from rungs ${dec.push.from_line}</td></tr>`;
    if(dec.under) h+=`<tr><td>LESS</td><td>${pct(dec.under.prob)}</td>
                      <td class="dim">from book ${dec.under.from_line}</td></tr>`;
    h+=`</table></div>`;
  }

  const k=d.kalshi;
  if(k){
    h+=`<div style="margin-top:10px"><b>Kalshi</b>
        <span class="note">· free exchange price, no credits</span>`;
    if(!k.covered){
      h+=`<div class="note">${k.why||"no market"}</div>`;
    } else {
      const dq=k.decomposition||{};
      if(dq.over||dq.under){
        h+=`<table class="mini">`;
        if(dq.over)  h+=`<tr><td>MORE</td><td>${pct(dq.over.prob)}</td>
                         <td class="dim">from ${dq.over.from_line}</td></tr>`;
        if(dq.push)  h+=`<tr><td>PUSH</td><td>${pct(dq.push.prob)}</td>
                         <td class="dim">exact</td></tr>`;
        if(dq.under) h+=`<tr><td>LESS</td><td>${pct(dq.under.prob)}</td>
                         <td class="dim">from ${dq.under.from_line}</td></tr>`;
        h+=`</table>`;
      } else if(k.why){ h+=`<div class="note">${k.why}</div>`; }
      if(k.quotes&&k.quotes.length){
        h+=`<table class="mini"><tr><th>line</th><th>mid</th><th>spread</th>
            <th>vol</th><th></th></tr>`
         + k.quotes.map(q=>`<tr><td>${q.line}</td><td>${pct(q.mid)}</td>
            <td>${q.spread_c.toFixed(0)}c</td><td>${q.volume.toFixed(0)}</td>
            <td class="${q.extreme?'warn':'dim'}">${q.extreme?"effectively decided":""}</td></tr>`).join("")
         + `</table>`;
      }
    }
    h+=`</div>`;
  }

  if(d.form){
    h+=`<div style="margin-top:10px"><b>Own games</b><table class="mini">
        <tr><th>window</th><th>n</th><th>over</th><th>push</th><th>under</th><th>median</th></tr>`;
    d.form.forEach(f=>{h+=`<tr><td>${f.window}</td><td>${f.n}</td>
      <td>${pct(f.over)}</td><td>${pct(f.push)}</td><td>${pct(f.under)}</td>
      <td>${f.median}</td></tr>`});
    h+=`</table>`;
    if(d.recent){
      const mx=Math.max(...d.recent,d.line);
      h+=`<div class="bars">`+d.recent.map(v=>
        `<i class="${v>d.line?'hit':''}" style="height:${Math.max(2,v/mx*34)}px"
            title="${v}"></i>`).join("")+`</div>
          <div class="note">last ${d.recent.length} games · solid = over ${d.line}</div>`;
    }
    if(d.book_vs_recent!=null){
      const gap=Math.abs(d.book_vs_recent);
      h+=`<div class="note" style="margin-top:6px">book vs ${d.compared_to||"recent"}:
        <b class="${gap>0.15?'warn':''}">${sgn(d.book_vs_recent)}</b>
        ${gap>0.15?" — they disagree. One is stale: either form has moved since the season sample, or the book knows something about tonight (matchup, minutes, injury). Check before trusting either.":" — consistent"}</div>`;
    }
    h+=`</div>`;
  } else h+=`<div class="note" style="margin-top:8px">no game log available for this player/stat</div>`;

  h+=`<div style="margin-top:12px">
      <button class="spend" onclick="doRefresh(${i},'${q}','${d.league||""}')">
        Fetch fresh book prices (spends credits)</button>
      <span class="note" id="r-${i}"> · uses ParlayAPI: 3 credits per book</span></div>`;
  return h;
}

async function doRefresh(i,q,league){
  const s=document.getElementById("r-"+i);
  s.textContent=" · fetching…";
  try{
    const d=await (await fetch(`/api/refresh?${q}&league=${encodeURIComponent(league)}`,
                               {method:"POST"})).json();
    if(d.error){ s.innerHTML=` · <span class="bad">${d.error}</span>`; return; }
    let t=` · spent ${d.credits_spent} credits`
        + (d.quota_remaining!=null?`, ${d.quota_remaining} left`:"")
        + ` · ${d.rows} rows from ${d.books.join(", ")}`;
    if(d.quotes&&d.quotes.length){
      t+=`<table class="mini"><tr><th>line</th><th>P(over)</th></tr>`
       + d.quotes.map(x=>`<tr><td>${x.book_line}</td><td>${pct(x.p_over)}</td></tr>`).join("")
       + `</table>`;
    } else t+=` · <span class="warn">no quotes returned for this player/market</span>`;
    if(d.errors&&d.errors.length) t+=`<div class="note bad">${d.errors.join("<br>")}</div>`;
    s.innerHTML=t;
    openHtml=document.getElementById("dc-"+i).innerHTML;
  }catch(e){ s.innerHTML=' · <span class="bad">refresh failed</span>'; }
}
async function tick(){
  try{ render(await (await fetch("/api/slip",{cache:"no-store"})).json()); }
  catch(e){ document.getElementById("sub").textContent="bridge/UI not reachable"; }
}

// Bankroll strip. Polled far more slowly than the slip: the account moves when
// an entry settles, not every second, and each poll is a SQLite read that the
// 1s render loop has no reason to carry.
const money = c => c==null ? "—"
  : (c<0?"-":"") + "$" + (Math.abs(c)/100).toFixed(2);
async function tickAccount(){
  const el = document.getElementById("acct");
  if(!el) return;
  try{
    const d = await (await fetch("/api/account",{cache:"no-store"})).json();
    if(d.error || !d.account && !d.entries){ el.innerHTML=""; return; }
    const a = d.account || {};
    const cell = (k,v,cls) => `<div class="kv"><div class="k">${k}</div>
        <div class="v ${cls||''}">${v}</div></div>`;
    let h = `<div class="card"><div class="grid">`
      + cell("balance", money(a.credit_cents))
      + cell("deposited", money(a.deposited_cents))
      + cell("won", money(a.won_cents))
      + cell("open stake", money(d.open_stake_cents))
      + cell("settled net", money(d.net_cents), d.net_cents>0?"good":(d.net_cents<0?"bad":""))
      + cell("ROI", d.roi==null?"—":pct(d.roi), d.roi>0?"good":(d.roi<0?"bad":""))
      + `</div>`;
    // Say what is missing rather than letting the number read as final: with
    // no transactions endpoint, anything cashed out is invisible here.
    if(d.withdrawals_known === false)
      h += `<div class="note">withdrawals not tracked yet, so "deposited" is a
            lifetime total and cannot be netted against cash-outs</div>`;
    if(d.entries) h += `<div class="note">${d.entries} entries · ${d.settled} settled</div>`;
    h += `</div>`;
    el.innerHTML = h;
  }catch(e){ el.innerHTML=""; }
}

tick(); setInterval(tick, 1000);
tickAccount(); setInterval(tickAccount, 60000);
</script>
"""


AUTH = None     # set in main(); None means "loopback, no auth" for direct use
_BOUND_PORT = PORT   # the port actually bound, so /pair builds a URL that works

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
          computer — it printed a QR code at startup.</li>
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
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
    ap.add_argument("--rotate-token", action="store_true",
                    help="mint a new token, unpairing every device")
    args = ap.parse_args()

    # Auth follows the bind address, so exposing the UI cannot silently skip
    # it. --no-auth is the only way past, and it says what it costs.
    global _BOUND_PORT
    _BOUND_PORT = args.port
    AUTH = lanauth.Auth(args.host, enabled=False if args.no_auth else None)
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
