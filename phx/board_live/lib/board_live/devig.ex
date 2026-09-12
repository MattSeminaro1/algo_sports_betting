defmodule BoardLive.Devig do
  @moduledoc """
  American odds <-> probability, and vig removal. Ported from shared/devig.py
  -- multiplicative method only (proportional normalization, the industry
  default). shared/devig.py also has "additive" and "power" methods for
  lopsided lines; not ported here to keep this to what BoardLive.Matcher
  actually uses. Add them if a real need shows up, not speculatively.

  A sportsbook's two-way price (Over/Under) has an overround -- the two
  implied probabilities sum to >1, and the excess is the book's margin
  (vig). Removing it recovers the book's estimate of the true probability,
  which is the sharp signal PrizePicks gets compared against.
  """

  @doc "Implied probability (including vig) of an American-odds price."
  def american_to_prob(american) when is_number(american) and american != 0 do
    if american > 0 do
      100.0 / (american + 100.0)
    else
      -american / (-american + 100.0)
    end
  end

  @doc """
  Remove vig from a two-outcome market via proportional normalization: each
  side keeps its share of the total implied probability.

  Returns `%{prob_over:, prob_under:, overround:}`. `overround` is the raw
  implied-probability sum minus 1 -- the book's margin, kept for callers
  that want to report it (e.g. as a confidence signal), same as
  shared/devig.py's DevigResult.
  """
  def devig_two_way(over_american, under_american) do
    raw_over = american_to_prob(over_american)
    raw_under = american_to_prob(under_american)
    overround = raw_over + raw_under - 1.0
    total = raw_over + raw_under

    %{
      prob_over: raw_over / total,
      prob_under: raw_under / total,
      overround: overround
    }
  end
end
