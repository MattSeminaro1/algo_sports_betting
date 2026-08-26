"""Entry optimizer: turn matched props into the exact slip(s) to place.

Pipeline:
  build_legs(matched)  -> pick the better side per prop, keep usable legs
  optimize(legs)       -> search legal combinations, value each, rank by EV

v1 scope (deliberate, documented):
  * Uses only line_match=True, standard-tier legs. A demon/goblin line differs
    from any book line, so its true probability needs a full stat distribution
    (a later stage), not a single devigged book number. Including them now would
    fabricate EV. They are surfaced separately for manual review.
  * EV assumes leg independence. Same-team legs are flagged (corr_flag) because
    real correlation raises the EV of same-direction same-game stacks beyond
    this estimate -- upside the number doesn't yet capture.

A slip is only recommended if its EV clears `ev_threshold`. "No play" is a
valid, common output.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from itertools import combinations
from pathlib import Path

from batch_pickem.ev import EntryEV, best_entry_type
from batch_pickem.payouts import DEFAULT_PAYOUTS, PayoutTable

ROOT = Path(__file__).resolve().parent.parent
MATCHED_JSONL = ROOT / "data" / "matched_latest.jsonl"

MAX_POOL = 16          # top legs (by prob) fed to the combinatorial search
MIN_LEG_PROB = 0.55    # discard legs without meaningful edge
DEFAULT_EV_THRESHOLD = 0.05  # require >5% expected profit to recommend
KELLY_FRACTION = 0.25  # stake a quarter of full-Kelly (variance control)


@dataclass
class Leg:
    player: str
    team: str
    stat: str
    side: str          # "over" | "under"
    prob: float        # fair probability the chosen side hits
    pp_line: float
    n_books: int


@dataclass
class Entry:
    entry_type: str
    n_legs: int
    ev: float
    return_multiple: float
    win_prob: float
    all_hit_prob: float
    kelly: float              # full-Kelly stake fraction
    stake_fraction: float     # recommended fractional-Kelly stake of bankroll
    corr_flag: bool           # legs share a team -> independence understates EV
    legs: list[dict] = field(default_factory=list)


def build_legs(matched: list[dict], min_prob: float = MIN_LEG_PROB) -> list[Leg]:
    legs: list[Leg] = []
    for m in matched:
        if not m.get("line_match"):
            continue
        if (m.get("pp_tier") or "standard") != "standard":
            continue
        po, pu = m.get("fair_prob_over"), m.get("fair_prob_under")
        if po is None or pu is None:
            continue
        side, prob = ("over", po) if po >= pu else ("under", pu)
        if prob < min_prob:
            continue
        legs.append(
            Leg(
                player=m.get("player", ""),
                team=m.get("player_team", "") or "",
                stat=m.get("pp_stat", ""),
                side=side,
                prob=round(prob, 4),
                pp_line=m.get("pp_line"),
                n_books=m.get("n_books", 0),
            )
        )
    legs.sort(key=lambda l: l.prob, reverse=True)
    return legs


def _legal(combo: tuple[Leg, ...]) -> bool:
    players = [l.player for l in combo]
    if len(set(players)) != len(players):
        return False  # no player twice
    teams = {l.team for l in combo if l.team}
    # PrizePicks requires 2+ distinct teams. If team data is missing for any
    # leg we can't verify it -> allow but the caller flags it.
    if all(l.team for l in combo) and len(teams) < 2:
        return False
    return True


def _corr_flag(combo: tuple[Leg, ...]) -> bool:
    teams = [l.team for l in combo if l.team]
    return len(teams) != len(set(teams))


def optimize(
    legs: list[Leg],
    payouts: PayoutTable = DEFAULT_PAYOUTS,
    ev_threshold: float = DEFAULT_EV_THRESHOLD,
    max_results: int = 10,
    sizes: range = range(2, 7),
) -> list[Entry]:
    """Search legal combinations of the top legs and rank by EV."""
    pool = legs[:MAX_POOL]
    entries: list[Entry] = []
    for size in sizes:
        for combo in combinations(pool, size):
            if not _legal(combo):
                continue
            probs = [l.prob for l in combo]
            ev = best_entry_type(probs, payouts)
            if ev is None or ev.ev < ev_threshold:
                continue
            entries.append(_to_entry(ev, combo))
    entries.sort(key=lambda e: e.ev, reverse=True)
    return _diversify(entries, max_results)


def _to_entry(ev: EntryEV, combo: tuple[Leg, ...]) -> Entry:
    return Entry(
        entry_type=ev.entry_type,
        n_legs=ev.n_legs,
        ev=round(ev.ev, 4),
        return_multiple=round(ev.return_multiple, 4),
        win_prob=round(ev.win_prob, 4),
        all_hit_prob=round(ev.all_hit_prob, 4),
        kelly=ev.kelly,
        stake_fraction=round(ev.kelly * KELLY_FRACTION, 4),
        corr_flag=_corr_flag(combo),
        legs=[asdict(l) for l in combo],
    )


def _diversify(entries: list[Entry], k: int, max_overlap: int = 2) -> list[Entry]:
    """Greedily keep top entries that don't overlap too heavily with kept ones.

    The raw ranking is dominated by near-duplicates sharing the best legs;
    limiting shared legs gives the user genuinely different slips to choose from.
    """
    kept: list[Entry] = []
    for e in entries:
        e_players = {l["player"] for l in e.legs}
        if all(len(e_players & {l["player"] for l in kp.legs}) <= max_overlap for kp in kept):
            kept.append(e)
        if len(kept) >= k:
            break
    return kept


def load_matched(path: Path = MATCHED_JSONL) -> list[dict]:
    if not path.exists():
        raise RuntimeError(
            f"No matched props at {path}. Run the matcher first: "
            "python -m batch_pickem.match (needs an Odds API key)."
        )
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def format_entry(e: Entry, rank: int) -> str:
    head = (
        f"#{rank}  {e.n_legs}-leg {e.entry_type.upper()}  "
        f"EV {e.ev:+.1%}  win {e.win_prob:.0%}  stake {e.stake_fraction:.1%} of bankroll  "
        f"(all-hit {e.all_hit_prob:.0%}, return x{e.return_multiple:.2f})"
    )
    if e.corr_flag:
        head += "  [same-game stack: true EV likely higher]"
    lines = [head]
    for l in e.legs:
        team = f" ({l['team']})" if l["team"] else ""
        lines.append(
            f"     {l['side'].upper():<5} {l['player']}{team} "
            f"{l['stat']} {l['pp_line']}   p={l['prob']:.3f} [{l['n_books']} books]"
        )
    return "\n".join(lines)


def run(ev_threshold: float = DEFAULT_EV_THRESHOLD) -> list[Entry]:
    matched = load_matched()
    legs = build_legs(matched)
    print(f"Usable legs (standard, line-matched, p>={MIN_LEG_PROB}): {len(legs)}")
    if not legs:
        print("\nNo usable legs -> NO PLAY.")
        return []

    entries = optimize(legs, ev_threshold=ev_threshold)
    if not entries:
        print(f"\nNo entry clears EV threshold {ev_threshold:+.0%} -> NO PLAY.")
        return []

    print(f"\nTop {len(entries)} recommended entries:\n")
    for i, e in enumerate(entries, 1):
        print(format_entry(e, i))
        print()

    out = ROOT / "data" / "recommendations_latest.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(asdict(e)) + "\n")
    print(f"Saved -> {out}")
    return entries


if __name__ == "__main__":
    import sys

    try:
        run()
    except RuntimeError as e:
        print(f"\n{e}", file=sys.stderr)
        sys.exit(1)
