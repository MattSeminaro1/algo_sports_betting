defmodule BoardLive.PeriodLeagueTest do
  @moduledoc """
  A first-quarter line is not a soft full-game line.

  PrizePicks lists period markets as their own leagues -- NFL1H, NFL1Q,
  NFL2H, CFB1H -- while the stat name stays "Receptions". BoardLive.MarketMap
  keys on the stat alone, so a first-QUARTER prop matched happily against a
  book quoting the FULL GAME:

      Malik Washington  NFL1Q receptions  pp 0.5  vs  book 3.5
      (caesars, draftkings, fanduel, hardrock, sleeper and underdog, all 3.5)

  line_edge came out 0.857 -- the largest on the board -- and monotonicity
  then "floored" P(over 0.5 in one quarter) at P(over 3.5 across four). Those
  are different quantities, so the floor guarantees nothing. Worse, these
  sorted FIRST precisely because the mismatch was biggest: one of them
  suppressed an entire push earlier the same day.

  batch_pickem is immune by omission -- NFL1H and NFL1Q are absent from its
  LEAGUES map, so it never prices them. These tests make that decision
  explicit here rather than accidental.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Matcher

  defp row(league) do
    %{
      player: "Malik Washington",
      player_team: "MIA",
      league: league,
      stat_type: "Receptions",
      tier: "standard",
      line_score: 0.5,
      base_line_score: 0.5,
      is_discounted: false,
      flash?: false,
      start_time: nil
    }
  end

  defp quote_ do
    %{
      player: "Malik Washington",
      market: "player_receptions",
      line: 3.5,
      over_american: -110,
      under_american: -110,
      book: "fanduel",
      sport: "americanfootball_nfl"
    }
  end

  test "a first-quarter prop does not match a full-game quote" do
    assert Matcher.match(quote_(), [row("NFL1Q")]) == nil
  end

  test "first-half and second-half are excluded too" do
    assert Matcher.match(quote_(), [row("NFL1H")]) == nil
    assert Matcher.match(quote_(), [row("NFL2H")]) == nil
    assert Matcher.match(quote_(), [row("CFB1H")]) == nil
  end

  # The full-game league must still match, or this guard would silently
  # delete the ordinary board along with the period markets.
  test "the full-game league still matches" do
    m = Matcher.match(quote_(), [row("NFL")])

    refute is_nil(m), "the guard removed ordinary NFL props"
    assert m.pp_line == 0.5
    assert m.book_line == 3.5
  end

  test "MLB and other leagues are untouched" do
    for league <- ~w(MLB CFB NBA WNBA SOCCER) do
      refute Matcher.period_league?(row(league)),
             "#{league} was mistaken for a period market"
    end
  end

  # Anchored at the END, so a league merely CONTAINING a digit-letter pair is
  # not caught. "R6" is an esports league, not a sixth period.
  test "the pattern is anchored and does not over-match" do
    refute Matcher.period_league?(row("R6"))
    refute Matcher.period_league?(row("CS2"))
    refute Matcher.period_league?(row("Dota2"))
    assert Matcher.period_league?(row("NFL1Q"))
  end

  test "a missing league is not treated as a period market" do
    refute Matcher.period_league?(%{})
    refute Matcher.period_league?(%{league: nil})
  end
end
