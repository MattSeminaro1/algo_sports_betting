defmodule BoardLive.ParlayBuilderTest do
  use ExUnit.Case, async: true
  alias BoardLive.ParlayBuilder

  defp match_(overrides) do
    Map.merge(
      %{
        player: "Player",
        player_team: "NYY",
        sport: "baseball_mlb",
        market: "Home Runs",
        pp_line: 0.5,
        fair_prob_over: 0.6,
        fair_prob_under: 0.4
      },
      overrides
    )
  end

  describe "combinations/2" do
    test "size 0 is the single empty combination" do
      assert ParlayBuilder.combinations([1, 2, 3], 0) == [[]]
    end

    test "size larger than the list is impossible" do
      assert ParlayBuilder.combinations([1, 2], 3) == []
    end

    test "counts and contents match hand-computed C(4,2) = 6" do
      combos = ParlayBuilder.combinations([1, 2, 3, 4], 2)
      assert length(combos) == 6
      assert Enum.all?(combos, &(length(&1) == 2))

      assert MapSet.new(Enum.map(combos, &MapSet.new/1)) ==
               MapSet.new(
                 [[1, 2], [1, 3], [1, 4], [2, 3], [2, 4], [3, 4]]
                 |> Enum.map(&MapSet.new/1)
               )
    end
  end

  describe "possible_parlays/2 -- the 2-different-teams requirement" do
    test "a same-team-only pool produces zero parlays at every size" do
      matches = for p <- ~w(A B C), do: match_(%{player: p, player_team: "NYY"})
      assert ParlayBuilder.possible_parlays(matches) == []
    end

    test "two teams represented lets a 2-leg parlay form" do
      matches = [
        match_(%{player: "A", player_team: "NYY"}),
        match_(%{player: "B", player_team: "BOS"})
      ]

      [parlay] = ParlayBuilder.possible_parlays(matches, sizes: 2..2)
      assert parlay.size == 2
      assert Enum.sort(parlay.teams) == ["BOS", "NYY"]
    end

    test "a 3-leg parlay all from 2 teams still satisfies >= 2 teams" do
      matches = [
        match_(%{player: "A", player_team: "NYY"}),
        match_(%{player: "B", player_team: "NYY"}),
        match_(%{player: "C", player_team: "BOS"})
      ]

      [parlay] = ParlayBuilder.possible_parlays(matches, sizes: 3..3)
      assert parlay.size == 3
      assert Enum.sort(parlay.teams) == ["BOS", "NYY"]
    end

    test "a 3-leg combo drawn entirely from one team is excluded even when a second team exists elsewhere" do
      matches = [
        match_(%{player: "A", player_team: "NYY"}),
        match_(%{player: "B", player_team: "NYY"}),
        match_(%{player: "C", player_team: "NYY"}),
        match_(%{player: "D", player_team: "BOS"})
      ]

      parlays = ParlayBuilder.possible_parlays(matches, sizes: 3..3, limit_per_size: 100)
      refute Enum.any?(parlays, fn p -> p.teams == ["NYY"] end)
      assert Enum.all?(parlays, fn p -> length(p.teams) >= 2 end)
    end
  end

  describe "possible_parlays/2 -- payout math" do
    test "uses the real Power multiplier and breakeven for each size" do
      matches = [
        match_(%{player: "A", player_team: "NYY"}),
        match_(%{player: "B", player_team: "BOS"})
      ]

      [parlay] = ParlayBuilder.possible_parlays(matches, sizes: 2..2)
      assert parlay.multiplier == 3.0
      assert_in_delta parlay.breakeven_prob, 1 / 3, 1.0e-4
      assert_in_delta parlay.ev, parlay.joint_prob_independent * 3.0 - 1, 1.0e-9
    end

    test "joint probability is the independence product across all legs, not just 2" do
      matches = [
        match_(%{player: "A", player_team: "NYY", fair_prob_over: 0.6, fair_prob_under: 0.4}),
        match_(%{player: "B", player_team: "BOS", fair_prob_over: 0.5, fair_prob_under: 0.5}),
        match_(%{player: "C", player_team: "LAD", fair_prob_over: 0.55, fair_prob_under: 0.45})
      ]

      [parlay] = ParlayBuilder.possible_parlays(matches, sizes: 3..3)
      assert_in_delta parlay.joint_prob_independent, 0.6 * 0.5 * 0.55, 1.0e-4
    end
  end

  describe "possible_parlays/2 -- bounds" do
    test "each player contributes only their single best-edge leg" do
      weak =
        match_(%{
          player: "A",
          player_team: "NYY",
          market: "Hits",
          fair_prob_over: 0.51,
          fair_prob_under: 0.49
        })

      strong =
        match_(%{
          player: "A",
          player_team: "NYY",
          market: "Home Runs",
          fair_prob_over: 0.7,
          fair_prob_under: 0.3
        })

      other = match_(%{player: "B", player_team: "BOS"})

      [parlay] = ParlayBuilder.possible_parlays([weak, strong, other], sizes: 2..2)
      a_leg = Enum.find(parlay.legs, &(&1.player == "A"))
      assert a_leg.market == "Home Runs"
    end

    test "limit_per_size caps rows per size, ranked by EV" do
      matches =
        for i <- 1..6 do
          match_(%{player: "P#{i}", player_team: "TEAM#{i}", fair_prob_over: 0.5 + i / 100})
        end

      parlays = ParlayBuilder.possible_parlays(matches, sizes: 2..2, limit_per_size: 2)
      assert length(parlays) == 2
      assert [first, second] = parlays
      assert first.ev >= second.ev
    end

    test "an empty match list yields no parlays" do
      assert ParlayBuilder.possible_parlays([]) == []
    end
  end
end
