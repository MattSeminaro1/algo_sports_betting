defmodule BoardLive.PayoutsTest do
  @moduledoc "Same measured values as batch_pickem/payouts.py's own POWER_MULT."
  use ExUnit.Case, async: true
  alias BoardLive.Payouts

  test "power_multiplier/1 matches the measured 2-pick and 3-pick values" do
    assert Payouts.power_multiplier(2) == 3.0
    assert Payouts.power_multiplier(3) == 6.0
  end

  test "power_multiplier/1 is nil for a size with no known table entry" do
    assert Payouts.power_multiplier(0) == nil
    assert Payouts.power_multiplier(99) == nil
  end

  test "breakeven_prob/1 is the reciprocal of the multiplier" do
    assert_in_delta Payouts.breakeven_prob(2), 1 / 3, 1.0e-9
    assert_in_delta Payouts.breakeven_prob(3), 1 / 6, 1.0e-9
  end

  test "breakeven_prob/1 is nil when the multiplier is unknown" do
    assert Payouts.breakeven_prob(99) == nil
  end
end
