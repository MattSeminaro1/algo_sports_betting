defmodule BoardLive.Lake.AutoCompactionTest do
  @moduledoc """
  Both BoardLive.Lake.Compactor and BoardLive.Lake.Monitor are named
  GenServers (fixed `name: __MODULE__`) that aren't started in the test
  env (config :board_live, :start_archive, false -- see
  BoardLive.ArchiveTest for why). This file is the one place that starts
  them directly, `async: false` so nothing else can collide on those
  names -- same pattern BoardLive.ArchiveTest uses for BoardLive.Archive
  itself.

  Ordering without sleeps gets you to "the trigger was received and
  accepted" -- `GenServer.call/2` only returns once every message already
  in that process's mailbox has been handled, so calling `stats/0` right
  after sending a message forces that message to be fully processed
  first, same trick BoardLive.ArchiveTest uses for a PubSub broadcast.
  That's as far as it goes here, though: BoardLive.Lake.Compactor runs the
  actual compaction on its own unlinked Task (see its moduledoc for why --
  a real multi-minute pass must never block `stats/0`), so "accepted" and
  "finished" are different moments now. `wait_until/1` below bridges that
  gap with a short bounded poll instead of a sleep.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Lake.{Compactor, Monitor}

  # Polls `fun` (expected to return a truthy/falsy value) up to ~1s,
  # 20ms apart -- generous next to how fast a few-line scratch file
  # compacts, tight enough that a genuine failure still fails fast.
  defp wait_until(fun, tries \\ 50) do
    cond do
      fun.() ->
        :ok

      tries <= 0 ->
        flunk("condition never became true")

      true ->
        Process.sleep(20)
        wait_until(fun, tries - 1)
    end
  end

  setup do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_auto_compaction_test_#{System.unique_integer([:positive])}"
      )

    File.mkdir_p!(tmp)
    original_root = Application.get_env(:board_live, :repo_root)
    original_warn = Application.get_env(:board_live, :lake_warn_bytes)
    Application.put_env(:board_live, :repo_root, tmp)

    {:ok, compactor} = Compactor.start_link([])
    {:ok, monitor} = Monitor.start_link([])

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original_root)
      Application.put_env(:board_live, :lake_warn_bytes, original_warn)
      File.rm_rf!(tmp)
      # A test may have already stopped its own compactor/monitor
      # (the "isn't running" case) -- guard against double-stopping a
      # dead pid, which raises rather than no-ops.
      for pid <- [compactor, monitor], Process.alive?(pid), do: GenServer.stop(pid)
    end)

    %{tmp: tmp, compactor: compactor, monitor: monitor}
  end

  test "run_now_async/0 actually compacts an eligible partition", %{tmp: tmp} do
    old_day = Date.utc_today() |> Date.add(-5) |> Date.to_iso8601()
    dir = Path.join([tmp, "data/events", "date=#{old_day}", "venue=board_live"])
    File.mkdir_p!(dir)
    path = Path.join(dir, "matched.jsonl")
    File.write!(path, String.duplicate("a real captured quote line\n", 50))
    File.touch!(path, System.os_time(:second) - 999_999)

    Compactor.run_now_async()
    wait_until(fn -> Compactor.stats() != nil end)

    assert Compactor.stats().partitions == 1
    refute File.exists?(path)
    assert File.exists?(path <> ".gz")
  end

  test "run_now_async/0 is a harmless no-op when Compactor isn't running", %{compactor: pid} do
    GenServer.stop(pid)
    assert Compactor.run_now_async() == :ok
  end

  test "a Monitor scan over the warn threshold triggers Compactor automatically", %{tmp: tmp} do
    old_day = Date.utc_today() |> Date.add(-5) |> Date.to_iso8601()
    dir = Path.join([tmp, "data/events", "date=#{old_day}", "venue=board_live"])
    File.mkdir_p!(dir)
    path = Path.join(dir, "matched.jsonl")
    File.write!(path, String.duplicate("a real captured quote line\n", 500))
    File.touch!(path, System.os_time(:second) - 999_999)

    Application.put_env(:board_live, :lake_warn_bytes, 10)

    send(Monitor, :tick)
    scan = Monitor.stats()
    assert scan.over_warn?

    # Monitor's cast reaching Compactor is guaranteed by the same
    # happens-before chain as above (it's sent, into Compactor's mailbox,
    # before Monitor replies to the call we just made) -- but the actual
    # compaction Compactor kicks off from that cast runs on its own Task,
    # so we still poll for it to land rather than assume "cast delivered"
    # means "compaction finished".
    wait_until(fn -> Compactor.stats() != nil end)

    assert Compactor.stats().partitions == 1
    refute File.exists?(path)
    assert File.exists?(path <> ".gz")
  end

  test "a Monitor scan under the warn threshold never touches Compactor", %{tmp: tmp} do
    old_day = Date.utc_today() |> Date.add(-5) |> Date.to_iso8601()
    dir = Path.join([tmp, "data/events", "date=#{old_day}", "venue=board_live"])
    File.mkdir_p!(dir)
    path = Path.join(dir, "matched.jsonl")
    File.write!(path, "a")
    File.touch!(path, System.os_time(:second) - 999_999)

    send(Monitor, :tick)
    refute Monitor.stats().over_warn?

    # A pass never having run at all (nil) is what proves Monitor didn't
    # trigger one -- Compactor's own hourly timer is far longer than this
    # test takes to run.
    assert Compactor.stats() == nil
    assert File.exists?(path)
  end
end
