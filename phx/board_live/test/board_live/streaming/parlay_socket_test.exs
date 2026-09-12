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
      silence_ref: make_ref()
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
  end
end
