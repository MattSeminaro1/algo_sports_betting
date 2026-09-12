defmodule BoardLive.ParlayProtocolTest do
  @moduledoc """
  Locks in the exact close-code behavior parlay_ws.py had to learn the hard
  way (its own docstring: getting resync-vs-refusal backwards cost 120s of a
  sport every time it happened, 182 times in 28 minutes across 24 sockets).
  Written and passing before the live socket exists at all -- this is the
  part that has to be right before that connection ever opens.
  """
  use ExUnit.Case, async: true

  alias BoardLive.ParlayProtocol, as: PP

  describe "classify_close/2" do
    test "1013 on a session that carried frames is a resync, not a refusal" do
      assert PP.classify_close(1013, 5) == :resync
    end

    test "1013 on a session that never carried a frame is a refusal" do
      assert PP.classify_close(1013, 0) == :refusal
    end

    test "4002 is always a refusal, even if frames were flowing" do
      assert PP.classify_close(4002, 100) == :refusal
      assert PP.classify_close(4002, 0) == :refusal
    end

    test "any other code is :other" do
      assert PP.classify_close(1006, 0) == :other
      assert PP.classify_close(1006, 50) == :other
    end
  end

  describe "next_backoff_ms/2" do
    test "resync is fixed at 2s and does not escalate on repeat" do
      assert PP.next_backoff_ms(:resync, 2_000) == 2_000
      assert PP.next_backoff_ms(:resync, 60_000) == 2_000
    end

    test "refusal is fixed at 120s and does not escalate on repeat" do
      assert PP.next_backoff_ms(:refusal, 120_000) == 120_000
      assert PP.next_backoff_ms(:refusal, 1_000) == 120_000
    end

    test "other doubles from the previous delay, capped at 60s" do
      start = PP.initial_other_backoff_ms()
      assert start == 1_000
      assert PP.next_backoff_ms(:other, start) == 2_000
      assert PP.next_backoff_ms(:other, 2_000) == 4_000
      assert PP.next_backoff_ms(:other, 32_000) == 60_000
      assert PP.next_backoff_ms(:other, 60_000) == 60_000
    end
  end

  describe "jittered/2" do
    test "stays within +/-20% of the input, both directions observed" do
      low = PP.jittered(1000, fn -> 0.0 end)
      high = PP.jittered(1000, fn -> 1.0 end)
      mid = PP.jittered(1000, fn -> 0.5 end)

      assert low == 800
      assert high == 1200
      assert mid == 1000
    end
  end

  describe "to_envelope_payload/2" do
    test "relabels a raw ParlayAPI row to Replay's expected field names" do
      raw = %{
        "player" => "Josh Allen",
        "market_key" => "player_passing_yards",
        "bookmaker" => "draftkings",
        "line" => 249.5,
        "over_price" => -115,
        "under_price" => -108,
        "is_dfs_flat_payout" => false
      }

      assert PP.to_envelope_payload(raw, "americanfootball_nfl") == %{
               "payload" => %{
                 "player" => "Josh Allen",
                 "market" => "player_passing_yards",
                 "book" => "draftkings",
                 "sport" => "americanfootball_nfl",
                 "line" => 249.5,
                 "over_american" => -115,
                 "under_american" => -108,
                 "is_dfs_flat_payout" => false
               }
             }
    end

    test "output is accepted by Replay's own real_two_sided_player_prop?/1 unchanged" do
      raw = %{
        "player" => "Josh Allen",
        "market_key" => "player_passing_yards",
        "bookmaker" => "draftkings",
        "line" => 249.5,
        "over_price" => -115,
        "under_price" => -108,
        "is_dfs_flat_payout" => false
      }

      envelope = PP.to_envelope_payload(raw, "americanfootball_nfl")

      assert BoardLive.Replay.real_two_sided_player_prop?(envelope)
      quote_ = BoardLive.Replay.to_quote(envelope)
      assert quote_.player == "Josh Allen"
      assert quote_.over_american == -115
    end

    test "a one-sided or DFS-flagged row is correctly rejected downstream" do
      one_sided =
        PP.to_envelope_payload(
          %{
            "player" => "X",
            "market_key" => "player_points",
            "bookmaker" => "dk",
            "line" => 1.5,
            "over_price" => -110,
            "under_price" => nil,
            "is_dfs_flat_payout" => false
          },
          "basketball_nba"
        )

      refute BoardLive.Replay.real_two_sided_player_prop?(one_sided)
    end
  end
end
