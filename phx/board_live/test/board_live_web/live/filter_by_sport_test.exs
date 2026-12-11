defmodule BoardLiveWeb.FilterBySportTest do
  @moduledoc "filter_by_sport/2 is pure -- tested directly."
  use ExUnit.Case, async: true
  alias BoardLiveWeb.DashboardLive

  @mlb %{player: "Aaron Judge", sport: "baseball_mlb"}
  @nba %{player: "Nikola Jokic", sport: "basketball_nba"}

  test "\"all\" returns everything untouched" do
    assert DashboardLive.filter_by_sport([@mlb, @nba], "all") == [@mlb, @nba]
  end

  test "a specific sport keeps only rows tagged with it" do
    assert DashboardLive.filter_by_sport([@mlb, @nba], "baseball_mlb") == [@mlb]
  end

  test "a row with no sport tag never matches a specific filter" do
    untagged = %{player: "Old Fixture"}
    assert DashboardLive.filter_by_sport([untagged], "baseball_mlb") == []
  end
end
