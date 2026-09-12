defmodule BoardLive.MarketMapTest do
  use ExUnit.Case, async: true
  alias BoardLive.MarketMap

  test "maps observed live markets to their real PrizePicks stat_type string" do
    assert MarketMap.to_stat_type("player_home_runs") == "Home Runs"
    assert MarketMap.to_stat_type("player_receptions") == "Receptions"
    assert MarketMap.to_stat_type("player_points") == "Points"
  end

  test "an unmapped market returns nil rather than guessing" do
    assert MarketMap.to_stat_type("player_total") == nil
    assert MarketMap.to_stat_type("some_market_never_seen") == nil
  end
end
