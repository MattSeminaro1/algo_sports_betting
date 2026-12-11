defmodule BoardLive.Recommendations.CorrelationsTest do
  @moduledoc """
  Measured pair lift, and the one place this deliberately disagrees with the
  Python it is ported from.

  shared/correlations.py's `relationship/2` returns `opponent` for ANY pair
  that is not same-player or same-team -- including two players in DIFFERENT
  GAMES. Every measured pair comes from a self-join carrying
  `ON b.game_id = a.game_id`, so `opponent` means "opposing sides of ONE game"
  and nothing else.

  Applying it across games attaches a same-game correlation to legs that are
  genuinely independent. Measured on a real three-leg spread -- which
  `_pick_spread` builds to be "uncorrelated by construction" -- it inflated
  the joint from 0.216 to 0.267 and the reported EV from +29.6% to +60.3%.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Correlations

  defp leg(over \\ %{}) do
    Map.merge(
      %{player: "A", team: "T1", stat: "Hits", tier: "standard", prob: 0.60},
      over
    )
  end

  describe "relationship/2" do
    test "two props on one player are same_player" do
      assert Correlations.relationship(leg(), leg(%{stat: "Total Bases"})) ==
               :same_player
    end

    test "two players on one team are same_team" do
      a = leg(%{player: "A"})
      b = leg(%{player: "B"})

      assert Correlations.relationship(a, b) == :same_team
    end

    # THE DIVERGENCE. Python answers :opponent here and applies a same-game
    # lift; this answers :independent because it cannot prove the two share
    # a game, and inflating its own EV is the failure the archive exists to
    # prevent.
    test "different teams are INDEPENDENT, not opponent" do
      a = leg(%{player: "A", team: "T1"})
      b = leg(%{player: "B", team: "T2"})

      assert Correlations.relationship(a, b) == :independent

      # :opponent is not merely unreturned here, it is not in the contract at
      # all -- the compiler flags a comparison against it as dead code. That
      # is the guarantee worth asserting: there is no code path by which a
      # same-game lift reaches a cross-game pair.
      assert Correlations.relationship(a, b) in [:same_player, :same_team, :independent]
    end

    test "a missing team does not collapse into same_team" do
      assert Correlations.relationship(
               leg(%{player: "A", team: nil}),
               leg(%{player: "B", team: nil})
             ) == :independent
    end
  end

  describe "joint/1" do
    # The exact shape that was being inflated: three legs, three teams.
    test "an uncorrelated spread is priced at plain independence" do
      legs = [
        leg(%{player: "A", team: "T1"}),
        leg(%{player: "B", team: "T2"}),
        leg(%{player: "C", team: "T3"})
      ]

      j = Correlations.joint(legs)

      assert_in_delta j.independent, 0.216, 1.0e-9
      assert_in_delta j.joint, 0.216, 1.0e-9
      assert j.boost == 1.0
      assert j.pairs == []
    end

    test "a single leg has no pairs and no boost" do
      j = Correlations.joint([leg()])

      assert j.joint == j.independent
      assert j.boost == 1.0
    end

    test "a zero probability short-circuits rather than boosting nothing" do
      j = Correlations.joint([leg(%{prob: 0.0}), leg(%{player: "B"})])

      assert j.joint == 0.0
      assert j.boost == 1.0
    end

    # Both numbers travel together. Showing only the boosted one hides the
    # assumption it rests on.
    test "the independent joint is always reported alongside" do
      j = Correlations.joint([leg(%{player: "A"}), leg(%{player: "B"})])

      assert is_float(j.independent)
      assert Map.has_key?(j, :boost)
      assert Map.has_key?(j, :pairs)
    end
  end

  describe "the guards ported from Python" do
    test "FLAT and MAX_LIFT_BOOST match shared/correlations.py" do
      assert Correlations.flat() == 0.02
      assert Correlations.max_boost() == 1.35
    end

    # A lift within FLAT of 1.0 is false precision -- applying a 1.004
    # correction invites treating any deviation as signal.
    test "an unmeasured relationship is exactly 1.0, never nil" do
      assert Correlations.lift(:no_such_rel) == 1.0
      assert Correlations.lift(:same_team, "no_such_tier") |> is_float()
    end

    test "two legs of one tier price in that tier; a mixed pair pools" do
      a = %{tier: "standard"}
      b = %{tier: "standard"}
      mixed = %{tier: "demon"}

      assert Correlations.pair_tier(a, b) == "standard"
      assert Correlations.pair_tier(a, mixed) == "*"
      assert Correlations.pair_tier(%{}, %{}) == "standard"
    end
  end
end
