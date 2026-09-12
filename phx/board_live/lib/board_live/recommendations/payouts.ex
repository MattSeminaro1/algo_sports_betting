defmodule BoardLive.Payouts do
  @moduledoc """
  PrizePicks Power payout multipliers, ported from batch_pickem/payouts.py.

  THESE NUMBERS ARE LOAD-BEARING AND VARY BY REGION/PROMO -- same warning
  the Python source carries. They're MEASURED from real entries captured
  off the account (data/pickem_capture, 2026-08-26), not a published table:

    wager 1749646963  2-pick  $20 -> $60   payouts {"2": {multiplier: 3}}
    wager 1749645064  3-pick  $20 -> $120  payouts {"3": {multiplier: 6}}

  Only Power (every leg must hit) is ported -- Flex isn't: payouts.py's own
  comment says its FLEX_MULT table has "REACHED BY NOTHING LIVE, and NEVER
  OBSERVED... twelve numbers, none of them corroborated by a placed entry."
  Porting unverified numbers into a second codebase doesn't make them any
  more real; if Flex ever gets corroborated there, port it then.
  """

  # {num_legs: all_correct_multiplier}. 4/5/6 are the published table,
  # extrapolated rather than measured the same way 2 and 3 were -- verify
  # against your own account before trusting a recommendation built on them.
  @power_mult %{
    1 => 1.5,
    2 => 3.0,
    3 => 6.0,
    4 => 10.0,
    5 => 20.0,
    6 => 37.5
  }

  @doc "The all-correct payout multiplier for an n-leg Power entry, or nil."
  def power_multiplier(n_legs), do: Map.get(@power_mult, n_legs)

  @doc "1 / multiplier -- the joint hit probability a Power entry needs to break even."
  def breakeven_prob(n_legs) do
    case power_multiplier(n_legs) do
      nil -> nil
      mult -> 1.0 / mult
    end
  end
end
