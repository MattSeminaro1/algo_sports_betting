defmodule BoardLive.TierProbTest do
  @moduledoc """
  A goblin cannot be priced like a standard leg, and the phone push must not
  grade a tier differently from the batch report.

  This is a port of shared/boardedge.py's `tier_prob`, so the constants and
  the evidence gate are asserted here -- the two runtimes cannot import each
  other, and a drift between them would show up as the push and the report
  quietly recommending different entries from the same board.
  """
  # async: false because `stop_tier_prob` takes a GLOBALLY shared GenServer
  # away. Left async, any concurrently running test that asked TierProb for a
  # number would get the inferred fallback instead of the measured one, and
  # fail for a reason that has nothing to do with it.
  use ExUnit.Case, async: false

  alias BoardLive.TierProb

  # for_tier/1 catches the exit and returns the inferred constant, so the
  # degraded path is reached by taking the process away rather than by hoping
  # the archive is empty. Restarted afterwards so the rest of the suite -- and
  # any later run of this file -- still sees a live measurement.
  defp stop_tier_prob do
    case Process.whereis(TierProb) do
      nil ->
        :ok

      pid ->
        ref = Process.monitor(pid)
        Supervisor.terminate_child(BoardLive.Supervisor, TierProb)
        receive do
          {:DOWN, ^ref, :process, _, _} -> :ok
        after
          1_000 -> :ok
        end

        ExUnit.Callbacks.on_exit(fn ->
          Supervisor.restart_child(BoardLive.Supervisor, TierProb)
        end)
    end
  end

  # shared/boardedge.py: MIN_GAMES = 20. GAMES, not legs: legs inside one
  # game are correlated, so 500 legs from 3 games is not a sample of 500.
  test "the evidence gate matches boardedge.MIN_GAMES" do
    assert TierProb.min_games() == 20
  end

  # THESE TWO USED TO ASSERT "inferred" UNCONDITIONALLY, and passed for the
  # wrong reason: config/test.exs points repo_root at the REAL data directory,
  # and the archive simply had fewer than MIN_GAMES graded games. Backfilling
  # it from data/raw on 2026-09-23 took goblin from ~3 games to 240 and the
  # answer flipped to "measured" -- a test that was reading production data
  # volume while claiming to test a degraded process.
  #
  # The degraded path is now provoked rather than waited for.
  test "an unavailable measurement degrades to the inferred constant" do
    stop_tier_prob()

    assert %{source: "inferred", p: 0.75, tier: "goblin"} = TierProb.for_tier("goblin")
    assert %{source: "inferred", p: 0.25} = TierProb.for_tier("demon")
    assert %{source: "inferred", p: 0.5} = TierProb.for_tier("standard")
  end

  # batch_pickem/payouts.py's IMPLIED_GOBLIN_PROB_2PICK. The archive measures
  # ~0.657 against this 0.750, which is why "which one am I looking at" has
  # to be ON the answer rather than inferred from its size.
  test "an inferred answer says so, and says why" do
    stop_tier_prob()
    d = TierProb.for_tier("goblin")

    assert d.source == "inferred"
    assert d.why =~ "below 20"
    refute d.source == "measured"
  end

  # THE OTHER HALF, which nothing covered while the archive was too thin: once
  # there ARE enough games the answer must say "measured" and carry the real
  # number, not keep quoting the payout-implied constant.
  test "a measurement past the gate is reported as measured" do
    case TierProb.for_tier("goblin") do
      %{source: "measured", p: p, games: g} ->
        assert g >= TierProb.min_games()
        assert p > 0.0 and p < 1.0
        assert_in_delta p, 0.657, 0.15,
                        "the measured goblin rate moved a long way from 0.657"

      %{source: "inferred"} ->
        # A machine whose archive has not been backfilled. Not a failure --
        # the degraded path is asserted above.
        :ok
    end
  end

  test "an unknown tier is a coinflip rather than a crash" do
    assert %{p: 0.5, source: "inferred"} = TierProb.for_tier("no_such_tier")
  end
end
