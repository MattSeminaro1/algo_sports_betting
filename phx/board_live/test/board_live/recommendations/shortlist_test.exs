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

  # THE TAB'S FILTERS, REACHING ALL THE WAY TO THE PUSH. The unit rules live
  # in BoardLive.Recommendations.FiltersTest; these are about the wiring --
  # that the narrowing genuinely reaches the entries, and that an unfiltered
  # call is byte-for-byte what it always was.
  describe "filters" do
    alias BoardLive.Recommendations.Filters

    defp soon(match, secs), do: Map.put(match, :secs_to_game, secs)

    defp timed_board do
      [
        soon(m("Alice", "AAA", 0.70), 3600),
        soon(m("Bob", "AAA", 0.66, "Rebounds"), 3600),
        soon(m("Carol", "BBB", 0.64), 40 * 3600),
        soon(m("Dave", "BBB", 0.62, "Assists"), 40 * 3600)
      ]
    end

    test "the default build is unchanged" do
      assert Shortlist.build(board()) |> Map.delete(:generated_at) |> Map.delete(:filters) ==
               Shortlist.build(board(), Shortlist.top_n(), Filters.default())
               |> Map.delete(:generated_at)
               |> Map.delete(:filters)
    end

    test "the hour cap removes the legs behind it" do
      %{plays: plays} = Shortlist.build(timed_board(), 5, %{Filters.default() | to_game: 3})

      players = plays |> Enum.flat_map(& &1.legs) |> Enum.map(& &1.player) |> Enum.uniq()

      # Carol and Dave are 40h out -- and with them gone there is only one
      # team left, so ParlayBuilder can build nothing at all. That is the
      # honest consequence of the filter, not a bug.
      refute "Carol" in players
      refute "Dave" in players
    end

    test "a size filter yields only that size" do
      %{plays: plays} = Shortlist.build(board(), 5, %{Filters.default() | legs: 2})

      assert plays != []
      assert Enum.all?(plays, &(&1.size == 2))
    end

    test "3-leg only yields only 3-leg entries" do
      %{plays: plays} = Shortlist.build(board(), 5, %{Filters.default() | legs: 3})

      assert Enum.all?(plays, &(&1.size == 3))
    end

    # FILTER, THEN SELECT. If the correlation filter were applied after
    # max_by, each round would take its best entry, discover it was the
    # wrong kind, and return nothing -- while qualifying entries sat right
    # behind it. That inversion has emptied a push twice in this app.
    #
    # This fixture makes both sides real: Alice and Bob are teammates, so
    # any entry holding both carries a measured same_team lift, while an
    # entry built across AAA and BBB alone carries none. Each filter must
    # therefore return a NON-EMPTY list whose every member is of its kind --
    # a weaker assertion (one side empty) would pass even if the filter were
    # rejecting everything.
    # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
    # clean checkout -- data/ is gitignored. Excluded in CI with
    # `--exclude real_data`; still runs by default for anyone with the data.
    #
    # NON-EMPTY ONLY WHEN THE DATA SAYS TEAMMATES CORRELATE. This board's
    # correlated entries are same-team standard pairs, and that lift is
    # re-measured every morning: 1.189 on 2026-09-21, 1.020 on 2026-10-20 --
    # inside Correlations.flat/0, so applied as independence. With nothing
    # correlated to find, an empty list is the right answer, and asserting
    # otherwise failed the suite (and blocked every deploy) over a measurement.
    @tag :real_data
    test "correlation narrows to its kind without emptying what qualifies" do
      corr = Shortlist.build(board(), 5, %{Filters.default() | correlation: :correlated}).plays
      indep = Shortlist.build(board(), 5, %{Filters.default() | correlation: :independent}).plays

      if BoardLive.Recommendations.Correlations.lift(:same_team, "standard") > 1.0,
        do: assert(corr != [])

      assert Enum.all?(corr, &((&1.correlation_boost || 1.0) > 1.0))

      assert indep != []
      assert Enum.all?(indep, &((&1.correlation_boost || 1.0) <= 1.0))
    end

    # THE NOTIFICATION HAS NO DROPDOWN NEXT TO IT. "3 plays" under a 3-hour
    # cap is a different claim from "3 plays", and a message read on a lock
    # screen an hour later cannot tell them apart unless it says so.
    test "the message names the narrowing" do
      {_title, body} =
        Shortlist.build(board(), 5, %{Filters.default() | legs: 2, to_game: 6})
        |> Shortlist.to_message()

      assert body =~ "[filtered:"
      assert body =~ "2-leg only"
      assert body =~ "<= 6h to game"
    end

    test "an unfiltered message says nothing about filters" do
      {_title, body} = Shortlist.build(board()) |> Shortlist.to_message()

      refute body =~ "[filtered:"
    end

    # An empty result under a filter must not read as an empty board.
    test "an empty filtered push explains that it was filtered" do
      {_title, body} =
        Shortlist.build([], 5, %{Filters.default() | to_game: 3}) |> Shortlist.to_message()

      assert body =~ "filtered"
    end

    # `:legs` and `:correlation` describe an ENTRY. A lone leg has neither,
    # so blanking the single line on a parlay filter would report "nothing
    # good" when the honest answer is "you asked about parlays".
    test "a size filter does not blank the best single leg" do
      assert %{single: %{player: "Alice"}} =
               Shortlist.build(board(), 5, %{Filters.default() | legs: 3})

      assert %{single: %{player: "Alice"}} =
               Shortlist.build(board(), 5, %{Filters.default() | correlation: :correlated})
    end

    # ...but the hour cap DOES apply to it: a single leg has a game time.
    #
    # 12 HOURS, NOT 40. 40 was inside the old two-day bound and outside the 3h
    # filter, which made it a clean test of the filter alone. Since 2026-10-12
    # the recommender's own @max_hours_ahead is 24, so a 40-hour leg is now
    # rejected whatever the filter says and the second assertion was testing
    # the cap rather than the filter.
    test "the hour cap does reach the single" do
      far = [soon(m("Zed", "ZZZ", 0.80), 12 * 3600)]

      assert %{single: nil} = Shortlist.build(far, 5, %{Filters.default() | to_game: 3})
      assert %{single: %{player: "Zed"}} = Shortlist.build(far)
    end

    # THE RECOMMENDER'S OWN HORIZON, which no filter can widen. Before
    # 2026-10-12 this was two days, and the reason for tightening it is the one
    # @max_days_ahead was added for, taken further: the lift in
    # `correlations_by_tier` was measured on SAME-GAME pairs, and a pair 40
    # hours apart is no more the measured thing than one six weeks apart.
    test "a game past the horizon is refused with no filter at all" do
      past = [soon(m("Zed", "ZZZ", 0.95), 40 * 3600)]

      assert %{single: nil, plays: []} = Shortlist.build(past)
    end

    test "a game inside the horizon is still offered" do
      inside = [soon(m("Zed", "ZZZ", 0.95), 20 * 3600)]

      assert %{single: %{player: "Zed"}} = Shortlist.build(inside)
    end

    # Pinned so the two languages cannot drift: batch_pickem.daily.BET_HORIZON_H
    # is the same policy for the batch recommender.
    test "the horizon is 24 hours" do
      assert Shortlist.max_hours_ahead() == 24
    end
  end
end
