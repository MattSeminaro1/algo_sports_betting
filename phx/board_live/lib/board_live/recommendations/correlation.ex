defmodule BoardLive.Correlation do
  @moduledoc """
  "Possible parlays" for Recommendations: same-team pairs among currently
  matched props, priced with real PrizePicks Power payout math.

  THIS IS NOT research/correlation.py, and can't honestly claim to be.
  That module measures actual joint-hit rates from a full MLB season's game
  logs (align_by_date + Pearson correlation across
  MLBStats().dated_stat_series, MIN_SHARED_GAMES = 25) -- an empirical
  question. Answering it needs that season of per-game data and that MLB
  Stats API client, neither of which this app has, and porting a whole
  external stats client and a season of history wasn't a reasonable scope
  here. What IS built: same team is flagged as a correlation CANDIDATE --
  exactly the structural signal correlation.py exists to verify -- and EV
  is computed assuming INDEPENDENCE (joint = p_a * p_b), explicitly not the
  measured joint probability a real study would use.

  Directionally conservative, not optimistic, if correlation.py's own
  thesis is right: same-team teammates hitting their overs TOGETHER more
  often than independence predicts (positive lift) would mean the true
  joint probability is HIGHER than p_a * p_b, so an independence-assumed EV
  UNDERSTATES real EV rather than overstating it. Still a labeled
  simplification, not a verified edge -- see the Docs tab.
  """

  alias BoardLive.{Consensus, Lineups, Payouts}

  @doc """
  Candidate 2-leg same-team parlays built from `matches` (BoardLive.Matcher's
  own output shape -- needs :player, :player_team, :sport, :market, :pp_line,
  :fair_prob_over, :fair_prob_under). Each player contributes only their
  single best (highest-edge) currently matched leg: pairing every market
  against every other market for the same two players would blow up
  combinatorially for no real gain -- "this team's two best current edges"
  is the actual, sayable claim. Ranked by independence-assumed EV,
  descending.
  """
  def candidate_pairs(matches, n \\ 10) do
    matches
    |> best_leg_per_player()
    |> Enum.group_by(&{&1.team, &1.sport})
    |> Enum.flat_map(fn {{team, sport}, legs} -> pairs(team, sport, legs) end)
    |> Enum.sort_by(& &1.ev, :desc)
    |> Enum.take(n)
  end

  @doc false
  # Public: BoardLive.ParlayBuilder reuses this exact "one leg per player,
  # their best current edge" reduction rather than re-deriving it -- same
  # DRY reasoning as Replay.to_quote/1 being shared between the file
  # scan and the live socket.
  def best_leg_per_player(matches) do
    matches
    |> Enum.filter(&(Map.get(&1, :player_team) not in [nil, ""]))
    # COLLAPSE THE BOOKS FIRST. A prop quoted by seven books arrives as seven
    # matches, and choosing among them by line_edge means choosing the book
    # that disagrees most with PrizePicks -- which is usually the one that is
    # wrong. 34% of multi-book props on the live board were topped by a quote
    # a full point or more off the median. See BoardLive.Consensus.
    |> Consensus.by_prop()
    |> Enum.map(&to_leg/1)
    |> Enum.group_by(& &1.player)
    # Between a player's DIFFERENT props the old rule still holds: the softer
    # PrizePicks line wins and edge breaks ties. That was never the problem --
    # the problem was applying it across books quoting the SAME prop, where
    # "softest" means "most likely to be a bad quote". Trust breaks a tie
    # before edge does, so a corroborated leg beats a lone one at equal
    # displacement.
    |> Enum.map(fn {_player, legs} ->
      Enum.max_by(legs, &{Map.get(&1, :line_edge, 0.0), trust(&1), &1.edge})
    end)
  end

  defp trust(leg), do: Consensus.trust_weight(Map.get(leg, :confidence, "LOW"))

  # THE PRIZEPICKS LINE'S SIDE, not the book's -- the same correction made in
  # BoardLive.Matcher.put_pp_view/5, and it matters more here than anywhere.
  #
  # This feeds candidate_pairs/2, ParlayBuilder.possible_parlays/2 AND the
  # phone shortlist, so the old version put the book's-line answer into three
  # user-facing places at once. In the parlay builder it was worse than
  # cosmetic: joint probability is the PRODUCT of these, so an error on each
  # leg compounds across the entry.
  #
  # `prob` is a FLOOR whenever the lines differ (see put_pp_view for why
  # monotonicity guarantees it), which makes every EV computed downstream
  # conservative rather than optimistic. That is the right direction for a
  # number someone might bet on.
  defp to_leg(m) do
    side = Map.get(m, :pp_side) || legacy_side(m)
    prob = Map.get(m, :pp_prob_floor) || legacy_prob(m)

    %{
      player: m.player,
      team: Map.get(m, :player_team),
      sport: Map.get(m, :sport),
      market: m.market,
      pp_line: m.pp_line,
      side: side,
      prob: prob,
      edge: prob - 0.5,
      # How much softer the PrizePicks line is than the book's. Carried
      # through so rankings can prefer a displaced line over an exact one --
      # a 2% edge on a line 40% softer beats a 5% edge on the same number.
      line_edge: Map.get(m, :line_edge) || 0.0,
      # HOW MUCH THE EVIDENCE IS WORTH, from BoardLive.Consensus. Carried on
      # the leg itself so every consumer -- the tab, the parlay builder, the
      # phone push -- grades it the same way instead of three times.
      book: Map.get(m, :book),
      n_books: Map.get(m, :n_books, 1),
      dispersion: Map.get(m, :dispersion),
      rejected_books: Map.get(m, :rejected_books, []),
      confidence: Map.get(m, :confidence, "LOW"),
      # Needed for the did-not-play warning, which is per-LEAGUE: see
      # BoardLive.Recommendations.Dnp.
      league: Map.get(m, :league),
      tier: Map.get(m, :pp_tier),
      flash?: Map.get(m, :pp_flash, false),
      secs_to_game: Map.get(m, :secs_to_game),
      # IS HE ACTUALLY PLAYING. Three answers, not two -- :unknown (every
      # non-MLB league, which has no lineup feed here) is deliberately not
      # :unconfirmed, or every football prop would read as benched. See
      # BoardLive.Lineups.
      lineup: Lineups.status(m.player, Map.get(m, :league), Map.get(m, :player_team))
    }
  end

  # Matches predating put_pp_view/5 -- anything already in the archive, and
  # fixtures built before the field existed -- must still produce a leg.
  defp legacy_side(m) do
    if m.fair_prob_over >= m.fair_prob_under, do: "Over", else: "Under"
  end

  defp legacy_prob(m), do: max(m.fair_prob_over, m.fair_prob_under)

  defp pairs(team, sport, legs) do
    multiplier = Payouts.power_multiplier(2)
    breakeven = Payouts.breakeven_prob(2)

    legs
    |> unique_player_pairs()
    |> Enum.map(fn {a, b} ->
      # INDEPENDENCE ASSUMED -- see moduledoc. A real correlation study
      # would replace this product with a measured empirical joint prob.
      joint = a.prob * b.prob

      %{
        team: team,
        sport: sport,
        leg_a: a,
        leg_b: b,
        joint_prob_independent: Float.round(joint, 4),
        multiplier: multiplier,
        breakeven_prob: Float.round(breakeven, 4),
        ev: Float.round(joint * multiplier - 1, 4)
      }
    end)
  end

  # Every distinct unordered pair of DIFFERENT players among `legs` -- not
  # every ordered pair (which would double-count) and not a player paired
  # with themself.
  defp unique_player_pairs(legs) do
    indexed = Enum.with_index(legs)

    for {a, i} <- indexed,
        {b, j} <- indexed,
        i < j,
        do: {a, b}
  end
end
