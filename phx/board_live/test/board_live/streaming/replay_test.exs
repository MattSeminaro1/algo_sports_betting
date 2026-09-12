defmodule BoardLive.ReplayTest do
  @moduledoc """
  Tests the pure filtering/mapping logic against fixed example payloads
  pulled verbatim from the real event log (data/events/.../events.jsonl) when
  this module was written -- not by reading the live, actively-growing file
  at test time, which would make the suite flaky and slow for no reason the
  logic itself needs. Same split as batch_pickem/match.py: pure stages get
  unit tests, the live orchestration (the file scan) doesn't need its own.
  """
  # async: false -- the "staleness gate" tests mutate the real
  # BoardLive.Replay singleton's data via the global :repo_root config
  # (same reasoning as ArchiveTest/HistoryTest), not safe to run
  # concurrently with itself or with those.
  use ExUnit.Case, async: false

  # A real two-sided player prop -- this is exactly the shape that should
  # end up on the Live Board.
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

  # A moneyline: player is nil, market is "h2h" -- a game line, not a prop.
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

  # A real player, but one-sided (a tennis spread) -- can't be devigged, so
  # it isn't a price by this pipeline's own definition.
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

  # PrizePicks-style flat payout -- explicitly excluded even though it's
  # two-sided-shaped, same rule pickem_ui.py's _live_on_row enforces.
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

  describe "real_two_sided_player_prop?/1" do
    test "accepts a real two-sided player prop" do
      assert BoardLive.Replay.real_two_sided_player_prop?(@two_sided_prop)
    end

    test "rejects a moneyline (no player, not a player_ market)" do
      refute BoardLive.Replay.real_two_sided_player_prop?(@moneyline)
    end

    test "rejects a one-sided line (can't be devigged, not a real price)" do
      refute BoardLive.Replay.real_two_sided_player_prop?(@one_sided_spread)
    end

    test "rejects a DFS flat-payout row even though it's shaped two-sided" do
      refute BoardLive.Replay.real_two_sided_player_prop?(@dfs_flat)
    end

    test "rejects garbage input instead of raising" do
      refute BoardLive.Replay.real_two_sided_player_prop?(%{"not" => "an envelope"})
      refute BoardLive.Replay.real_two_sided_player_prop?(nil)
    end
  end

  describe "to_quote/1" do
    test "maps a real payload to the board's quote shape" do
      quote_ = BoardLive.Replay.to_quote(@two_sided_prop)

      assert quote_.player == "Miguel Vargas"
      assert quote_.market == "player_home_runs"
      assert quote_.line == 0.5
      assert quote_.over_american == 630
      assert quote_.under_american == -1050
      assert quote_.book == "prophetx"
      # Needed for sport_enabled?/1 to defer to the control panel's
      # per-sport on/off -- without it, stopping a sport in Control only
      # stopped its live ParlaySocket and this kept replaying that sport's
      # captured quotes regardless (observed live: NBA/MLB kept appearing
      # after every sport was stopped).
      assert quote_.sport == "baseball_mlb"
      assert %DateTime{} = quote_.at
    end

    test "the line is always a float, even from an integer JSON value" do
      payload = put_in(@two_sided_prop, ["payload", "line"], 1)
      assert BoardLive.Replay.to_quote(payload).line === 1.0
    end
  end

  describe "sport_enabled?/1" do
    test "a quote with no sport tag (the synthetic Ticker fallback) always passes" do
      assert BoardLive.Replay.sport_enabled?(nil) == true
    end

    test "a real sport defers to BoardLive.ParlaySupervisor.enabled?/1" do
      # ParlaySupervisor isn't running in the test env, so enabled?/1's own
      # "nothing to defer to" default (true) is what this observes --
      # ParlaySupervisor's own tests cover the "actually running" branch.
      assert BoardLive.Replay.sport_enabled?("baseball_mlb") == true
    end
  end

  describe "periodic reload" do
    # BoardLive.Replay is already running as part of the application's own
    # supervision tree (started once per node, not per test) -- so this
    # exercises the real singleton's real :reload handler directly rather
    # than waiting @reload_interval_ms for the timer, which would make the
    # suite either flaky or minutes slower for no extra confidence.
    test "sending :reload refreshes the working set and resets idx to 0" do
      state_before = :sys.get_state(BoardLive.Replay)
      send(BoardLive.Replay, :reload)
      # :sys.get_state round-trips through the process's mailbox, so this
      # only returns once :reload has actually been handled -- no sleep
      # needed to avoid a race with the async send above.
      state_after = :sys.get_state(BoardLive.Replay)

      assert state_after.idx == 0
      assert is_list(state_after.quotes)
      # n (the running tick counter) must survive a reload -- it's not part
      # of what "reload the data" means, and resetting it would make
      # Live Board's own tick counter jump backwards mid-demo.
      assert state_after.n == state_before.n
    end
  end

  describe "staleness gate (the retired-collector bug, regression-tested)" do
    setup do
      tmp =
        Path.join(
          System.tmp_dir!(),
          "board_live_replay_staleness_test_#{System.unique_integer([:positive])}"
        )

      dir = Path.join([tmp, "data/events", "date=2099-01-01", "venue=parlayapi"])
      File.mkdir_p!(dir)
      path = Path.join(dir, "events.jsonl")
      File.write!(path, JSON.encode!(@two_sided_prop) <> "\n")

      original = Application.get_env(:board_live, :repo_root)
      Application.put_env(:board_live, :repo_root, tmp)

      on_exit(fn ->
        Application.put_env(:board_live, :repo_root, original)
        File.rm_rf!(tmp)
        send(BoardLive.Replay, :reload)
      end)

      %{path: path}
    end

    test "a freshly-written file is loaded normally", %{path: path} do
      File.touch!(path)
      send(BoardLive.Replay, :reload)
      state = :sys.get_state(BoardLive.Replay)

      assert state.quotes != []
      assert hd(state.quotes).player == "Miguel Vargas"
    end

    test "a file older than max_file_age_s is treated as no usable source, not served stale",
         %{path: path} do
      long_ago =
        NaiveDateTime.utc_now()
        |> NaiveDateTime.add(-(BoardLive.Replay.max_file_age_s() + 60))
        |> NaiveDateTime.to_erl()

      File.touch!(path, long_ago)
      send(BoardLive.Replay, :reload)
      state = :sys.get_state(BoardLive.Replay)

      # Falls back to the empty-quotes state, exactly like "no file at
      # all" -- next_quote/1 then uses BoardLive.Ticker's synthetic data
      # rather than serving this file's hours-stale rows as if current.
      assert state.quotes == []
    end
  end
end
