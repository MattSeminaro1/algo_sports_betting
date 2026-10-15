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
    test "relabels a raw ParlayAPI row to the envelope shape real_two_sided_player_prop?/1 and to_quote/1 expect" do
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

    test "output is accepted by real_two_sided_player_prop?/1 unchanged" do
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

      assert PP.real_two_sided_player_prop?(envelope)
      quote_ = PP.to_quote(envelope)
      assert quote_.player == "Josh Allen"
      assert quote_.over_american == -115
    end

    test "a DFS app is rejected by NAME, because the socket row carries no flag" do
      # The websocket's underdog rows have real prices and no is_dfs_flat_payout
      # key at all (sampled 2026-10-14) -- the shape that slipped through.
      for book <- ~w(underdog sleeper prizepicks Underdog) do
        env =
          PP.to_envelope_payload(
            %{
              "player" => "Evan Bouchard",
              "market_key" => "player_points",
              "bookmaker" => book,
              "line" => 1.5,
              "over_price" => -114,
              "under_price" => -108
            },
            "icehockey_nhl"
          )

        refute PP.real_two_sided_player_prop?(env), "#{book} was accepted as a book"
      end
    end

    test "real books without a flag are still accepted" do
      for book <- ~w(novig fliff draftkings pinnacle) do
        env =
          PP.to_envelope_payload(
            %{
              "player" => "Evan Bouchard",
              "market_key" => "player_points",
              "bookmaker" => book,
              "line" => 1.5,
              "over_price" => -114,
              "under_price" => -108
            },
            "icehockey_nhl"
          )

        assert PP.real_two_sided_player_prop?(env), "#{book} was rejected"
      end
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

      refute PP.real_two_sided_player_prop?(one_sided)
    end
  end

  # Moved here from BoardLive.ReplayTest when BoardLive.Replay was removed
  # outright (2026-09-15) -- these two functions aren't vestigial fallback
  # logic, BoardLive.ParlaySocket calls them on every real live row, so the
  # coverage moved with them rather than being deleted along with the rest
  # of the file. Fixtures pulled verbatim from the (since-deleted) real
  # event log when this suite was first written.
  describe "real_two_sided_player_prop?/1" do
    @two_sided_prop %{
      "venue" => "parlayapi",
      "kind" => "quote",
      "payload" => %{
        "book" => "prophetx",
        "player" => "Miguel Vargas",
        "market" => "player_home_runs",
        "sport" => "baseball_mlb",
        "line" => 0.5,
        "over_american" => 630,
        "under_american" => -1050,
        "is_dfs_flat_payout" => false
      }
    }

    @moneyline %{
      "payload" => %{
        "book" => "kalshi",
        "player" => nil,
        "market" => "h2h",
        "line" => nil,
        "over_american" => 1150,
        "under_american" => nil,
        "is_dfs_flat_payout" => false
      }
    }

    @one_sided_spread %{
      "payload" => %{
        "book" => "pinnacle",
        "player" => "Aradhya Kshitij",
        "market" => "spreads_sets",
        "line" => -1.5,
        "over_american" => 535,
        "under_american" => nil,
        "is_dfs_flat_payout" => false
      }
    }

    @dfs_flat %{
      "payload" => %{
        "book" => "prizepicks",
        "player" => "Some Player",
        "market" => "player_points",
        "line" => 20.5,
        "over_american" => -115,
        "under_american" => -115,
        "is_dfs_flat_payout" => true
      }
    }

    test "accepts a real two-sided player prop" do
      assert PP.real_two_sided_player_prop?(@two_sided_prop)
    end

    test "rejects a moneyline (no player, not a player_ market)" do
      refute PP.real_two_sided_player_prop?(@moneyline)
    end

    test "rejects a one-sided line (can't be devigged, not a real price)" do
      refute PP.real_two_sided_player_prop?(@one_sided_spread)
    end

    test "rejects a DFS flat-payout row even though it's shaped two-sided" do
      refute PP.real_two_sided_player_prop?(@dfs_flat)
    end

    test "rejects garbage input instead of raising" do
      refute PP.real_two_sided_player_prop?(%{"not" => "an envelope"})
      refute PP.real_two_sided_player_prop?(nil)
    end

    test "to_quote/1 maps a real payload to the board's quote shape" do
      quote_ = PP.to_quote(@two_sided_prop)

      assert quote_.player == "Miguel Vargas"
      assert quote_.market == "player_home_runs"
      assert quote_.line == 0.5
      assert quote_.over_american == 630
      assert quote_.under_american == -1050
      assert quote_.book == "prophetx"
      assert quote_.sport == "baseball_mlb"
      assert %DateTime{} = quote_.at
    end

    test "to_quote/1: the line is always a float, even from an integer JSON value" do
      payload = put_in(@two_sided_prop, ["payload", "line"], 1)
      assert PP.to_quote(payload).line === 1.0
    end
  end
end
