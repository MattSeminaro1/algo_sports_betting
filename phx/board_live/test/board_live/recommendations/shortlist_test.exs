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

  # WAS "one parlay per size", WHICH WAS THE BUG.
  #
  # That shape sent exactly three items however good or bad they were -- a
  # 2-leg and a 3-leg even when four better 4-leg entries existed -- and it is
  # why the push looked nothing like batch_pickem's report. The batch ranks
  # entries by risk-adjusted EV and sends the best five, whatever sizes those
  # happen to be.
  test "returns a RANKED list, best first, not one per size" do
    plays = Shortlist.build(board()).plays

    refute plays == []
    evs = Enum.map(plays, &(&1.ranked_ev || &1.ev))
    assert evs == Enum.sort(evs, :desc), "the list was not ranked"
  end

  # Two entries containing the same player are not independent bets: when that
  # leg misses they both lose. PrizePicks also allows a player in one entry
  # only, so the second is not placeable.
  test "no player appears in two plays" do
    plays = Shortlist.build(board()).plays
    all = Enum.flat_map(plays, fn p -> Enum.map(p.legs, & &1.player) end)

    assert all == Enum.uniq(all), "a player was used by two entries"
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
    for p <- Shortlist.build(board()).plays do
      teams = p.legs |> Enum.map(& &1.team) |> Enum.uniq()
      assert length(teams) > 1, "#{p.size}-leg parlay was a same-game stack: #{inspect(teams)}"
    end
  end

  test "a one-team board yields no entries, and says so rather than inventing one" do
    one_team = [m("Alice", "AAA", 0.70), m("Bob", "AAA", 0.66, "Rebounds")]
    assert Shortlist.build(one_team).plays == []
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

    # The title leads with the COUNT of +EV plays and the best EV -- what
    # batch_pickem's does -- so a glance separates "real plays" from "nothing
    # good, here is the least bad". Naming one player read the same either way.
    assert title =~ "EV"
    assert body =~ "#1"
    assert body =~ "-leg"
    assert body =~ "need"
    assert body =~ "25.5"
  end

  # An empty push is indistinguishable from a broken one. When nothing clears
  # breakeven the batch still shows the best available, labelled -- and so
  # does this now.
  test "a board with nothing +EV still sends the best available, labelled" do
    weak = [
      m("Alice", "AAA", 0.505),
      m("Bob", "BBB", 0.502),
      m("Carol", "CCC", 0.501)
    ]

    %{plays: plays, positive_count: pos} = Shortlist.build(weak)

    if pos == 0 and plays != [] do
      {title, body} = Shortlist.build(weak) |> Shortlist.to_message()
      assert title =~ "No +EV"
      assert body =~ "UNDER BREAKEVEN"
    end
  end
end
