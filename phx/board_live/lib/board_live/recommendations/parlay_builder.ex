defmodule BoardLive.ParlayBuilder do
  @moduledoc """
  General 2-to-6-leg Power parlays built from currently matched props --
  distinct from BoardLive.Correlation's same-team CANDIDATE pairs (which
  exist to flag a possible positive-correlation signal). This is the
  opposite shape on purpose: REQUIRES at least 2 different teams per
  parlay, so a suggested entry isn't quietly a same-game stack (which
  correlation.py's whole thesis says needs a different EV treatment than
  independence gives it -- see BoardLive.Correlation's moduledoc). Every
  leg here is priced independently: joint = product of each leg's own fair
  probability, same INDEPENDENCE-ASSUMED caveat as Correlation carries.

  Each player contributes only their single best (highest-edge) currently
  matched leg (BoardLive.Correlation.best_leg_per_player/1, shared rather
  than re-derived) and only the top @default_top_k legs by edge are
  combined at all -- combinations grow fast (C(20,6) is 38,760), and
  ranking by edge first means the legs actually worth combining are the
  ones combined, not an exhaustive-but-pointless search of the whole board.
  """

  alias BoardLive.{Correlation, Payouts}

  @default_sizes 2..6
  @default_top_k 12
  @default_limit_per_size 5

  @doc """
  Ranked parlays for each size in `sizes` (default 2..6), each requiring at
  least 2 distinct teams among its legs. Returns a flat list, sorted by
  size then EV descending, capped at `limit_per_size` per size so a huge
  match list can't make one size dominate the table.
  """
  def possible_parlays(matches, opts \\ []) do
    sizes = Keyword.get(opts, :sizes, @default_sizes)
    top_k = Keyword.get(opts, :top_k, @default_top_k)
    limit_per_size = Keyword.get(opts, :limit_per_size, @default_limit_per_size)

    legs =
      matches
      |> Correlation.best_leg_per_player()
      |> Enum.sort_by(& &1.edge, :desc)
      |> Enum.take(top_k)

    for size <- sizes,
        combo <- combinations(legs, size),
        multi_team?(combo) do
      to_parlay(combo)
    end
    |> Enum.group_by(& &1.size)
    |> Enum.flat_map(fn {_size, parlays} ->
      parlays |> Enum.sort_by(& &1.ev, :desc) |> Enum.take(limit_per_size)
    end)
    |> Enum.sort_by(&{&1.size, -&1.ev})
  end

  defp multi_team?(legs), do: legs |> Enum.map(& &1.team) |> Enum.uniq() |> length() > 1

  defp to_parlay(legs) do
    size = length(legs)
    # INDEPENDENCE ASSUMED, same as BoardLive.Correlation -- each leg's own
    # devigged fair probability, multiplied, not a measured joint rate.
    joint = legs |> Enum.map(& &1.prob) |> Enum.reduce(1.0, &*/2)
    multiplier = Payouts.power_multiplier(size)
    breakeven = Payouts.breakeven_prob(size)

    %{
      size: size,
      legs: legs,
      teams: legs |> Enum.map(& &1.team) |> Enum.uniq() |> Enum.sort(),
      joint_prob_independent: Float.round(joint, 4),
      multiplier: multiplier,
      breakeven_prob: breakeven && Float.round(breakeven, 4),
      ev: multiplier && Float.round(joint * multiplier - 1, 4)
    }
  end

  # Elixir/Enum has no combinations/2 -- a small, standard recursive
  # generator. Fine at this scale (top_k defaults to 12; C(12,6) = 924,
  # summed across sizes 2..6 is ~2,500 total -- trivial).
  @doc false
  def combinations(_list, 0), do: [[]]
  def combinations([], _n), do: []

  def combinations([head | tail], n) do
    with_head = for c <- combinations(tail, n - 1), do: [head | c]
    with_head ++ combinations(tail, n)
  end
end
