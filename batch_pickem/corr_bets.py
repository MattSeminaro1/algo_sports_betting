"""Correlation-aware PrizePicks entry recommender.

Mixes two signals into concrete slips:
  * mispricing -- each leg's no-vig sportsbook probability (standard tier,
    line-matched only; the sharpest number we have)
  * correlation -- measured same-game joint hit rates from season game logs
    (MLB only; other leagues are treated as independent legs)

Entry types produced:
  A. 2-pick, same game, cross-team (legal: 2 teams; correlated via game
     environment / pitcher-vs-hitter channel)
  B. 3-pick: same-team correlated pair + best independent leg elsewhere
  C. 2-pick, cross-game, pure mispricing (independence baseline)

PrizePicks reduces payouts for same-game lineups by a hidden amount, so for
every entry we print the BREAKEVEN multiplier: if the app displays a payout
>= breakeven, the entry is +EV at our probabilities; if below, pass. That
turns their hidden adjustment from a wall into a checkable number.

Correlation estimates are shrunk toward independence (k=30 pseudo-games) to
resist small-sample flukes, and capped at min(pA, pB).
"""

from __future__ import annotations

import json
import statistics
from dataclasses import asdict, dataclass, field
from itertools import combinations
from pathlib import Path

from batch_pickem.lineups import Lineups, fetch_lineups
from batch_pickem.mlb_stats import MLBStats, stat_group
from batch_pickem.payouts import DEFAULT_PAYOUTS
from batch_pickem.pushes import is_pushable, outcome

ROOT = Path(__file__).resolve().parent.parent
MATCHED_JSONL = ROOT / "data" / "matched_latest.jsonl"

MIN_LEG_PROB = 0.50     # pair members may be fair coin flips: correlation is
                        # the edge for stacks, mispricing for singles
MIN_SHARED_GAMES = 20   # per-pair history floor (same-team pairs)
SHRINK_K = 30           # pseudo-games of independence blended into joints
TEAM_ALIASES = {"WSH": "WSN", "CWS": "CHW", "AZ": "ARI", "OAK": "ATH"}


@dataclass
class Leg:
    league: str
    player: str
    team: str
    stat: str
    line: float
    side: str
    prob: float      # no-vig probability of the chosen side (see `source`)
    n_books: int
    one_sided: bool = False  # Over-only market: prob is a vig-haircut estimate,
                             # weaker than a true two-sided devig (soccer)
    dispersion: float | None = None  # max-min across books; None = unmeasurable
                                     # (single book), which is not agreement
    source: str = "book"     # "book" = devigged sportsbook consensus.
                             # "model" = our own PA-adjusted distribution, used
                             # only when no book leg exists (see daily.
                             # _model_legs); strictly weaker evidence.
    opp: str = ""            # opposing team abbrev, when known. Lets a caller
                             # avoid completing a pair with a leg from the SAME
                             # game, where the independence assumption in
                             # joint = pair x third does not hold.
    push: float | None = None  # P(the stat lands EXACTLY on the line), which
                             # voids the leg and demotes the entry a size. Only
                             # possible on whole-number lines. None = unmeasured
                             # (no game log), NOT zero -- see annotate_pushes.


@dataclass
class Slip:
    kind: str                  # "same_game_2", "team_stack_3", "cross_game_2"
    joint_prob: float          # P(all legs hit), correlation-adjusted
    indep_prob: float          # P(all hit) under independence
    lift: float                # joint / indep
    ev_full_mult: float        # EV if the standard multiplier is paid
    breakeven_mult: float      # payout multiplier needed for EV = 0
    note: str
    legs: list[dict] = field(default_factory=list)


def _norm_team(t: str) -> str:
    t = (t or "").upper()
    return TEAM_ALIASES.get(t, t)


