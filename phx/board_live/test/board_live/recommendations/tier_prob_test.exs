defmodule BoardLive.TierProbTest do
  @moduledoc """
  A goblin cannot be priced like a standard leg, and the phone push must not
  grade a tier differently from the batch report.

  This is a port of shared/boardedge.py's `tier_prob`, so the constants and
  the evidence gate are asserted here -- the two runtimes cannot import each
  other, and a drift between them would show up as the push and the report
  quietly recommending different entries from the same board.
  """
  use ExUnit.Case, async: true

  alias BoardLive.TierProb

  # shared/boardedge.py: MIN_GAMES = 20. GAMES, not legs: legs inside one
  # game are correlated, so 500 legs from 3 games is not a sample of 500.
  test "the evidence gate matches boardedge.MIN_GAMES" do
    assert TierProb.min_games() == 20
  end

  # An unstarted process must not take the recommendations path down with it.
  # for_tier/1 catches the exit and returns the inferred constant.
  test "an unavailable measurement degrades to the inferred constant" do
    assert %{source: "inferred", p: 0.75, tier: "goblin"} = TierProb.for_tier("goblin")
    assert %{source: "inferred", p: 0.25} = TierProb.for_tier("demon")
    assert %{source: "inferred", p: 0.5} = TierProb.for_tier("standard")
  end

  # batch_pickem/payouts.py's IMPLIED_GOBLIN_PROB_2PICK. The archive measured
  # ~0.659 against this 0.750, which is why "which one am I looking at" has
  # to be on the answer rather than inferred from its size.
  test "an inferred answer says so, and says why" do
    d = TierProb.for_tier("goblin")

    assert d.source == "inferred"
    assert d.why =~ "below 20"
    refute d.source == "measured"
  end

  test "an unknown tier is a coinflip rather than a crash" do
    assert %{p: 0.5, source: "inferred"} = TierProb.for_tier("no_such_tier")
  end
end
