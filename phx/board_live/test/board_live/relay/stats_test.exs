defmodule BoardLive.Relay.StatsTest do
  @moduledoc """
  BoardLive.Relay.Stats isn't started in the test env by default (gated
  on :start_archive, same as every other Lake/Archive GenServer -- see
  BoardLive.ArchiveTest for why), so this starts it directly.
  `async: false`: it's a named singleton.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Relay.Stats

  setup do
    {:ok, pid} = Stats.start_link([])
    on_exit(fn -> if Process.alive?(pid), do: GenServer.stop(pid) end)
    :ok
  end

  test "stats/0 returns nil when the GenServer isn't running" do
    # Prove the nil-safety independent of any running instance -- stop the
    # one setup/0 started, exactly as BoardLive.Lake.Compactor's own
    # equivalent test does.
    GenServer.stop(Process.whereis(Stats))
    assert Stats.stats() == nil
  end

  test "counts clients, frames by kind, api frames, slips, heartbeats, and capture bytes" do
    Stats.client_connected()
    Stats.client_connected()
    Stats.client_disconnected()
    Stats.frame_received("dom_slip")
    Stats.frame_received("dom_slip")
    Stats.frame_received("hook_installed")
    Stats.api_frame_received()
    Stats.slip_received()
    Stats.heartbeat_received()
    Stats.capture_bytes_written(120)
    Stats.capture_bytes_written(80)

    stats = Stats.stats()
    assert stats.clients == 1
    assert stats.frames == 3
    assert stats.by_kind == %{"dom_slip" => 2, "hook_installed" => 1}
    assert stats.api_frames == 1
    assert stats.slips == 1
    assert stats.heartbeats == 1
    assert stats.capture_bytes == 200
  end

  test "client_disconnected/0 never takes the count below zero" do
    Stats.client_disconnected()
    Stats.client_disconnected()
    assert Stats.stats().clients == 0
  end
end
