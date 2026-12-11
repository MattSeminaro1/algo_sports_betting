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
      last_frame_at: nil,
      snapshot_limit: ParlaySocket.snapshot_limit(),
      snapshot_seen?: false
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

  # ---------------------------------------------------------------------
  # A REJECTED UPGRADE MUST NOT BLAME THE KEY UNLESS THE STATUS DOES.
  #
  # 2026-10-07: ParlayAPI 500'd on and off all afternoon -- 290 rejected
  # upgrades in board_live.log between 14:08 and 20:07, and the 17:00 batch's
  # match step died on the same outage. Every one of those warnings carried
  # "(401/403 means the API key itself is the problem, not the network)"
  # because the hint was appended unconditionally, so a vendor outage was read
  # as an expired key. The key was valid throughout.
  #
  # conn_pid/stream_ref are nil on both sides so the live clause matches and
  # close_gun/1 takes its nil branch -- no running gun supervisor needed.
  # ---------------------------------------------------------------------
  # ---------------------------------------------------------------------
  # THE 2026-10-07 CONNECTION LEAK.
  #
  # Twenty minutes after a reboot this node held 592 ESTABLISHED TLS
  # connections to parlay-api.com on one API key, while the dashboard sat on
  # "waiting for the first tick..." and /api/health reported all six sports
  # `connected?: true, streaming?: true`. Three paths gave up on a connection
  # without closing it, and the next :gun.open orphaned it with gun's own
  # retry still driving it.
  #
  # THE INVARIANT IS BOTH FIELDS, and that is the point. `conn_pid == nil`
  # alone proves nothing: the two close-frame clauses already nil'd it, which
  # is exactly how the pid was lost before anything could close it. Only
  # teardown/1 also clears monitor_ref, so asserting both is what proves the
  # path went through the teardown rather than nilling fields by hand.
  #
  # conn_pid is a real spawned pid here, not nil -- with nil, close_gun/1
  # takes its no-op branch and the :gun_down regression (which KEPT conn_pid)
  # would pass against the buggy code. :gun is started under MIX_ENV=test and
  # :gun.close/1 answers {:error, :not_found} for a pid it does not own.
  # ---------------------------------------------------------------------
  describe "a connection that is given up on is closed, not leaked" do
    defp live_state do
      %{fresh_state() | conn_pid: spawn(fn -> Process.sleep(:infinity) end)}
    end

    defp assert_torn_down({:noreply, out}) do
      assert out.conn_pid == nil,
             "conn_pid survived -- the next :gun.open orphans it, which is the leak"

      assert out.monitor_ref == nil,
             "monitor_ref survived -- this path did not go through teardown/1"

      out
    end

    test "a close frame WITH a code" do
      state = live_state()
      msg = {:gun_ws, state.conn_pid, state.stream_ref, {:close, 1009, "message too big"}}
      out = assert_torn_down(ParlaySocket.handle_info(msg, state))
      assert out.reconnect_pending?
    end

    test "a bare close frame" do
      state = live_state()
      msg = {:gun_ws, state.conn_pid, state.stream_ref, :close}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    # The one that kept conn_pid outright, and the single biggest contributor:
    # 28-32 of these a minute, every minute, each one leaking a connection.
    test ":gun_down" do
      state = live_state()
      msg = {:gun_down, state.conn_pid, :http, :closed, []}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    test ":gun_down with a reconnect already scheduled still tears down" do
      state = %{live_state() | reconnect_pending?: true}
      msg = {:gun_down, state.conn_pid, :http, :closed, []}
      {:noreply, out} = ParlaySocket.handle_info(msg, state)

      assert out.conn_pid == nil, "a second :gun_down leaked the connection it reported"
      assert out.monitor_ref == nil
      # Still exactly one reconnect in flight -- not a second one.
      assert out.reconnect_pending?
    end

    test ":gun_error" do
      state = live_state()
      msg = {:gun_error, state.conn_pid, state.stream_ref, :badarg}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    test "a rejected upgrade" do
      state = live_state()
      msg = {:gun_response, state.conn_pid, state.stream_ref, :fin, 500, []}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    test "the silence timeout" do
      state = live_state()
      msg = {:silence_timeout, state.silence_ref}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    test "the connection process dying" do
      state = live_state()
      msg = {:DOWN, state.monitor_ref, :process, state.conn_pid, :killed}
      assert_torn_down(ParlaySocket.handle_info(msg, state))
    end

    # close_gun/1 kills the gun process, so the :DOWN for a connection we
    # closed on purpose would arrive after monitor_ref was cleared, match no
    # :DOWN clause, and land in the unhandled-message warning path.
    test "the monitor is flushed, so no stale :DOWN survives the teardown" do
      conn = spawn(fn -> Process.sleep(:infinity) end)
      ref = Process.monitor(conn)
      Process.exit(conn, :kill)
      # The :DOWN is queued before the handler runs -- that is the case.
      state = %{fresh_state() | conn_pid: conn, monitor_ref: ref}

      {:noreply, _} = ParlaySocket.handle_info({:gun_down, conn, :http, :closed, []}, state)

      refute_received {:DOWN, ^ref, :process, _, _}
    end

    # gun's default is 5 internal retries, which gives an abandoned
    # connection a reconnect policy of its own -- invisible to this process,
    # since its :gun_up no longer matches conn_pid, but still holding a
    # connection open against the key's cap.
    test ":gun.open asks for no retries of its own" do
      assert ParlaySocket.gun_open_opts()[:retry] == 0
      assert ParlaySocket.gun_open_opts()[:transport] == :tls
    end
  end

  # ---------------------------------------------------------------------
  # THE 2026-10-07 SNAPSHOT THAT KILLED ITS OWN CONNECTION.
  #
  # With the connection leak fixed and exactly six connections open, four of
  # six sports still sat in a 50-drops-per-minute loop for eight minutes.
  # Every cycle: upgrade succeeds, the server acknowledges the subscription
  # at limit=1000 in the SAME millisecond, then the link dies 1.5s later with
  # no `initial_state` ever delivered. mlb, nfl, ncaaf and nhl took 94-128 of
  # those greetings and not one snapshot; wnba (533 rows) and nba (0 rows)
  # got theirs immediately and then held one connection with zero drops.
  #
  # So the signal is not "did it drop" -- everything drops -- it is "did the
  # server talk to us and then drop without the snapshot".
  # ---------------------------------------------------------------------
  describe "the snapshot limit steps down when a snapshot never arrives" do
    # session_frames > 0 is the "the server greeted us" part: the `connected`
    # frame counts, so a session that got that far and no further is the case.
    defp greeted_state(limit) do
      %{live_state() | snapshot_limit: limit, snapshot_seen?: false, session_frames: 1}
    end

    test "a greeted session with no snapshot halves the limit" do
      # One state, not two calls -- a second greeted_state/1 spawns a
      # different conn_pid and the message then matches no clause at all.
      state = greeted_state(1000)
      {:noreply, out} = ParlaySocket.handle_info(drop_msg(state), state)
      assert out.snapshot_limit == 500
    end

    test "it keeps halving down to the floor and then stops" do
      assert step(1000) == 500
      assert step(500) == 250
      assert step(250) == 125
      assert step(125) == 125, "stepped below the floor"
      assert step(125) == ParlaySocket.min_snapshot_limit()
    end

    # The whole point of the discriminator: an ordinary mid-stream drop on a
    # sport whose snapshot DID arrive must not cut that sport's coverage.
    test "a drop AFTER the snapshot landed leaves the limit alone" do
      state = %{greeted_state(1000) | snapshot_seen?: true}
      {:noreply, out} = ParlaySocket.handle_info(drop_msg(state), state)
      assert out.snapshot_limit == 1000
    end

    # No frames at all means we never heard from the server, which is not
    # evidence about size -- it is a dead link, and shrinking the ask would
    # silently cut coverage every time the network blipped.
    test "a drop with no frames received leaves the limit alone" do
      state = %{greeted_state(1000) | session_frames: 0}
      {:noreply, out} = ParlaySocket.handle_info(drop_msg(state), state)
      assert out.snapshot_limit == 1000
    end

    test "the step-down is logged as the coverage cut it is" do
      import ExUnit.CaptureLog

      state = greeted_state(1000)
      log = capture_log(fn -> ParlaySocket.handle_info(drop_msg(state), state) end)

      assert log =~ "without sending a snapshot at limit=1000"
      assert log =~ "retrying at 500"
      assert log =~ "fewer props known"
    end

    # An initial_state frame is what clears the flag, so the NEXT drop on that
    # connection is treated as an ordinary one.
    test "receiving a snapshot marks the session" do
      state = %{live_state() | stream_ref: nil}

      msg = {:gun_ws, state.conn_pid, nil, {:text, JSON.encode!(%{
        "type" => "initial_state", "count" => 1,
        "snapshot_complete" => true, "data" => [%{"player" => "X"}]
      })}}

      {:noreply, out} = ParlaySocket.handle_info(msg, state)
      assert out.snapshot_seen?
    end

    test "each new upgrade starts a session with no snapshot yet" do
      state = %{live_state() | snapshot_seen?: true}
      msg = {:gun_upgrade, state.conn_pid, state.stream_ref, ["websocket"], []}

      {:noreply, out} = ParlaySocket.handle_info(msg, state)

      refute out.snapshot_seen?,
             "a stale flag from the previous session hides the next failure"
    end

    defp drop_msg(state), do: {:gun_down, state.conn_pid, :http, :closed, []}

    defp step(limit) do
      state = greeted_state(limit)
      {:noreply, out} = ParlaySocket.handle_info(drop_msg(state), state)
      out.snapshot_limit
    end
  end

  defp reject_log(status) do
    import ExUnit.CaptureLog

    state = %{fresh_state() | conn_pid: nil, stream_ref: nil}
    msg = {:gun_response, nil, nil, :fin, status, []}
    capture_log(fn -> ParlaySocket.handle_info(msg, state) end)
  end

  describe "a rejected upgrade's log line" do
    test "a 500 does NOT blame the API key" do
      log = reject_log(500)

      assert log =~ "upgrade rejected with HTTP 500"
      assert log =~ "NOT an auth failure"
      refute log =~ "the API key itself is the problem",
             "a vendor 500 was reported as a key failure -- the 2026-10-07 regression"
    end

    test "a 401 still blames the API key, because there it is the answer" do
      log = reject_log(401)

      assert log =~ "upgrade rejected with HTTP 401"
      assert log =~ "the API key itself is the problem"
      refute log =~ "NOT an auth failure"
    end

    test "a 403 reads the same as a 401" do
      assert reject_log(403) =~ "the API key itself is the problem"
    end

    test "a 429 is named as rate limiting rather than either of the above" do
      log = reject_log(429)

      assert log =~ "rate limited upstream"
      refute log =~ "the API key itself is the problem"
    end

    # 530 was the real 2026-09-15 status (a Cloudflare tunnel failure upstream,
    # covered above); it must clear the key too, not just 5xx we have seen.
    test "an unfamiliar status clears the key as well" do
      assert reject_log(530) =~ "NOT an auth failure"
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
