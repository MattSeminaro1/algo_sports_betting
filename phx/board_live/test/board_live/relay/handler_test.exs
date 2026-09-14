defmodule BoardLive.Relay.HandlerTest do
  @moduledoc """
  End-to-end: a real :gun client (the same library BoardLive.ParlaySocket
  uses, here playing the extension's role instead) connects to a REAL
  Bandit listener running BoardLive.Relay.Plug/Handler, sends the exact
  JSON shapes prediction/pickem_extension/relay.js sends, and asserts on
  the resulting files and BoardLive.Relay.Stats counters -- not a unit
  test of the handler's internals, a proof the whole wire actually works.

  `async: false`: BoardLive.Relay.Stats is a named singleton (mirroring
  every other Lake/Archive GenServer this session started directly in a
  test), so only one test file may run it at a time.
  """
  use ExUnit.Case, async: false

  setup do
    tmp =
      Path.join(System.tmp_dir!(), "board_live_relay_test_#{System.unique_integer([:positive])}")

    File.mkdir_p!(tmp)
    original_root = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    {:ok, stats_pid} = BoardLive.Relay.Stats.start_link([])
    port = 20_000 + :erlang.phash2(self(), 5000)

    {:ok, bandit_pid} =
      Bandit.start_link(plug: BoardLive.Relay.Plug, port: port, ip: {127, 0, 0, 1})

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original_root)
      File.rm_rf!(tmp)
      # A connection's own :terminate/2 (BoardLive.Relay.Handler) or Bandit
      # itself may already be tearing these down concurrently with this
      # callback (e.g. right after :gun.close/1) -- stopping an
      # already-exited process is a harmless race, not a real failure, so
      # it's caught rather than left to fail the test on cleanup alone.
      try do
        GenServer.stop(stats_pid)
      catch
        :exit, _ -> :ok
      end

      try do
        Supervisor.stop(bandit_pid)
      catch
        :exit, _ -> :ok
      end
    end)

    %{tmp: tmp, port: port}
  end

  defp connect(port) do
    {:ok, conn} = :gun.open(~c"127.0.0.1", port, %{transport: :tcp, protocols: [:http]})
    {:ok, :http} = :gun.await_up(conn)
    stream_ref = :gun.ws_upgrade(conn, "/")

    receive do
      {:gun_upgrade, ^conn, ^stream_ref, ["websocket"], _headers} -> :ok
    after
      2000 -> flunk("websocket upgrade timed out")
    end

    {conn, stream_ref}
  end

  defp send_frame({conn, stream_ref}, map) do
    :gun.ws_send(conn, stream_ref, {:text, JSON.encode!(map)})
  end

  # GenServer.call/2 forces the Stats GenServer's mailbox to have processed
  # everything sent before this call returns -- but the frame's own bump
  # is sent from the Handler's OWN process (a different sender than the
  # test process), so that ordering guarantee doesn't reach across it.
  # A short bounded poll is honest about that instead of pretending a
  # single flush call proves delivery.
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

  test "a heartbeat frame is counted and the client shows as connected", %{port: port} do
    conn = connect(port)
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{clients: 0}).clients == 1 end)

    send_frame(conn, %{kind: "hook_installed", url: "https://app.prizepicks.com/", wsHooked: true})

    wait_until(fn -> BoardLive.Relay.Stats.stats().heartbeats == 1 end)

    stats = BoardLive.Relay.Stats.stats()
    assert stats.heartbeats == 1
    assert stats.clients == 1
    assert stats.frames == 1

    :gun.close(elem(conn, 0))
  end

  test "a dom_slip frame is written to slip_latest.json and the dated jsonl", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)

    slip = %{
      kind: "dom_slip",
      n_side_tokens: 3,
      multiplier: 6.0,
      legs: [%{player: "Aaron Judge", stat: "Home Runs"}]
    }

    send_frame(conn, slip)
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{slips: 0}).slips == 1 end)

    latest_path = Path.join([tmp, "data/pickem_slips", "slip_latest.json"])
    wait_until(fn -> File.exists?(latest_path) end)

    decoded = latest_path |> File.read!() |> JSON.decode!()
    assert decoded["n_side_tokens"] == 3
    assert decoded["multiplier"] == 6.0

    date = Date.utc_today() |> Date.to_iso8601(:basic)
    dated_path = Path.join([tmp, "data/pickem_slips", "slips_#{date}.jsonl"])
    assert File.exists?(dated_path)
    [line] = dated_path |> File.read!() |> String.split("\n", trim: true)
    assert JSON.decode!(line)["kind"] == "dom_slip"

    :gun.close(elem(conn, 0))
  end

  test "an API-host frame is counted as api_frame and written to the raw capture", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)

    send_frame(conn, %{
      kind: "fetch",
      url: "https://api.prizepicks.com/projections?x=1",
      data: JSON.encode!(%{data: []})
    })

    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)
    assert BoardLive.Relay.Stats.stats().api_frames == 1

    capture_dir = Path.join(tmp, "data/pickem_capture")
    wait_until(fn -> File.dir?(capture_dir) and File.ls!(capture_dir) != [] end)
    [capture_file] = File.ls!(capture_dir)
    line = capture_dir |> Path.join(capture_file) |> File.read!()
    assert line =~ "api.prizepicks.com"

    :gun.close(elem(conn, 0))
  end

  test "an oversized body is stubbed out of the raw capture rather than written verbatim", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)
    big = String.duplicate("x", 300_000)

    send_frame(conn, %{kind: "fetch", url: "https://api.prizepicks.com/projections", data: big})

    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

    capture_dir = Path.join(tmp, "data/pickem_capture")
    wait_until(fn -> File.dir?(capture_dir) and File.ls!(capture_dir) != [] end)
    [capture_file] = File.ls!(capture_dir)

    decoded =
      capture_dir |> Path.join(capture_file) |> File.read!() |> String.trim() |> JSON.decode!()

    assert decoded["data"] == ""
    assert decoded["body_omitted_bytes"] == 300_000

    :gun.close(elem(conn, 0))
  end

  test "an unparseable frame doesn't crash the connection", %{port: port} do
    {gun_pid, stream_ref} = connect(port)
    :gun.ws_send(gun_pid, stream_ref, {:text, "not json{{{"})
    conn = {gun_pid, stream_ref}
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{frames: 0}).frames == 1 end)

    stats = BoardLive.Relay.Stats.stats()
    assert stats.frames == 1
    assert Map.get(stats.by_kind, "unparseable") == 1

    :gun.close(elem(conn, 0))
  end
end
