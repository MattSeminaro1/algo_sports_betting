defmodule BoardLive.TickerTest do
  @moduledoc """
  Guards the thing that prompted this fix: a fake quote must pair a player
  with one of THEIR sport's markets, and the line must look like a real prop
  line for that market -- not a uniform draw that could put a football
  passing-yards number on a baseball hitter.
  """
  use ExUnit.Case, async: true

  # player -> markets that actually belong to their sport, mirrored here
  # (not by calling into the module's own attribute) so this test would
  # still catch a typo'd mapping inside the module.
  @valid_markets_by_player %{
    "A. Judge" => ~w(hits total_bases runs),
    "S. Ohtani" => ~w(hits total_bases strikeouts),
    "J. Allen" => ~w(passing_yards passing_tds rushing_yards),
    "N. Jokic" => ~w(points rebounds assists),
    "C. McCaffrey" => ~w(rushing_yards receptions receiving_yards)
  }

  @sport_by_player %{
    "A. Judge" => "baseball_mlb",
    "S. Ohtani" => "baseball_mlb",
    "J. Allen" => "americanfootball_nfl",
    "N. Jokic" => "basketball_nba",
    "C. McCaffrey" => "americanfootball_nfl"
  }

  @market_ranges %{
    "hits" => {0.5, 2.5},
    "total_bases" => {1.5, 3.5},
    "runs" => {0.5, 1.5},
    "strikeouts" => {4.5, 8.5},
    "passing_yards" => {175.5, 325.5},
    "passing_tds" => {0.5, 2.5},
    "rushing_yards" => {40.5, 95.5},
    "points" => {15.5, 32.5},
    "rebounds" => {5.5, 12.5},
    "assists" => {4.5, 10.5},
    "receptions" => {3.5, 8.5},
    "receiving_yards" => {35.5, 85.5}
  }

  test "every draw pairs a player with one of their own sport's markets" do
    for i <- 1..500 do
      %{player: player, market: market} = BoardLive.Ticker.random_quote(i)
      allowed = Map.fetch!(@valid_markets_by_player, player)

      assert market in allowed,
             "#{inspect(market)} is not a real market for #{player} " <>
               "(allowed: #{inspect(allowed)}) -- this is the exact bug that " <>
               "prompted the fix, don't reintroduce it"
    end
  end

  test "every line falls in its market's realistic range and lands on a half-point" do
    for i <- 1..500 do
      %{market: market, line: line} = BoardLive.Ticker.random_quote(i)
      {lo, hi} = Map.fetch!(@market_ranges, market)

      assert line >= lo and line <= hi,
             "#{market} line #{line} outside realistic range #{lo}-#{hi}"

      assert line != trunc(line), "#{market} line #{line} is a whole number, not a half-point"
    end
  end

  test "odds are always legal American prices on both sides" do
    for i <- 1..500 do
      %{over_american: over, under_american: under} = BoardLive.Ticker.random_quote(i)

      for odds <- [over, under] do
        assert is_integer(odds)
        # American odds have no value strictly between -100 and 100 --
        # that dead zone isn't a price anything can quote.
        assert odds <= -100 or odds >= 100, "#{odds} is not a legal American price"
      end

      # A real two-way player prop is vig'd both ways -- plus money on both
      # sides would be the book giving away free EV, which doesn't happen.
      refute over > 0 and under > 0,
             "over #{over} and under #{under} can't both be plus money"
    end
  end

  test "every draw carries a real sport, consistent with the player's own market set" do
    for i <- 1..500 do
      %{player: player, sport: sport} = BoardLive.Ticker.random_quote(i)
      assert sport == Map.fetch!(@sport_by_player, player)
    end
  end
end
