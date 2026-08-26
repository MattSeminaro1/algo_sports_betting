"""Price the whole PrizePicks board with the playing-time-adjusted model.

For every MLB prop this attaches a model probability that the chosen side hits,
conditioned on today's confirmed lineups:

  * hitter in a posted lineup  -> PA-adjusted probability (validated unbiased)
  * probable starting pitcher  -> season-based probability (workload NOT yet
                                  adjusted; flagged lower confidence)
  * anyone else                -> skipped (unconfirmed; we don't bet a maybe)

Where a sportsbook priced the same line, we attach the devig probability and the
model-vs-book disagreement as a confidence signal. Demon/goblin lines (which no
book quotes) are priced model-only -- their probability is now trustworthy, but
turning them into EV still needs PrizePicks' demon/goblin payout multipliers,
which are not yet modeled (see README Stage 4 limitations).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from batch_pickem.distribution import adjusted_line_probability, line_probability
from batch_pickem.lineups import Lineups, fetch_lineups
from batch_pickem.mlb_stats import MLBStats, stat_group
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
BOARD_JSONL = ROOT / "data" / "board_latest.jsonl"
MATCHED_JSONL = ROOT / "data" / "matched_latest.jsonl"


@dataclass
class PricedLeg:
    player: str
    team: str
    opp: str                 # opposing team abbrev (board "description")
    stat: str
    tier: str
    pp_line: float
    side: str
    model_prob: float        # P(chosen side hits), playing-time adjusted
    source: str              # "hitter_pa_adj" | "pitcher_season"
    confidence: str          # "book_confirmed" | "model_only" | "low"
    book_prob: float | None  # devig P(chosen side) at same line, if any
    book_disagreement: float | None
    n_games: int = 0         # games behind the fit -- a 12-game series is a
                             # much weaker claim than an 80-game one
    model_emp_gap: float = 0.0  # |model - empirical| for this line. Large gaps
                             # flag a player whose distribution is CHANGING
                             # (injury, role change, call-up) and whose season
                             # aggregate misprices him -- the Tyler Phillips /
                             # Jahmai Jones failure mode from validation.


def _load_board(league: str = "MLB") -> list[dict]:
    with BOARD_JSONL.open(encoding="utf-8") as f:
        return [r for r in (json.loads(l) for l in f) if r.get("league") == league]


def _index_book() -> dict[tuple[str, str, float], dict]:
    """(name_key, stat_lower, pp_line) -> matched row, for book cross-check."""
    idx: dict[tuple[str, str, float], dict] = {}
    if not MATCHED_JSONL.exists():
        return idx
    with MATCHED_JSONL.open(encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if m.get("line_match"):
                key = (name_key(m["player"]), m["pp_stat"].lower(), float(m["pp_line"]))
                idx[key] = m
    return idx


def price_board(
    board: list[dict], api: MLBStats, lu: Lineups, book_idx: dict
) -> list[PricedLeg]:
    legs: list[PricedLeg] = []
    for row in board:
        stat = row.get("stat_type", "")
        group = stat_group(stat)
        if group is None:
            continue
        line = row.get("line_score")
        if line is None:
            continue
        line = float(line)
        player = row.get("player_display_name") or ""

        prob_over: float | None = None
        source = ""
        n_games = 0
        emp_gap = 0.0
        if group == "hitting":
            starter = lu.hitter(player)
            if not starter:
                continue  # unconfirmed hitter -> skip
            pair = api.stat_and_opportunity(player, stat)
            if not pair:
                continue
            lp = adjusted_line_probability(pair[0], pair[1], starter.expected_pa, line)
            if lp:
                prob_over, source = lp.prob_over, "hitter_pa_adj"
                n_games, emp_gap = lp.n_games, lp.disagreement
        else:  # pitching
            if not lu.is_probable_pitcher(player):
                continue  # not a confirmed starter -> skip
            series = api.stat_series(player, stat)
            if series:
                lp = line_probability(series, line)
                if lp:
                    prob_over, source = lp.prob_over, "pitcher_season"
                    n_games, emp_gap = lp.n_games, lp.disagreement
        if prob_over is None:
            continue

        side = "over" if prob_over >= 0.5 else "under"
        model_prob = prob_over if side == "over" else 1.0 - prob_over

        # book cross-check
        book = book_idx.get((name_key(player), stat.lower(), line))
        book_prob = None
        disagreement = None
        if book:
            bp_over = book.get("fair_prob_over")
            if bp_over is not None:
                book_prob = round(bp_over if side == "over" else 1.0 - bp_over, 4)
                disagreement = round(abs(model_prob - (bp_over if side == "over" else 1 - bp_over)), 4)

        if book_prob is not None:
            confidence = "book_confirmed" if (disagreement or 0) <= 0.06 else "low"
        else:
            confidence = "model_only" if source == "hitter_pa_adj" else "low"

        legs.append(PricedLeg(
            player=player, team=row.get("player_team", "") or "",
            opp=(row.get("description") or "").upper(),
            stat=stat, tier=row.get("tier", "standard"), pp_line=line, side=side,
            model_prob=round(model_prob, 4), source=source, confidence=confidence,
            book_prob=book_prob, book_disagreement=disagreement,
            n_games=n_games, model_emp_gap=emp_gap,
        ))
    return legs


def run(league: str = "MLB", date: str | None = None) -> list[PricedLeg]:
    board = _load_board(league)
    print(f"{league} board rows: {len(board)}")
    api = MLBStats()
    lu = fetch_lineups(date)
    print(f"lineups: {len(lu.hitters)} hitters, {len(lu.probable_pitchers)} probables")
    book_idx = _index_book()

    legs = price_board(board, api, lu, book_idx)

    from collections import Counter
    by_tier = Counter(l.tier for l in legs)
    by_conf = Counter(l.confidence for l in legs)
    print(f"\nPriced {len(legs)} confirmed legs")
    print("  by tier:      ", dict(by_tier))
    print("  by confidence:", dict(by_conf))

    out = ROOT / "data" / "priced_legs_latest.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for l in legs:
            f.write(json.dumps(asdict(l)) + "\n")
    print(f"Saved -> {out}")
    return legs


if __name__ == "__main__":
    run(date="2026-07-07")
