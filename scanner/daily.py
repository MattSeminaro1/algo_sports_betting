"""Daily job: scrape -> match -> three-section report.

  1. EDGE + CORRELATION RUNDOWN -- the corr_bets categories (same-game pairs,
     team stacks, cross-game mispricing) with EV and breakeven multipliers.
  2. FAIR-LINE CORRELATION PICKS -- for props with no sharp reference, assume
     PrizePicks priced each leg at 50% and rank same-team pairs purely by
     measured correlation lift (joint = 0.25 x lift). MLB only (needs logs).
  3. PROMO / GOBLIN LINEUPS -- if flash-sale lines exist, build the highest-EV
     lineups around them. Goblin legs use payout-ratio-implied probabilities
     (2-pick w/ goblin pays 2x, 3-pick w/ one goblin pays 3.5x).

Usage:
  python -m scanner.daily              # full run (opens Chrome for scrape)
  python -m scanner.daily --no-scrape  # reuse existing board/matched data
"""

from __future__ import annotations

import datetime
import io
import json
import subprocess
import sys
import time
from contextlib import redirect_stdout
from itertools import combinations
from pathlib import Path

from scanner import corr_bets
from scanner.corr_bets import (Leg, load_legs, pair_joint, _hit)  # noqa: F401
from scanner.lineups import fetch_lineups
from scanner.mlb_stats import MLBStats, STAT_EXTRACTORS
from scanner.payouts import (IMPLIED_GOBLIN_PROB_2PICK, IMPLIED_GOBLIN_PROB_3PICK,
                             entry_multiplier)

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "data" / "board_latest.jsonl"
REPORTS = ROOT / "data" / "reports"

# MLB gets the correlation-relevant markets; WNBA the high-coverage set.
MLB_MARKETS = ["batter_total_bases", "batter_hits", "pitcher_strikeouts",
               "batter_home_runs", "batter_hits_runs_rbis",
               "batter_runs_scored", "batter_rbis"]
FLASH_DEFAULT_PROB = 0.75  # for non-MLB flash legs we cannot model


def _load_board() -> list[dict]:
    with BOARD.open(encoding="utf-8") as f:
        return [json.loads(l) for l in f]


# ---------- Section 1 ----------

def section_edges() -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        recs = corr_bets.recommend()
        kinds = {"same_game_2": "SAME-GAME CORRELATED 2-PICKS",
                 "team_stack_3": "TEAM-STACK 3-PICKS",
                 "cross_game_2": "CROSS-GAME MISPRICING 2-PICKS"}
        for kind, title in kinds.items():
            subset = [s for s in recs if s.kind == kind][:5]
            print(f"\n--- {title} ---")
            if not subset:
                print("  none found")
            for i, s in enumerate(subset, 1):
                print(corr_bets.fmt(s, i))
    return buf.getvalue()


# ---------- Section 2 ----------

