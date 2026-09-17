defmodule BoardLive.Recommendations.ShortlistTest do
  @moduledoc """
  The three plays a push carries, and the one thing it must never carry.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Shortlist

  defp m(player, team, prob, market \\ "Points") do
    %{
      player: player,
      player_team: team,
      sport: "basketball_nba",
      market: market,
      pp_line: 25.5,
      fair_prob_over: prob,
      fair_prob_under: 1.0 - prob
    }
  end

  # Two teams, because ParlayBuilder requires 2+ distinct teams per parlay.
  defp board do
    [
      m("Alice", "AAA", 0.70),
      m("Bob", "AAA", 0.66, "Rebounds"),
      m("Carol", "BBB", 0.64),
      m("Dave", "BBB", 0.62, "Assists")
    ]
  end

  test "picks the single highest-edge leg" do
    assert %{single: %{player: "Alice"}} = Shortlist.build(board())
  end

  test "returns one parlay per size, not five" do
    sizes = Shortlist.build(board()).parlays |> Enum.map(& &1.size)
    assert sizes == [2, 3]
  end

  # THE POINT OF THE WHOLE MODULE'S EXCLUSION RULE.
  #
  # BoardLive.Correlation surfaces same-team pairs as a signal. Every EV number
  # in this app multiplies each leg's own devigged probability, which assumes
  # the legs are independent -- roughly fine across different games, plainly
  # wrong inside one. A same-team stack priced that way overstates its EV in
  # the confident direction, and a push has no surrounding page to carry the
  # caveat. So a pushed parlay must always span at least two teams.
  test "never pushes a same-team-only parlay" do
    for p <- Shortlist.build(board()).parlays do
      teams = p.legs |> Enum.map(& &1.team) |> Enum.uniq()
      assert length(teams) > 1, "#{p.size}-leg parlay was a same-game stack: #{inspect(teams)}"
    end
  end

  test "a one-team board yields no parlays, and says so rather than inventing one" do
    one_team = [m("Alice", "AAA", 0.70), m("Bob", "AAA", 0.66, "Rebounds")]
    assert Shortlist.build(one_team).parlays == []
    # The single is still worth sending -- it carries no independence claim.
    assert %{single: %{player: "Alice"}} = Shortlist.build(one_team)
  end

  test "an empty board produces a message that says nothing is there" do
    {title, body} = Shortlist.build([]) |> Shortlist.to_message()
    assert title =~ "No plays"
    refute body =~ "EV"
  end

  # The numbers must never travel without the assumption behind them.
  test "the message always carries the independence caveat" do
    {_title, body} = Shortlist.build(board()) |> Shortlist.to_message()
    assert body =~ "independent legs"
    assert body =~ "re-check"
  end

  test "the message names players, sides and lines, not just percentages" do
    {title, body} = Shortlist.build(board()) |> Shortlist.to_message()
    assert title =~ "Alice"
    assert body =~ "SINGLE"
    assert body =~ "2-LEG"
    assert body =~ "25.5"
  end
end
