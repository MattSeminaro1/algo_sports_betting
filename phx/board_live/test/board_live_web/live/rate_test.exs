defmodule BoardLiveWeb.RateTest do
  @moduledoc "rate/2 is pure -- tested directly, no LiveView, no timing flakiness."
  use ExUnit.Case, async: true
  alias BoardLiveWeb.DashboardLive

  test "computes a per-second rate from a count delta and elapsed ms" do
    assert DashboardLive.rate(50, 1000) == 50.0
    assert DashboardLive.rate(25, 500) == 50.0
    assert DashboardLive.rate(0, 1000) == 0.0
  end

  test "zero or negative elapsed time yields 0.0 rather than a division error" do
    assert DashboardLive.rate(10, 0) == 0.0
    assert DashboardLive.rate(10, -5) == 0.0
  end
end
