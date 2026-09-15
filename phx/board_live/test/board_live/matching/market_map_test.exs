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

  test "known_markets_map/0 is the real map the Coverage tab renders, not a copy" do
    map = MarketMap.known_markets_map()
    assert map["player_home_runs"] == "Home Runs"
    # Same source both callers read from -- to_stat_type/1 is just Map.get
    # against this map, so the two can never disagree.
    for {market_key, stat_type} <- map do
      assert MarketMap.to_stat_type(market_key) == stat_type
    end
  end
end
