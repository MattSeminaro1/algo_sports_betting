"""Compare Kalshi prediction-market prices to the sharp sportsbook consensus.

For each MLB game we devig the sportsbook moneyline consensus into a true win
probability per team, then compare it to Kalshi's price for that team's YES
contract. Because Kalshi has a real bid/ask spread, we evaluate against the
price you'd actually TRANSACT at:

  buy YES  -> you pay the ASK; edge = true_prob - yes_ask
  the mid  -> shown for reference (where the market "is")

Only edges that clear the ask (net of the spread) are actionable. This is the
honest test of whether these markets are soft or already efficient.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from shared.devig import american_to_prob
from prediction.kalshi import KalshiMarket, SERIES, fetch_series_markets
from shared.feeds.oddsapi import OddsClient


@dataclass
class GameConsensus:
    away_team: str
    home_team: str
    date: str               # UTC date of the game
    prob: dict[str, float]  # full team name -> devigged consensus win prob


def sportsbook_consensus(sport_key: str = "baseball_mlb") -> list[GameConsensus]:
    """Devig each book's moneyline, then take the median true prob per team."""
    client = OddsClient()
    games = client._get(
        f"/sports/{sport_key}/odds",
        {"regions": "us", "markets": "h2h", "oddsFormat": "american"},
    )
    out: list[GameConsensus] = []
    for g in games:
        away, home = g["away_team"], g["home_team"]
        date = g.get("commence_time", "")[:10]
        away_probs, home_probs = [], []
        for bm in g.get("bookmakers", []):
            outs = {o["name"]: o["price"] for o in bm["markets"][0]["outcomes"]}
            if away in outs and home in outs:
                # devig this book's two-way moneyline into true probabilities
                pa = american_to_prob(outs[away])
                ph = american_to_prob(outs[home])
                tot = pa + ph
                away_probs.append(pa / tot)
                home_probs.append(ph / tot)
        if away_probs:
            out.append(GameConsensus(away, home, date, {
                away: statistics.median(away_probs),
                home: statistics.median(home_probs),
            }))
    return out


@dataclass
class Edge:
    game: str
    team: str
    kalshi_ask: float
    kalshi_mid: float | None
    kalshi_spread: float | None
    true_prob: float
    edge_vs_ask: float      # true_prob - ask (actionable, net of spread)
    edge_vs_mid: float | None
    volume_24h: float


def _match_team(kalshi_team: str, teams: list[str]) -> str | None:
    """Kalshi short name (e.g. 'Los Angeles D') -> full Odds API team name."""
    k = kalshi_team.lower().strip()
    for t in teams:
        if t.lower().startswith(k):
            return t
    return None


def find_edges(min_edge: float = 0.0) -> list[Edge]:
    games = sportsbook_consensus()
    markets = fetch_series_markets(SERIES["mlb_game"])
    # index consensus by (team name, date) so we compare the SAME game -- a
    # matchup recurs across a series, and matching team-only compares a thin
    # future game's price to today's line (spurious edges).
    team_prob: dict[tuple[str, str], tuple[str, float]] = {}
    all_team_names: set[str] = set()
    for gc in games:
        label = f"{gc.away_team} @ {gc.home_team}"
        for team, p in gc.prob.items():
            team_prob[(team, gc.date)] = (label, p)
            all_team_names.add(team)

    edges: list[Edge] = []
    for m in markets:
        if not m.yes_ask:
            continue
        full = _match_team(m.team, list(all_team_names))
        if not full:
            continue
        key = (full, m.date)
        if key not in team_prob:
            continue  # no sportsbook line for this team on this date
        label, p = team_prob[key]
        edge_ask = p - m.yes_ask
        if edge_ask < min_edge:
            continue
        edges.append(Edge(
            game=label, team=full, kalshi_ask=m.yes_ask, kalshi_mid=m.mid,
            kalshi_spread=m.spread, true_prob=round(p, 4),
            edge_vs_ask=round(edge_ask, 4),
            edge_vs_mid=round(p - m.mid, 4) if m.mid else None,
            volume_24h=m.volume_24h,
        ))
    edges.sort(key=lambda e: e.edge_vs_ask, reverse=True)
    return edges


def run() -> list[Edge]:
    all_edges = find_edges(min_edge=-1.0)  # include everything to see the landscape
    print(f"Matched {len(all_edges)} Kalshi MLB contracts to sportsbook consensus\n")
    print(f"{'game':<34}{'team':<22}{'ask':>6}{'mid':>6}{'sprd':>6}{'true':>7}{'edge*':>8}{'vol':>7}")
    for e in all_edges:
        mid = f"{e.kalshi_mid:.2f}" if e.kalshi_mid else "  -"
        sp = f"{e.kalshi_spread:.2f}" if e.kalshi_spread else "  -"
        print(f"{e.game[:33]:<34}{e.team[:21]:<22}{e.kalshi_ask:>6.2f}{mid:>6}{sp:>6}"
              f"{e.true_prob:>7.2f}{e.edge_vs_ask:>+8.2f}{e.volume_24h:>7.0f}")
    actionable = [e for e in all_edges if e.edge_vs_ask > 0]
    print(f"\n* edge vs ASK (what you'd pay). Actionable (edge>0): {len(actionable)}")
    return all_edges


if __name__ == "__main__":
    run()