def section_fair_line_correlation(date: str, top: int = 10) -> str:
    """Same-team MLB pairs ranked by measured lift, legs assumed fair (50%).

    Covers props with no sportsbook reference. joint = 0.25 * lift, so at the
    standard 3x an entry needs lift > 1.33 to be +EV -- the report says so
    per line rather than pretending.
    """
    api = MLBStats()
    lu = fetch_lineups(date)
    lu2 = fetch_lineups(
        (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat())
    confirmed = lambda n: lu.hitter(n) or lu2.hitter(n)

    # board legs: standard tier, modellable stat, confirmed starter, upcoming
    legs: list[Leg] = []
    seen = set()
    for r in _load_board():
        if r.get("league") != "MLB" or (r.get("tier") or "standard") != "standard":
            continue
        stat = (r.get("stat_type") or "").lower()
        if stat not in STAT_EXTRACTORS:
            continue
        name = r.get("player_display_name") or ""
        key = (name, stat, r.get("line_score"))
        if key in seen or not confirmed(name):
            continue
        seen.add(key)
        for side in ("over",):  # fair-line ranking: use overs (unders mirror)
            legs.append(Leg(league="MLB", player=name,
                            team=(r.get("player_team") or "").upper(),
                            stat=r.get("stat_type"), line=float(r["line_score"]),
                            side=side, prob=0.5, n_books=0))

    pairs = []
    for a, b in combinations(legs, 2):
        if a.team != b.team or a.player == b.player:
            continue
        pj = pair_joint(api, a, b, min_shared=25)
        if pj is None or pj[0] <= 1.05:
            continue
        lift, n = pj
        joint = 0.25 * lift
        pairs.append((lift, n, joint, a, b))
    pairs.sort(reverse=True, key=lambda x: x[0])

    # Same-team pairs can't be submitted alone (2+ team rule): every entry
    # needs a third leg from another team, so report COMPLETED 3-picks.
    book_legs = sorted(load_legs(), key=lambda l: l.prob, reverse=True)
    flashes = [r for r in _load_board() if r.get("is_discounted")]
    flash_third = None
    if flashes:
        fl = flashes[0]
        flash_third = (f"flash {fl.get('player_display_name')} ({fl.get('league')}) "
                       f"{fl.get('stat_type')} -> {fl.get('flash_sale_line_score')}",
                       FLASH_DEFAULT_PROB, (fl.get("player_team") or "").upper())

    lines = ["--- FAIR-LINE CORRELATION PICKS (no sharp reference; legs assumed 50%) ---",
             "    Same-team pairs need a 3rd leg from another team (2+ team rule);",
             "    entries below are complete 3-picks at the standard 5x. Breakeven",
             "    joint = 0.200; only play if the app displays >= the breakeven mult.\n"]
    if not pairs:
        lines.append("  no qualifying pairs (need lift > 1.05 on 25+ shared games)")
    for lift, n, joint, a, b in pairs[:top]:
        best_third = next((t for t in book_legs if t.team != a.team), None)
        completions = []
        if best_third:
            j3 = joint * best_third.prob
            completions.append((j3 * 5.0 - 1.0, j3,
                                f"{best_third.side.upper()} {best_third.player} "
                                f"({best_third.team}) {best_third.stat} {best_third.line} "
                                f"p={best_third.prob:.3f}"))
        if flash_third and flash_third[2] != a.team:
            j3 = joint * flash_third[1]
            completions.append((j3 * 5.0 - 1.0, j3,
                                f"{flash_third[0]} p={flash_third[1]:.2f}"))
        completions.sort(reverse=True)
        lines.append(
            f"  pair lift {lift:.2f}x ({n} gms), pair joint={joint:.3f}:\n"
            f"      OVER {a.player} ({a.team}) {a.stat} {a.line}\n"
            f"      OVER {b.player} ({b.team}) {b.stat} {b.line}")
        for ev, j3, desc in completions:
            lines.append(f"      + {desc}\n"
                         f"        => P(all 3)={j3:.3f}  EV@5x={ev:+.1%}  "
                         f"breakeven {1/j3:.2f}x")
    return "\n".join(lines)


# ---------- Section 3 ----------

def section_promos() -> str:
    board = _load_board()
    flashes = [r for r in board if r.get("is_discounted")]
    lines = ["--- PROMO / FLASH-SALE LINEUPS ---"]
    if not flashes:
        lines.append("  no flash-sale/promo lines on the board right now")
        return "\n".join(lines)

    api = MLBStats()
    book_legs = sorted(load_legs(), key=lambda l: l.prob, reverse=True)

    for fl in flashes:
        name = fl.get("player_display_name") or "?"
        league = fl.get("league")
        team = (fl.get("player_team") or "").upper()
        flash_line = fl.get("flash_sale_line_score") or fl.get("line_score")
        # probability the flash leg hits (model when MLB, else default)
        p_flash = None
        if league == "MLB":
            series = api.stat_series(name, fl.get("stat_type") or "")
            if series:
                from scanner.distribution import line_probability
                lp = line_probability(series, float(flash_line))
                if lp:
                    p_flash = lp.prob_over
        src = "model" if p_flash is not None else f"default {FLASH_DEFAULT_PROB}"
        p_flash = p_flash if p_flash is not None else FLASH_DEFAULT_PROB

        lines.append(f"\n  FLASH: {name} ({league}) {fl.get('stat_type')} "
                     f"{fl.get('line_score')} -> {flash_line}  "
                     f"P(hit)={p_flash:.2f} [{src}]")

        # candidate partners: best book-priced legs (different team)
        partners = [l for l in book_legs if l.team != team][:3]
        goblin_p2 = IMPLIED_GOBLIN_PROB_2PICK
        goblin_p3 = IMPLIED_GOBLIN_PROB_3PICK
        cands = []
        if partners:
            p1 = partners[0]
            j = p_flash * p1.prob
            cands.append((j * entry_multiplier(2, 0) - 1, j, entry_multiplier(2, 0),
                          [f"flash {name}", f"{p1.side.upper()} {p1.player} ({p1.team}) "
                           f"{p1.stat} {p1.line} p={p1.prob:.2f}"]))
            if len(partners) >= 2:
                p2 = partners[1]
                j3 = p_flash * p1.prob * p2.prob
                cands.append((j3 * entry_multiplier(3, 0) - 1, j3, entry_multiplier(3, 0),
                              [f"flash {name}",
                               f"{p1.side.upper()} {p1.player} ({p1.team}) p={p1.prob:.2f}",
                               f"{p2.side.upper()} {p2.player} ({p2.team}) p={p2.prob:.2f}"]))
        # flash + goblin (2x), flash + goblin + best std (3.5x)
        j = p_flash * goblin_p2
        cands.append((j * entry_multiplier(2, 1) - 1, j, entry_multiplier(2, 1),
                      [f"flash {name}", f"any goblin (implied p={goblin_p2})"]))
        if partners:
            p1 = partners[0]
            j = p_flash * goblin_p3 * p1.prob
            cands.append((j * entry_multiplier(3, 1) - 1, j, entry_multiplier(3, 1),
                          [f"flash {name}", f"any goblin (implied p={goblin_p3})",
                           f"{p1.side.upper()} {p1.player} ({p1.team}) p={p1.prob:.2f}"]))

        cands.sort(reverse=True, key=lambda c: c[0])
        for ev, j, mult, leg_desc in cands:
            flag = " <-- BEST" if (ev == cands[0][0] and ev > 0) else ""
            lines.append(f"    EV {ev:+.1%}  P(all)={j:.3f} x {mult}x{flag}")
            for d in leg_desc:
                lines.append(f"       - {d}")
    lines.append("\n  NOTE: goblin probabilities are payout-ratio-implied "
                 f"({IMPLIED_GOBLIN_PROB_2PICK}/{IMPLIED_GOBLIN_PROB_3PICK}); "
                 "verify the app's displayed multiplier matches 2x / 3.5x before betting.")
    return "\n".join(lines)


# ---------- Orchestration ----------

def main() -> None:
    no_scrape = "--no-scrape" in sys.argv
    today = datetime.date.today().isoformat()
    REPORTS.mkdir(parents=True, exist_ok=True)

    if not no_scrape:
        print("[1/3] Scraping full board (Chrome window will open)...")
        r = subprocess.run([sys.executable, "-u", "-m", "scanner.scrape"],
                           cwd=str(ROOT))
        if r.returncode != 0:
            print("scrape failed; continuing with existing board", file=sys.stderr)
        print("[2/3] Matching against sportsbooks...")
        from scanner.match import run as match_run
        from scanner.match import run_all
        try:
            match_run(markets=MLB_MARKETS)          # MLB w/ correlation markets
        except RuntimeError as e:
            print(f"MLB match failed: {e}", file=sys.stderr)
        # append WNBA
        try:
            from scanner.league_markets import CHEAP_MARKETS
            from scanner.match import (_utcnow_iso, index_book_props, load_board,
                                       match_board)
            from scanner.oddsapi import OddsClient
            from dataclasses import asdict
            c = OddsClient()
            now = _utcnow_iso()
            evs = [e for e in c.list_events("basketball_wnba")
                   if e.get("commence_time", "") > now]
            odds = []
            for e in evs:
                try:
                    odds.append(c.event_player_props(e["id"], CHEAP_MARKETS["WNBA"],
                                                     "basketball_wnba"))
                except RuntimeError as ex:
                    print(f"  wnba event skip: {ex}")
            m = match_board(load_board(league="WNBA"), index_book_props(odds))
            with (ROOT / "data" / "matched_latest.jsonl").open("a", encoding="utf-8") as f:
                for x in m:
                    f.write(json.dumps(asdict(x)) + "\n")
            print(f"WNBA matched {len(m)} (quota {c.quota.remaining})")
        except RuntimeError as e:
            print(f"WNBA match failed: {e}", file=sys.stderr)

    print("[3/3] Building report...\n")
    parts = [
        f"# Daily edge report -- {today} {time.strftime('%H:%M')}",
        "\n== 1. EDGES + CORRELATION RUNDOWN ==",
        section_edges(),
        "\n== 2. FAIR-LINE CORRELATION PICKS ==",
        section_fair_line_correlation(today),
        "\n== 3. PROMOS ==",
        section_promos(),
    ]
    report = "\n".join(parts)
    out = REPORTS / f"daily_{today}.txt"
    out.write_text(report, encoding="utf-8")
    print(report)
    print(f"\nSaved -> {out}")


if __name__ == "__main__":
    main()
