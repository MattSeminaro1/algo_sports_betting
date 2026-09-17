"""Tonight's pick'em recommendations, scored against the payout bar.

Moved out of prediction/pickem_ui.py on 2026-09-16 so the morning digest
(shared/alerts.py -> run.digest) no longer depends on the Python UI, which is
being retired in favour of phx/board_live. Pick'em logic (payout tables,
pushes), so it lives in batch_pickem/ per shared/__init__.py's layering rule.

Reads data/matched_latest.jsonl (written by the 5PM batch) plus board.db. No UI
state: no auth, no live feed, no HTTP. Underscore names and module-level caches
are kept as they were, because tests reset and monkeypatch them by name.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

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