def load_legs(line_shift: bool | None = None) -> list[Leg]:
    """Standard legs priced AT their PrizePicks line.

    Normally that means line_match only. With `line_shift_legs` set in
    config.local.json (or line_shift=True), a mismatched leg whose shifted
    price passed every guard is priced from shift_prob_over instead -- see
    batch_pickem/line_shift.py. Off unless a person turns it on.
    """
    if line_shift is None:
        from shared.config import get_line_shift_legs
        line_shift = get_line_shift_legs()
    legs: list[Leg] = []
    with MATCHED_JSONL.open(encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if (m.get("pp_tier") or "standard") != "standard":
                continue
            if m.get("line_match"):
                po, pu = m.get("fair_prob_over"), m.get("fair_prob_under")
            elif (line_shift and m.get("shift_prob_over") is not None
                  and m.get("shift_guard") is None):
                po = m["shift_prob_over"]
                pu = 1 - po
            else:
                continue
            if po is None:
                continue
            side, prob = ("over", po) if po >= pu else ("under", pu)
            if prob < MIN_LEG_PROB:
                continue
            legs.append(Leg(
                league=m.get("league", ""), player=m.get("player", ""),
                team=_norm_team(m.get("player_team", "")), stat=m.get("pp_stat", ""),
                line=float(m.get("pp_line")), side=side, prob=round(prob, 4),
                n_books=m.get("n_books", 0), one_sided=bool(m.get("one_sided")),
                dispersion=m.get("dispersion"),
            ))
    return legs


# Games of history needed before a measured push rate is trusted.
MIN_PUSH_GAMES = 15
# Used when a line CAN push but we have no game log to measure how often (any
# non-MLB league). It is the median across the whole-number legs of the
# 2026-08-26 board. A guess, but assuming zero is also a guess -- and that one
# is in the direction that inflates EV, so this is the safer default.
FALLBACK_PUSH_RATE = 0.138


def annotate_pushes(api: MLBStats, legs: list[Leg]) -> None:
    """Fill in each leg's push rate, in place.

    Whole-number lines only -- a half-point line cannot be landed on. MLB legs
    get a rate measured from the player's own game log; everything else falls
    back to the board median, since a leg silently priced at push=0 would be
    priced too high.
    """
    measured = fallback = 0
    for l in legs:
        if not is_pushable(l.line):
            l.push = 0.0
            continue
        series = None
        if l.league == "MLB":
            try:
                series = api.stat_series(l.player, l.stat)
            except Exception:
                series = None
        if series and len(series) >= MIN_PUSH_GAMES:
            l.push = round(sum(1 for v in series if abs(v - l.line) < 1e-9)
                           / len(series), 4)
            measured += 1
        else:
            l.push = FALLBACK_PUSH_RATE
            fallback += 1
    n_push = measured + fallback
    print(f"pushable legs (whole-number lines): {n_push}/{len(legs)}"
          f"   [{measured} measured, {fallback} board-median fallback]")


def _hit(v: float, line: float, side: str) -> bool:
    return v > line if side == "over" else v < line


def pair_joint(api: MLBStats, a: Leg, b: Leg,
               min_shared: int = MIN_SHARED_GAMES) -> tuple[float, int] | None:
    """Shrunk joint-hit lift for two MLB legs measured on shared games.

    Teammates share most of a season (~80 games); opponents share only
    head-to-head series (~6-12), so cross-team pairs pass a lower floor and
    rely on the shrinkage to keep thin samples honest -- with k=30 pseudo-games
    of independence, a 9-game sample can only move the lift about a quarter of
    the way from 1.0 to its empirical value.

    Returns (lift, n_shared) or None if history is too thin.
    """
    sa = api.gamepk_stat_series(a.player, a.stat)
    sb = api.gamepk_stat_series(b.player, b.stat)
    if not sa or not sb:
        return None
    shared = sorted(set(sa) & set(sb))
    # A game where either leg landed EXACTLY on its line is not evidence about
    # co-movement -- that leg produced no outcome to correlate with. Counting it
    # as a miss (which _hit does) understates both hit rates and the joint, and
    # on a whole-number line that is a large share of the sample.
    shared = [g for g in shared
              if outcome(sa[g], a.line, a.side) != "push"
              and outcome(sb[g], b.line, b.side) != "push"]
    n = len(shared)
    if n < min_shared:
        return None
    hits_a = sum(1 for g in shared if _hit(sa[g], a.line, a.side))
    hits_b = sum(1 for g in shared if _hit(sb[g], b.line, b.side))
    joint = sum(1 for g in shared
                if _hit(sa[g], a.line, a.side) and _hit(sb[g], b.line, b.side))
    pa_e, pb_e = hits_a / n, hits_b / n
    indep_e = pa_e * pb_e
    if indep_e <= 0:
        return None
    joint_e = joint / n
    # shrink joint toward independence by SHRINK_K pseudo-games
    joint_shrunk = (joint * 1.0 + SHRINK_K * indep_e) / (n + SHRINK_K)
    return joint_shrunk / indep_e, n


# Standard lines used when pooling generic pairs (not today's exact lines).
_POOL_LINES = {"hits": 0.5, "total bases": 1.5, "hits+runs+rbis": 1.5,
               "runs": 0.5, "rbis": 0.5, "home runs": 0.5,
               "pitcher strikeouts": 5.5}
_pooled_cache: dict[tuple, tuple[float, int]] = {}

# Pooled-lift sample floor, in pair-games. Below this the pooled estimate is
# itself too noisy to trust and the combination falls back to independence.
# Matches the threshold pooled_cross_team_lift() has always used.
POOL_MIN_PAIR_GAMES = 200


def pooled_cross_team_lift(api: MLBStats, stat_a: str, side_a: str,
                           stat_b: str, side_b: str) -> tuple[float, int]:
    """Average same-game lift for OPPOSING players' outcomes, pooled across
    every cached player pair on different teams (their shared gamePks are
    exactly head-to-head games). Individual opposing pairs share too few games
    to measure, but pooling thousands of pair-games recovers the average
    environmental/pitcher-channel correlation for a (stat, side) combo.

    Returns (lift, pooled_n). Falls back to (1.0, 0) when data is too thin.
    """
    key = tuple(sorted([(stat_a.lower(), side_a), (stat_b.lower(), side_b)]))
    if key in _pooled_cache:
        return _pooled_cache[key]

    line_a = _POOL_LINES.get(stat_a.lower())
    line_b = _POOL_LINES.get(stat_b.lower())
    if line_a is None or line_b is None:
        return (1.0, 0)

    directory = api.directory()
    by_id = {v["id"]: v for v in directory.values() if v.get("id")}
    # players with a cached game log for the right stat group
    import glob as _glob
    import os as _os
    group_a = stat_group(stat_a) or "hitting"
    group_b = stat_group(stat_b) or "hitting"

    def cached_players(group: str) -> list[dict]:
        out = []
        for f in _glob.glob(str(ROOT / "data" / "mlb_cache" / f"gamelog_*_{group}_*.json")):
            pid = int(_os.path.basename(f).split("_")[1])
            p = by_id.get(pid)
            if p and p.get("team_id"):
                out.append(p)
        return out

    pa_players = cached_players(group_a)
    pb_players = cached_players(group_b)

    series_a = {p["id"]: api.gamepk_stat_series(p["fullName"], stat_a) or {}
                for p in pa_players}
    series_b = {p["id"]: api.gamepk_stat_series(p["fullName"], stat_b) or {}
                for p in pb_players}

    tot_joint = 0.0
    tot_expected = 0.0
    tot_n = 0
    for pa in pa_players:
        sa = series_a.get(pa["id"], {})
        if not sa:
            continue
        for pb in pb_players:
            if pb["id"] == pa["id"] or pb.get("team_id") == pa.get("team_id"):
                continue
            sb = series_b.get(pb["id"], {})
            shared = set(sa) & set(sb)
            n = len(shared)
            if n < 3:
                continue
            ha = sum(1 for g in shared if _hit(sa[g], line_a, side_a))
            hb = sum(1 for g in shared if _hit(sb[g], line_b, side_b))
            if ha == 0 or hb == 0:
                continue
            joint = sum(1 for g in shared
                        if _hit(sa[g], line_a, side_a) and _hit(sb[g], line_b, side_b))
            tot_joint += joint
            tot_expected += (ha / n) * (hb / n) * n
            tot_n += n
    if tot_expected <= 0 or tot_n < 200:
        result = (1.0, tot_n)
    else:
        result = (tot_joint / tot_expected, tot_n)
    _pooled_cache[key] = result
    return result


def pooled_same_team_lift(api: MLBStats, stat_a: str, side_a: str,
                          stat_b: str, side_b: str) -> tuple[float, int]:
    """Average same-game lift for TEAMMATES, pooled across every cached pair.

    WHY POOLED RATHER THAN PER-PAIR
    -------------------------------
    Measured 2026-08-26 on 4543 teammate pairs with 30+ shared games each, split
    chronologically in half: the split-half correlation of pair-specific lift is
    r = +0.027. A pair's measured lift carries essentially NO information about
    its own future lift. Selecting the strongest-correlated pairs from history
    yields 1.170 next period against 1.111 for the weakest -- a six-hundredths
    separation on a statistic the old code was reporting as values like 2.75.

    Those lifts were facts about the sample, not about the players, and every EV
    built on one was overstated. shrink at SHRINK_K=30 left 41% weight on the
    empirical estimate at n=21; with reliability 0.027 the correct weight is
    approximately zero.

    What IS real is the average: mean lift 1.107 in the first half and 1.136 in
    the second, stable across both. Teammates genuinely correlate by roughly
    11-14%. So estimate that average per (stat, side) combination -- Hits/Hits
    need not behave like Runs/RBIs -- and use it for every pair.

    Mirrors pooled_cross_team_lift(); the only structural difference is that
    this keeps same-team pairs and that one skips them.

    Returns (lift, pooled_n), falling back to (1.0, n) below the sample floor.
    """
    key = ("SAME",) + tuple(sorted([(stat_a.lower(), side_a),
                                    (stat_b.lower(), side_b)]))
    if key in _pooled_cache:
        return _pooled_cache[key]

    line_a = _POOL_LINES.get(stat_a.lower())
    line_b = _POOL_LINES.get(stat_b.lower())
    if line_a is None or line_b is None:
        return (1.0, 0)

    directory = api.directory()
    by_id = {v["id"]: v for v in directory.values() if v.get("id")}
    import glob as _glob
    import os as _os
    group_a = stat_group(stat_a) or "hitting"
    group_b = stat_group(stat_b) or "hitting"

    def cached_players(group: str) -> list[dict]:
        out = []
        for f in _glob.glob(str(ROOT / "data" / "mlb_cache" / f"gamelog_*_{group}_*.json")):
            pid = int(_os.path.basename(f).split("_")[1])
            p = by_id.get(pid)
            if p and p.get("team_id"):
                out.append(p)
        return out

    pa_players = cached_players(group_a)
    pb_players = cached_players(group_b)
    series_a = {p["id"]: api.gamepk_stat_series(p["fullName"], stat_a) or {}
                for p in pa_players}
    series_b = {p["id"]: api.gamepk_stat_series(p["fullName"], stat_b) or {}
                for p in pb_players}

    tot_joint = tot_expected = 0.0
    tot_n = 0
    for pa in pa_players:
        sa = series_a.get(pa["id"], {})
        if not sa:
            continue
        for pb in pb_players:
            # SAME team, different player -- the mirror of the cross-team filter.
            if pb["id"] == pa["id"] or pb.get("team_id") != pa.get("team_id"):
                continue
            sb = series_b.get(pb["id"], {})
            shared = set(sa) & set(sb)
            n = len(shared)
            if n < 3:
                continue
            ha = sum(1 for g in shared if _hit(sa[g], line_a, side_a))
            hb = sum(1 for g in shared if _hit(sb[g], line_b, side_b))
            if ha == 0 or hb == 0:
                continue
            joint = sum(1 for g in shared
                        if _hit(sa[g], line_a, side_a) and _hit(sb[g], line_b, side_b))
            tot_joint += joint
            tot_expected += (ha / n) * (hb / n) * n
            tot_n += n

    # Sample floor: below this the pooled estimate is itself noise, and the
    # honest answer is independence rather than a number we cannot support.
    if tot_expected <= 0 or tot_n < POOL_MIN_PAIR_GAMES:
        result = (1.0, tot_n)
    else:
        result = (tot_joint / tot_expected, tot_n)
    _pooled_cache[key] = result
    return result


def _mk_slip(kind: str, legs: list[Leg], lift: float, mult: float, note: str) -> Slip:
    indep = 1.0
    for l in legs:
        indep *= l.prob
    joint = min(indep * lift, min(l.prob for l in legs))

    # Whole-number PrizePicks lines can land EXACTLY, which is neither a win
    # nor a loss: the leg voids and the entry drops to the next size down, paid
    # at that smaller multiplier. `joint * mult` cannot express that, so where
    # any leg is pushable the EV comes from pushes.entry_ev(), which enumerates
    # which legs void and prices each survivor set at its own multiplier.
    #
    # Direction matters and is counterintuitive: the push DEMOTES rather than
    # protects. Trading 5.5x for 3.0x costs more than dodging one leg's loss is
    # worth, so a whole-number line is worse than the same edge on a half-point
    # line -- it needs 57.48% per leg at a 15% push rate against 56.65% at zero.
    pushable = [l for l in legs if l.push]
    if pushable:
        from batch_pickem.pushes import LegProbs, entry_ev, from_book_probability
        lp = [from_book_probability(l.prob, l.push or 0.0) for l in legs]
        res = entry_ev(lp, correlation_lift=lift)
        ev = res["ev"]
        # Breakeven is reported against the payout actually achieved, so it
        # stays comparable to the multiplier the app displays.
        eff = res["payout"] / mult if mult else 0.0
        breakeven = round(1.0 / eff, 2) if eff > 0 else 99.0
        note = (f"{note}; {len(pushable)} pushable leg(s), "
                f"P(any push)={res['push_any']*100:.0f}%")
    else:
        ev = joint * mult - 1.0
        breakeven = round(1.0 / joint, 2) if joint > 0 else 99.0

    return Slip(
        kind=kind,
        joint_prob=round(joint, 4),
        indep_prob=round(indep, 4),
        lift=round(joint / indep, 3) if indep > 0 else 1.0,
        ev_full_mult=round(ev, 4),
        breakeven_mult=breakeven,
        note=note,
        legs=[asdict(l) for l in legs],
    )


def recommend(date: str | None = None, top: int = 5,
              in_slate=None) -> list[Slip]:
    """`in_slate` (legs -> legs) narrows the pool before anything is built.

    The matched file carries no start times, so the caller -- which has the
    board -- is the only place that can tell a tonight leg from a game weeks
    out. daily.py passes its slate filter here; without it, NFL Week 1 lines
    posted in August out-price every real leg and end up in every entry.
    """
    legs = load_legs()
    if in_slate is not None:
        n_all = len(legs)
        legs = in_slate(legs)
        if len(legs) < n_all:
            print(f"Dropped {n_all - len(legs)} leg(s) whose games start past "
                  f"the betting horizon (see batch_pickem.daily.BET_HORIZON_H)")
    print(f"Usable legs (standard, line-matched, book>={MIN_LEG_PROB}): {len(legs)}")
    by_league: dict[str, list[Leg]] = {}
    for l in legs:
        by_league.setdefault(l.league, []).append(l)
    for lg, ls in by_league.items():
        print(f"  {lg}: {len(ls)}")

    api = MLBStats()
    annotate_pushes(api, legs)
    # matched legs span tonight AND tomorrow's games; merge both matchup maps
    import datetime as _dt

    today = date or _dt.date.today().isoformat()
    tomorrow = (_dt.date.fromisoformat(today) + _dt.timedelta(days=1)).isoformat()
    lu = fetch_lineups(today)
    lu_t = fetch_lineups(tomorrow)
    lu.matchups = list({*lu.matchups, *lu_t.matchups})
    print(f"matchups (today+tomorrow): {len(lu.matchups)}")
    mult2 = DEFAULT_PAYOUTS.power[2]
    mult3 = DEFAULT_PAYOUTS.power[3]
    slips: list[Slip] = []

    mlb = [l for l in by_league.get("MLB", []) if l.team]
    # --- A: same-game cross-team 2-picks (measured pair lift) ---
    for a, b in combinations(mlb, 2):
        if a.player == b.player or a.team == b.team:
            continue
        if lu.opponent_of(a.team) != b.team:
            continue  # not facing each other today
        # opposing pairs share too few h2h games to measure directly; use the
        # league-pooled same-game lift for this (stat, side) combination
        lift, n = pooled_cross_team_lift(api, a.stat, a.side, b.stat, b.side)
        slips.append(_mk_slip(
            "same_game_2", [a, b], lift, mult2,
            f"same game today; pooled cross-team lift {lift:.3f}x ({n} pair-games)"))

    # --- B: same-team pair + independent third leg (3-pick) ---
    third_pool = sorted(legs, key=lambda l: l.prob, reverse=True)
    for a, b in combinations(mlb, 2):
        if a.player == b.player or a.team != b.team:
            continue
        # Pair history still gates -- it confirms these two actually appear in
        # the same games -- but its MAGNITUDE is not used. Split-half r = 0.027
        # (see pooled_same_team_lift): a pair's measured lift does not predict
        # its own future lift, so trading on it was fitting the sample.
        pj = pair_joint(api, a, b)
        if pj is None:
            continue                      # no shared history: not a real stack
        measured, n = pj
        lift, pooled_n = pooled_same_team_lift(api, a.stat, a.side, b.stat, b.side)
        if lift <= 1.02:
            continue      # this stat combination shows no pooled correlation
        third = next((t for t in third_pool
                      if t.team != a.team and t.player not in (a.player, b.player)), None)
        if not third:
            continue
        # The measured value is reported so an extreme pair is visible, and so
        # the gap between it and the pooled value is obvious rather than hidden.
        slips.append(_mk_slip(
            "team_stack_3", [a, b, third], lift, mult3,
            f"team stack (pooled lift {lift:.2f}x on {pooled_n} pair-games; "
            f"this pair measured {measured:.2f}x on {n} but pair-specific "
            f"lifts do not replicate) + independent third"))

    # --- C: cross-game 2-picks, pure mispricing (baseline) ---
    best = sorted(legs, key=lambda l: l.prob, reverse=True)[:8]
    for a, b in combinations(best, 2):
        if a.player == b.player or a.team == b.team:
            continue
        if a.league == b.league == "MLB" and lu.opponent_of(a.team) == b.team:
            continue  # same game -> belongs to bucket A
        slips.append(_mk_slip("cross_game_2", [a, b], 1.0, mult2,
                              "independent legs, full multiplier expected"))

    # rank and de-duplicate WITHIN each kind -- the kinds answer different
    # questions and 3-pick EVs are not comparable to 2-pick EVs
    out: list[Slip] = []
    for kind in ("same_game_2", "team_stack_3", "cross_game_2"):
        seen: set[frozenset] = set()
        kept = 0
        for s in sorted((x for x in slips if x.kind == kind),
                        key=lambda s: s.ev_full_mult, reverse=True):
            key = frozenset(l["player"] for l in s.legs)
            if key in seen:
                continue
            seen.add(key)
            out.append(s)
            kept += 1
            if kept >= top:
                break

    (ROOT / "data" / "corr_recs_latest.jsonl").write_text(
        "\n".join(json.dumps(asdict(s)) for s in out), encoding="utf-8")
    return out


def fmt(s: Slip, i: int) -> str:
    head = (f"#{i} [{s.kind}] P(all hit)={s.joint_prob:.3f} "
            f"(indep {s.indep_prob:.3f}, lift {s.lift}x)\n"
            f"    EV at standard multiplier: {s.ev_full_mult:+.1%}   "
            f"BREAKEVEN payout: {s.breakeven_mult}x  <- compare vs app display\n"
            f"    {s.note}")
    lines = [head]
    for l in s.legs:
        lines.append(f"      {l['side'].upper():<5} {l['player']} ({l['team']}, {l['league']}) "
                     f"{l['stat']} {l['line']}  p={l['prob']:.3f} [{l['n_books']} books]")
    return "\n".join(lines)


if __name__ == "__main__":
    recs = recommend()
    kinds = {"same_game_2": "SAME-GAME CORRELATED 2-PICKS",
             "team_stack_3": "TEAM-STACK 3-PICKS",
             "cross_game_2": "CROSS-GAME MISPRICING 2-PICKS"}
    for kind, title in kinds.items():
        subset = [s for s in recs if s.kind == kind][:5]
        print(f"\n=== {title} ===")
        if not subset:
            print("  none found")
        for i, s in enumerate(subset, 1):
            print(fmt(s, i))
