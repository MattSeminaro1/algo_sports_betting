defmodule BoardLive.Recommendations.MovedRowWiringTest do
  @moduledoc """
  THE TEST THAT WOULD HAVE CAUGHT THE FIRST TWO ATTEMPTS AT THIS.

  Both earlier fixes for "it told me to bet the under on a demon" were tested by
  calling the new function directly, and both passed. Neither test touched the
  path the push actually takes, so neither could tell that the check was in the
  wrong place -- Matcher.reject_untakeable_side/2 runs at match time, and the row
  moves afterwards.

  Removing `reject_moved_rows()` from Shortlist.ranked_plays/3 left all 207
  recommendation tests green, including the ten that exercise the function
  itself, because every other fixture uses players who are not on the board at
  all. So this drives Shortlist.build/1 end to end with a player whose board row
  HAS moved, and asserts the play does not come out of it.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Recommendations.Shortlist

  @moved "Moved Wiring Tester"

  defp m(player, team, prob, market \\ "Points") do
    %{
      player: player,
      player_team: team,
      sport: "icehockey_nhl",
      market: market,
      pp_line: 25.5,
      fair_prob_over: prob,
      fair_prob_under: 1.0 - prob
    }
  end

  defp board_row(tier, wager_sides) do
    %{
      player: @moved,
      player_team: "AAA",
      league: "NHL",
      stat_type: "Points",
      tier: tier,
      wager_sides: wager_sides,
      line_score: 25.5,
      base_line_score: 25.5,
      is_discounted: false,
      flash?: false,
      start_time: nil,
      projection_id: "mw1",
      player_id: "mwp1",
      board_source: "scrape"
    }
  end

  defp with_board(rows, fun) do
    key = BoardLive.Names.name_key(@moved)
    had = BoardLive.Board.rows_for(key)
    :ets.insert(BoardLive.Board, {key, rows})

    try do
      fun.()
    after
      if had == [],
        do: :ets.delete(BoardLive.Board, key),
        else: :ets.insert(BoardLive.Board, {key, had})
    end
  end

  # The moved player carries the HIGHEST probability, so if the check is absent
  # it is the first leg the builder reaches for and lands in play #1. Two teams,
  # because ParlayBuilder requires 2+ distinct teams per parlay.
  defp matches do
    [
      m(@moved, "AAA", 0.72),
      m("Unmoved Bob", "AAA", 0.66, "Rebounds"),
      m("Unmoved Carol", "BBB", 0.64, "Assists"),
      m("Unmoved Dave", "BBB", 0.62, "Blocks")
    ]
  end

  defp players_in(shortlist) do
    Enum.flat_map(shortlist.plays, fn p -> Enum.map(p.legs, & &1.player) end)
  end

  test "a play is NOT built on a leg whose row became a demon" do
    with_board([board_row("demon", "over")], fn ->
      shortlist = Shortlist.build(matches())

      refute @moved in players_in(shortlist),
             "the push was built on a demon row, through the real pipeline"

      assert shortlist.plays != [],
             "excluding one leg emptied the whole push -- too blunt"
    end)
  end

  test "a play is NOT built on a leg whose row became a goblin" do
    with_board([board_row("goblin", "over")], fn ->
      refute @moved in players_in(Shortlist.build(matches()))
    end)
  end

  test "the same leg IS used while its row is still standard" do
    # The control. Without this the test above would pass just as well if the
    # filter rejected everything, or if the fixture never reached the builder.
    with_board([board_row("standard", "under_or_over")], fn ->
      assert @moved in players_in(Shortlist.build(matches())),
             "a perfectly good standard leg was dropped"
    end)
  end

  test "the single play is screened too, not only the parlays" do
    # `single` is a separate field built from its own selection, so a leg
    # rejected for the parlays could still arrive as the headline bet.
    with_board([board_row("demon", "over")], fn ->
      case Shortlist.build(matches()) do
        %{single: nil} -> :ok
        %{single: single} -> refute Map.get(single, :player) == @moved
      end
    end)
  end
end
