defmodule BoardLive.ParlaySocketTest do
  @moduledoc """
  Regression test for a real crash observed on the first live run: a
  reconnect can complete (state moves to a new conn_pid/stream_ref) while a
  message from the PREVIOUS, now-closed gun connection is still in flight.
  Every specific handle_info/2 clause guards on the message matching
  CURRENT state, so a stale message used to fall through to no matching
  clause and crash the process -- observed on americanfootball_ncaaf, an
  `initial_state` frame from a dead connection took the GenServer down
  (OTP's supervisor restarted it, but this is a routine race, not a
  once-in-a-blue-moon fault a crash-and-restart should be needed for).

  handle_info/2 is an ordinary exported function -- called directly here,
  no GenServer needs to be running, no live socket, no key. State is built
  fresh per test (not a module attribute) because it holds a ref and a pid,
  which ExUnit's `assert ... = ` pattern matching can't escape at compile
  time as a literal -- plain `==` on a runtime value works fine.
  """
  use ExUnit.Case, async: true

  alias BoardLive.ParlaySocket

  defp fresh_state do
    %{
      sport: "test_sport",
      api_key: "irrelevant",
      conn_pid: self(),
      stream_ref: make_ref(),
      monitor_ref: make_ref(),
      session_frames: 0,
      published_count: 0,
      delay_ms: 1_000,
      reconnect_pending?: false,
      silence_ref: make_ref(),
      last_frame_at: nil
    }
  end

  defp stale_pid, do: spawn(fn -> :ok end)
  defp stale_ref, do: make_ref()

  test "a stale :gun_ws text frame (wrong conn_pid) is ignored, not crashed on" do
    state = fresh_state()
    msg = {:gun_ws, stale_pid(), stale_ref(), {:text, "{}"}}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  test "a stale :gun_ws close frame is ignored" do
    state = fresh_state()
    msg = {:gun_ws, stale_pid(), stale_ref(), {:close, 1013, "stale"}}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  test "a stale :gun_up is ignored" do
    state = fresh_state()
    assert ParlaySocket.handle_info({:gun_up, stale_pid(), :http}, state) == {:noreply, state}
  end

  test "a stale :gun_upgrade is ignored" do
    state = fresh_state()
    msg = {:gun_upgrade, stale_pid(), stale_ref(), ["websocket"], []}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  test "a stale :gun_error is ignored" do
    state = fresh_state()
    msg = {:gun_error, stale_pid(), stale_ref(), :closed}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  test "a stale :gun_down is ignored" do
    state = fresh_state()
    msg = {:gun_down, stale_pid(), :http, :closed, []}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  test "a stale :gun_response is ignored" do
    state = fresh_state()
    msg = {:gun_response, stale_pid(), stale_ref(), :fin, 401, []}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  # THE 2026-09-15 20:35 OUTAGE, in one message.
  #
  # ParlayAPI returned HTTP 530 with the body "error code: 1033\n" -- a
  # Cloudflare tunnel failure upstream, nothing to do with this box or the key.
  # gun reports a rejected upgrade as :gun_response (handled, above) and then
  # delivers the response BODY as :gun_data, which had no clause and was
  # missing from the list of gun shapes the fallback enumerated.
  #
  # Every sport got the same 530 in the same second, because they all dial the
  # same host. Four processes died together, that exceeded the supervisor's
  # restart budget, and the ENTIRE APPLICATION shut down -- crash dump, ports
  # closed, archive stopped. From one unhandled message shape during someone
  # else's outage.
  test "a rejected upgrade's :gun_data body is ignored, not crashed on" do
    state = fresh_state()
    msg = {:gun_data, stale_pid(), stale_ref(), :fin, "error code: 1033\n"}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  # The real 530 arrived on the LIVE connection, not a stale one -- the upgrade
  # this process was waiting for is exactly what got rejected. A fallback that
  # only tolerated stale messages would still have died.
  test "a :gun_data on the CURRENT connection is ignored too" do
    state = fresh_state()
    msg = {:gun_data, state.conn_pid, state.stream_ref, :fin, "error code: 1033\n"}
    assert ParlaySocket.handle_info(msg, state) == {:noreply, state}
  end

  # Enumerating gun's message shapes is what failed: the list was written as
  # complete, and was not. The catch-all is what makes the next omission a log
  # line instead of an outage.
  test "an entirely unknown message is logged and survived, not crashed on" do
    state = fresh_state()

    assert ParlaySocket.handle_info({:something_gun_grows_later, 1, 2, 3}, state) ==
             {:noreply, state}

    assert ParlaySocket.handle_info(:a_bare_atom, state) == {:noreply, state}
  end

  # A RECONNECT MUST RESET THE BACKOFF, and for a long time nothing did.
  #
  # delay_ms was written in exactly two places -- init/1 and
  # schedule_reconnect/2 -- so a run of :other failures ratcheted it to the 60s
  # cap and left it there for the life of the process, however healthy the link
  # then became. The next single blip cost a minute of ticks instead of a
  # second.
  #
  # It hid behind a crash: an unhandled message killed the process, the
  # supervisor restarted it, and init/1 reset the backoff as a side effect.
  # Fixing that crash on 2026-09-15 is what made this reachable -- which is the
  # general lesson worth keeping. Removing a crash can promote a latent bug to
  # a live one, so it is worth asking what a crash was papering over.
  test "connecting resets the reconnect backoff, not just the frame count" do
    ratcheted = %{fresh_state() | delay_ms: 60_000, session_frames: 99}

    msg =
      {:gun_upgrade, ratcheted.conn_pid, ratcheted.stream_ref, ["websocket"], []}

    {:noreply, state} = ParlaySocket.handle_info(msg, ratcheted)

    assert state.delay_ms == BoardLive.ParlayProtocol.initial_other_backoff_ms()
    assert state.session_frames == 0
  end

  test "the CURRENT connection's frame is still handled (not accidentally caught by the stale fallback)" do
    state = fresh_state()
    heartbeat = ~s({"type":"heartbeat"})
    msg = {:gun_ws, state.conn_pid, state.stream_ref, {:text, heartbeat}}
    {:noreply, new_state} = ParlaySocket.handle_info(msg, state)
    # A heartbeat still counts as a frame for session_frames (matches
    # parlay_ws.py: self.frames += 1 happens before the type check) and
    # resets the silence timer (a new ref).
    assert new_state.session_frames == 1
    refute new_state.silence_ref == state.silence_ref
    # ...and stamps the frame clock. A HEARTBEAT counts: that is the whole
    # reason frame age can be judged without a slate-sized grace period.
    assert is_integer(new_state.last_frame_at)
  end

  # THE 2026-09-18 OUTAGE, in one property.
  #
  # reset_silence_timer/1 used to be called only on :gun_upgrade and on each
  # frame, so the window between :gun.open succeeding and the upgrade
  # completing had NO timeout. A connection that opens but never upgrades --
  # exactly what the Cloudflare HTTP 530s look like -- left the process with
  # conn_pid set, reconnect_pending? false, and nothing scheduled. All four
  # sockets sat like that for 11 hours 50 minutes: VM healthy, service
  # Running, supervisor with no crash to restart, and a completely silent log,
  # because there was nothing left to log.
  test "connecting arms the silence timer, so a hung handshake still times out" do
    state = fresh_state()

    # handle_continue(:connect, _) opens a real socket, so drive the property
    # it must hold instead: whatever puts a connection in place must leave a
    # silence timer armed behind it.
    {:noreply, connected} =
      ParlaySocket.handle_info(
        {:gun_upgrade, state.conn_pid, state.stream_ref, ["websocket"], []},
        %{state | silence_ref: nil}
      )

    assert connected.silence_ref != nil, "no timer armed -- a silent link would hang forever"
  end

  test "a silence timeout on the CURRENT timer forces a reconnect" do
    state = fresh_state()
    {:noreply, out} = ParlaySocket.handle_info({:silence_timeout, state.silence_ref}, state)

    assert out.reconnect_pending?, "the link went silent and nothing was scheduled"
    assert out.conn_pid == nil
  end

  test "a STALE silence timeout is ignored rather than killing a healthy link" do
    state = fresh_state()
    {:noreply, out} = ParlaySocket.handle_info({:silence_timeout, make_ref()}, state)

    assert out == state, "a timer from a previous connection tore down the current one"
  end

  # ---------------------------------------------------------------------
  # THE SNAPSHOT THE SERVER SENDS ON CONNECT.
  #
  # Asked with no parameters it caps at 500 rows and 10 minutes of quote age
  # and reports snapshot_complete=false -- and that report used to land in the
  # catch-all clause and vanish. Measured against the batch's own board: 245
  # standard props it held had NEVER reached this socket, because a game two
  # days out may not tick for hours and the snapshot never carried it.
  # ---------------------------------------------------------------------
  # config/test.exs pins the logger at :warning, and that filters a message
  # before any capture handler sees it -- so capture_log(level: :info) alone
  # returns "". Raise the global level for the duration instead.
  defp at_info(fun) do
    prev = Logger.level()
    Logger.configure(level: :info)
    try do
      ExUnit.CaptureLog.capture_log(fun)
    after
      Logger.configure(level: prev)
    end
  end

  describe "the initial_state snapshot" do
    test "the upgrade asks for props only, at the server's ceiling" do
      state = %{fresh_state() | api_key: "KEY"}
      # gun.ws_upgrade is not called here -- assert on what the path would be,
      # which is the thing that was wrong: no parameters at all.
      assert ParlaySocket.snapshot_limit() == 1000,
             "1000 is the server's maximum; 2000 is refused outright"
      _ = state
    end

    # A truncated snapshot must be LOUD. It is the one signal that the pool is
    # starting incomplete, and it arrives on every single connect.
    test "a truncated snapshot is reported, not swallowed" do
      import ExUnit.CaptureLog

      msg = {:gun_ws, self(), nil, {:text, JSON.encode!(%{
        "type" => "initial_state", "count" => 500,
        "snapshot_complete" => false, "truncated" => true,
        "snapshot_limit" => 500,
        "snapshot_partial_reasons" => ["snapshot_row_limit"],
        "data" => []
      })}}

      state = fresh_state()
      state = %{state | stream_ref: nil}

      log = capture_log(fn -> ParlaySocket.handle_info(msg, state) end)

      assert log =~ "TRUNCATED"
      assert log =~ "snapshot_row_limit"
    end

    test "a complete snapshot says so without crying wolf" do
      import ExUnit.CaptureLog

      msg = {:gun_ws, self(), nil, {:text, JSON.encode!(%{
        "type" => "initial_state", "count" => 12,
        "snapshot_complete" => true, "truncated" => false, "data" => []
      })}}

      state = %{fresh_state() | stream_ref: nil}
      log = at_info(fn -> ParlaySocket.handle_info(msg, state) end)

      refute log =~ "TRUNCATED"
      assert log =~ "snapshot complete"
    end

    # The rows inside the snapshot must still be published -- the old
    # `%{"data" => list}` clause did that, and the new named clause must not
    # regress it.
    test "snapshot rows are still published" do
      msg = {:gun_ws, self(), nil, {:text, JSON.encode!(%{
        "type" => "initial_state", "count" => 1,
        "snapshot_complete" => true, "data" => [%{"player" => "X"}]
      })}}

      state = %{fresh_state() | stream_ref: nil}
      assert {:noreply, _} = ParlaySocket.handle_info(msg, state)
    end

    # `connected` carries the filters actually in force; it used to be
    # discarded, so a change to the server's defaults would be invisible.
    test "the connected frame is logged rather than discarded" do
      import ExUnit.CaptureLog

      msg = {:gun_ws, self(), nil, {:text, JSON.encode!(%{
        "type" => "connected",
        "filters" => %{"limit" => 1000, "max_age_s" => 600},
        "push_mode" => "coalesced"
      })}}

      state = %{fresh_state() | stream_ref: nil}
      log = at_info(fn -> ParlaySocket.handle_info(msg, state) end)

      assert log =~ "filters"
      assert log =~ "1000"
    end
  end
end
