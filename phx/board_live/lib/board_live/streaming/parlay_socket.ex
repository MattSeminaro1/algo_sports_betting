defmodule BoardLive.ParlaySocket do
  @moduledoc """
  The real ParlayAPI live connection, one GenServer per sport -- built on
  `:gun` directly (see mix.exs for why not websockex). Ported from
  prediction/parlay_ws.py's `ParlayWS`; the close-code handling itself lives
  in `BoardLive.ParlayProtocol` (pure, tested separately) so this module is
  only the socket plumbing: connect, read frames, reconnect on the schedule
  ParlayProtocol computes.

  ONE PROCESS, NOT TWO. An earlier draft split this into an outer
  supervising GenServer plus an inner WebSockex client so the outer process
  could own reconnect state without a socket library's own auto-reconnect
  fighting it. `:gun` doesn't impose that split -- it just sends plain
  messages (`:gun_up`, `:gun_ws`, `:gun_down`, ...) to whichever process
  opened the connection, so one GenServer's `handle_info` can own the
  socket AND the reconnect state directly, same shape as parlay_ws.py's own
  `_session()` + `run()` living in one class.

  SILENCE TIMEOUT, SEPARATELY FROM CLOSE HANDLING. ParlayAPI's own
  heartbeat is every 30s; two missed heartbeats (75s of nothing) means the
  link is dead even if the TCP socket hasn't noticed and `:gun_down` never
  fires. Mirrors parlay_ws.py's SILENCE_TIMEOUT_S exactly, for the same
  reason: a socket that LOOKS connected but has gone silent is worse than
  one that visibly closed, because nothing else here would ever notice.
  """
  use GenServer
  require Logger

  alias BoardLive.ParlayProtocol

  @topic "board:ticks"
  @host ~c"parlay-api.com"
  @port 443
  @silence_timeout_ms 75_000

  @doc "The PubSub topic every live quote broadcasts on -- BoardLive.Matcher's input."
  def topic, do: @topic

  def start_link(sport) when is_binary(sport) do
    GenServer.start_link(__MODULE__, sport, name: via(sport))
  end

  def child_spec(sport) do
    %{id: {__MODULE__, sport}, start: {__MODULE__, :start_link, [sport]}, restart: :permanent}
  end

  defp via(sport), do: {:via, Registry, {BoardLive.ParlayRegistry, sport}}

  @doc """
  Live stats for one sport's connection -- for the control panel. Returns
  `:not_running` rather than crashing/timing out when the sport has been
  stopped (BoardLive.ParlaySupervisor.stop_sport/1) or was never started,
  since "off" is a normal, expected state a control panel has to render,
  not an error.
  """
  def stats(sport) do
    GenServer.call(via(sport), :stats)
  rescue
    ArgumentError -> :not_running
  catch
    :exit, _ -> :not_running
  end

  @impl true
  def handle_call(:stats, _from, state) do
    stats = %{
      sport: state.sport,
      connected?: state.conn_pid != nil,
      published_count: state.published_count,
      session_frames: state.session_frames,
      delay_ms: state.delay_ms,
      # THE SIGNAL WORTH JUDGING A FEED ON, and the reason is @silence_timeout_ms
      # above: the upstream sends a heartbeat every 30s, so frames arrive
      # whether or not there is a single game on the board.
      #
      # That makes frame age unambiguous in a way nothing else here is.
      # `published_count` and the archive's row count are slate-driven -- a thin
      # Tuesday legitimately produces nothing for hours, which is why the
      # freshness check that reads archive mtime needs a two-hour grace before
      # it dares call anything wrong. Frame age needs no grace: 75 seconds of
      # silence already means the link is dead, and this process says so itself
      # by forcing a reconnect.
      #
      # `session_frames` is NOT a substitute: it resets to 0 on every connect,
      # so a reader has to take two samples to learn anything. An age answers
      # the question in one.
      last_frame_age_ms: frame_age_ms(state)
    }

    {:reply, stats, state}
  end

  defp frame_age_ms(%{last_frame_at: nil}), do: nil

  defp frame_age_ms(%{last_frame_at: at}),
    do: System.monotonic_time(:millisecond) - at

  @impl true
  def init(sport) do
    api_key = System.get_env("PARLAY_API_KEY")

    if is_nil(api_key) or api_key == "" do
      # Fail loudly, not silently: a missing key here must not look like a
      # network problem that a reconnect loop will eventually fix, because
      # it never will.
      {:stop, "PARLAY_API_KEY is not set -- BoardLive.ParlaySocket needs a real key"}
    else
      state = %{
        sport: sport,
        api_key: api_key,
        conn_pid: nil,
        stream_ref: nil,
        monitor_ref: nil,
        session_frames: 0,
        published_count: 0,
        delay_ms: ParlayProtocol.initial_other_backoff_ms(),
        reconnect_pending?: false,
        silence_ref: nil,
        # Per-connection, stepped down by snapshot_backoff/1 when the server
        # greets us and then dies without ever delivering a snapshot.
        # snapshot_limit/0 rather than @snapshot_limit: the attribute is
        # defined further down, beside the measurements that justify it, and
        # an attribute must be set before it is read at compile time.
        snapshot_limit: snapshot_limit(),
        snapshot_seen?: false,
        # Monotonic, so it cannot be dragged around by a clock adjustment --
        # this number exists to be subtracted from `now`, and a wall clock that
        # steps backwards would read as a feed that went silent.
        last_frame_at: nil
      }

      {:ok, state, {:continue, :connect}}
    end
  end

  @impl true
  def handle_continue(:connect, state) do
    case :gun.open(@host, @port, gun_open_opts()) do
      {:ok, conn_pid} ->
        ref = Process.monitor(conn_pid)

        # ARM THE SILENCE TIMER HERE, not only once the upgrade succeeds.
        #
        # THIS IS THE 2026-09-18 OUTAGE. reset_silence_timer/1 was called in
        # exactly two places -- on :gun_upgrade and on each frame -- so the
        # window between :gun.open returning {:ok, _} and the websocket upgrade
        # completing had NO timeout at all. A connection that opens but never
        # upgrades (precisely what the Cloudflare HTTP 530s look like) left the
        # process sitting with conn_pid set and reconnect_pending? false,
        # waiting forever for a message that never arrives.
        #
        # All four sockets entered that state at 22:27 and stayed there for
        # ELEVEN HOURS AND FIFTY MINUTES. The VM was fine, the service read
        # Running, the supervisor saw no crash to restart, and the log went
        # completely silent -- there was nothing left to log. Only /api/health
        # noticed, because frame age kept climbing.
        #
        # Arming it at connect makes the timer mean what its name always
        # implied: "no frames for 75s means this link is dead", covering the
        # handshake as well as the steady state. A stale timer is already
        # harmless -- every one carries a ref and a non-matching ref is
        # ignored.
        {:noreply,
         reset_silence_timer(%{
           state
           | conn_pid: conn_pid,
             monitor_ref: ref,
             reconnect_pending?: false
         })}

      {:error, reason} ->
        Logger.warning("ParlaySocket(#{state.sport}): :gun.open failed: #{inspect(reason)}")
        schedule_reconnect(state, :other)
    end
  end

  # ------------------------------------------------------------- gun events

  # THE SNAPSHOT DEFAULTS ARE NOT GENEROUS AND WE WERE TAKING THEM.
  #
  # On connect the API sends a `connected` frame naming its filters, then an
  # `initial_state` snapshot. Asked with no parameters it answers:
  #
  #     filters: {"limit": 500, "max_age_s": 600, "kinds": null, ...}
  #     initial_state: count=500, snapshot_complete=false, truncated=true,
  #       reasons=[game_row_limit, odds_fetch_limit_reached,
  #                props_fetch_limit_reached, snapshot_row_limit]
  #
  # So every connect started from a truncated base and only recovered as books
  # happened to tick each prop. Measured against the same board the 17:00 batch
  # read: 245 standard props the batch had were ones this socket had NEVER
  # received, because a game two days out may not tick for hours.
  #
  # Two of those limits are ours to set, and measured on baseball_mlb:
  #
  #     default                  count= 500  complete=false  4 reasons
  #     limit=1000               count=1000  complete=false  4 reasons
  #     kinds=prop&limit=1000    count=1000  complete=false  2 reasons
  #     limit=2000               REFUSED -- "less than or equal to 1000"
  #
  # 1000 is the server's ceiling. `kinds=prop` is the bigger win of the two:
  # it stops half the snapshot being spent on moneylines and totals this app
  # never prices, which removed `game_row_limit` and `odds_fetch_limit_reached`
  # outright. With both, the snapshot delivered 774 props immediately against
  # ~500 mixed rows before.
  #
  # `max_age_s` is NOT raisable -- 86400 is answered with HTTP 403 on this key
  # -- so a prop no book has repriced in 10 minutes is still absent from the
  # snapshot and still has to wait for a tick. That is the residual gap, and it
  # belongs to the feed rather than to us.
  @snapshot_limit 1000
  def snapshot_limit, do: @snapshot_limit

  # The floor for snapshot_backoff/1. 1000 -> 500 -> 250 -> 125 and no
  # further: below this a snapshot is too thin to be worth the reconnect, and
  # a link that still cannot carry 125 rows is not failing over size.
  @min_snapshot_limit 125
  def min_snapshot_limit, do: @min_snapshot_limit

  @impl true
  def handle_info({:gun_up, conn_pid, _protocol}, %{conn_pid: conn_pid} = state) do
    path =
      "/v1/ws/odds/#{state.sport}?apiKey=#{state.api_key}" <>
        "&kinds=prop&limit=#{state.snapshot_limit}"

    stream_ref = :gun.ws_upgrade(conn_pid, path)
    {:noreply, %{state | stream_ref: stream_ref}}
  end

  def handle_info(
        {:gun_upgrade, conn_pid, stream_ref, ["websocket"], _headers},
        %{conn_pid: conn_pid, stream_ref: stream_ref} = state
      ) do
    Logger.info("ParlaySocket(#{state.sport}): connected")

    # RESET THE BACKOFF, not just the frame count. delay_ms was written in
    # exactly two places -- init/1 and schedule_reconnect/2 -- and never here,
    # so a sequence of :other failures ratcheted 1s -> 2s -> ... -> 60s and
    # then STAYED at 60s for the life of the process, however healthy the link
    # became. The next single transient blip then cost a full minute of ticks
    # instead of a second.
    #
    # It was invisible until 2026-09-15 because it was being papered over by a
    # crash: an unhandled message killed the process, the supervisor restarted
    # it, and init/1 reset the backoff as a side effect. Fixing the crash that
    # evening is precisely what made this reachable -- the process now survives,
    # so nothing resets it. A fix that removes a crash can promote a latent bug
    # to a live one, which is an argument for looking at what the crash was
    # hiding rather than only at the crash.
    {:noreply,
     reset_silence_timer(%{
       state
       | session_frames: 0,
         snapshot_seen?: false,
         delay_ms: ParlayProtocol.initial_other_backoff_ms()
     })}
  end

  # An upgrade that didn't succeed (bad key, host rejected it outright,
  # etc.) surfaces as an ordinary HTTP response instead of a websocket
  # upgrade -- worth logging the status plainly since a 401/403 here means
  # "the key is wrong", not "the network hiccuped", and looks identical to
  # every other disconnect otherwise.
  #
  # THE HINT IS PER-STATUS, AND THAT IS THE WHOLE POINT. Until 2026-10-07 the
  # note "401/403 means the API key itself is the problem" was appended to
  # EVERY status, so ParlayAPI's afternoon of 500s -- 290 of them between
  # 14:08 and 20:07, the same upstream outage that killed the 17:00 batch's
  # match step on /sports/baseball_mlb/events -- read as an authentication
  # failure and sent a human to check a key that was valid the entire time.
  # A diagnostic that names a cause the status code has already ruled out is
  # worse than no diagnostic, because it is believed.
  def handle_info(
        {:gun_response, conn_pid, _stream_ref, _is_fin, status, _headers},
        %{conn_pid: conn_pid} = state
      ) do
    Logger.warning(
      "ParlaySocket(#{state.sport}): upgrade rejected with HTTP #{status} " <>
        upgrade_hint(status)
    )

    drop_and_reconnect(state, :other)
  end

  def handle_info(
        {:gun_ws, conn_pid, stream_ref, {:text, msg}},
        %{conn_pid: conn_pid, stream_ref: stream_ref} = state
      ) do
    state =
      %{
        state
        | session_frames: state.session_frames + 1,
          last_frame_at: System.monotonic_time(:millisecond)
      }
      |> handle_frame(msg)
      |> reset_silence_timer()

    {:noreply, state}
  end

  # A close frame WITH a code is the case ParlayProtocol.classify_close/2
  # exists for -- 1013 means opposite things depending on session_frames.
  def handle_info(
        {:gun_ws, conn_pid, stream_ref, {:close, code, _close_msg}},
        %{conn_pid: conn_pid, stream_ref: stream_ref} = state
      ) do
    class = ParlayProtocol.classify_close(code, state.session_frames)
    log_close(state, code, class)
    drop_and_reconnect(state, class)
  end

  def handle_info(
        {:gun_ws, conn_pid, stream_ref, :close},
        %{conn_pid: conn_pid, stream_ref: stream_ref} = state
      ) do
    drop_and_reconnect(state, :other)
  end

  def handle_info({:gun_error, conn_pid, _stream_ref, reason}, %{conn_pid: conn_pid} = state) do
    Logger.warning("ParlaySocket(#{state.sport}): gun error: #{inspect(reason)}")
    drop_and_reconnect(state, :other)
  end

  # The TCP connection itself dropped without a clean WS close frame -- no
  # code to classify, so :other (exponential backoff).
  def handle_info({:gun_down, conn_pid, _proto, reason, _killed}, %{conn_pid: conn_pid} = state) do
    if state.reconnect_pending? do
      # A reconnect is already scheduled, so don't schedule a second one --
      # but this connection still has to be torn down. Returning the state
      # untouched is what leaked it.
      {:noreply, teardown(state)}
    else
      Logger.warning("ParlaySocket(#{state.sport}): connection down: #{inspect(reason)}")
      drop_and_reconnect(state, :other)
    end
  end

  # Safety net for a gun process that dies without going through the normal
  # close/down messages above. Guarded by reconnect_pending? so a death that
  # ALSO fired :gun_down/:gun_ws close doesn't schedule two reconnects.
  def handle_info(
        {:DOWN, ref, :process, _pid, reason},
        %{monitor_ref: ref, reconnect_pending?: false} = state
      ) do
    Logger.warning("ParlaySocket(#{state.sport}): connection process died: #{inspect(reason)}")
    # Already dead, so the close is a no-op -- routed through the shared
    # teardown anyway so that "every path that abandons a connection goes
    # through teardown/1" has no exceptions to remember.
    drop_and_reconnect(state, :other)
  end

  def handle_info({:DOWN, ref, :process, _pid, _reason}, %{monitor_ref: ref} = state) do
    {:noreply, state}
  end

  def handle_info(:reconnect, state) do
    {:noreply, %{state | reconnect_pending?: false}, {:continue, :connect}}
  end

  # Two missed 30s heartbeats with nothing else received either -- the link
  # is dead even though nothing has said so. Force a reconnect rather than
  # sit connected-looking and silent forever.
  def handle_info({:silence_timeout, ref}, %{silence_ref: ref} = state) do
    Logger.warning(
      "ParlaySocket(#{state.sport}): no frame for #{@silence_timeout_ms}ms " <>
        "(heartbeat is 30s) -- treating the link as dead"
    )

    drop_and_reconnect(state, :other)
  end

  def handle_info({:silence_timeout, _stale_ref}, state), do: {:noreply, state}

  # SAFETY NET, not a theoretical case -- observed live: a reconnect can
  # complete (new conn_pid/stream_ref in state) while a message from the
  # PREVIOUS, now-closed connection is still in flight. Every specific
  # clause above guards on the message's conn_pid/stream_ref matching
  # CURRENT state, so a stale message falls through to here instead of
  # crashing the process on a no-matching-clause error -- which is exactly
  # what happened before this existed (americanfootball_ncaaf, first live
  # run: an initial_state frame from a dead connection killed the process;
  # the supervisor restarted it, but a race this routine shouldn't ever
  # need OTP's safety net to survive). Catches every gun message shape;
  # deliberately last so every specific, current-connection clause above
  # still wins when it applies.
  # Arities matter here -- gun's own message shapes, not a guess:
  #   {:gun_up, conn, protocol}                                   -- 3
  #   {:gun_ws, conn, stream_ref, frame}                          -- 4
  #   {:gun_error, conn, stream_ref, reason}                      -- 4
  #   {:gun_upgrade, conn, stream_ref, protocols, headers}        -- 5
  #   {:gun_down, conn, protocol, reason, killed_streams}         -- 5
  #   {:gun_data, conn, stream_ref, is_fin, data}                 -- 5
  #   {:gun_response, conn, stream_ref, is_fin, status, headers}  -- 6
  #
  # :gun_data WAS MISSING FROM THIS LIST, and the comment above claimed the
  # set was complete. It is the body that follows a REJECTED upgrade: gun
  # sends :gun_response with the status, then :gun_data with the payload. On
  # 2026-09-15 at 20:35 ParlayAPI returned HTTP 530 with the body
  # "error code: 1033\n" (a Cloudflare tunnel failure upstream, nothing to do
  # with this box or the key), every sport got one, and every sport's process
  # died on no-matching-clause -- simultaneously, because they all talk to the
  # same host. That exhausted the supervisor's restart budget and TOOK THE
  # WHOLE APPLICATION DOWN, crash dump and all. An upstream having a bad
  # minute is not supposed to be able to do that.
  def handle_info({:gun_up, _conn_pid, _protocol}, state), do: {:noreply, state}

  def handle_info({tag, _conn_pid, _a, _b}, state)
      when tag in [:gun_ws, :gun_error],
      do: {:noreply, state}

  def handle_info({tag, _conn_pid, _a, _b, _c}, state)
      when tag in [:gun_upgrade, :gun_down, :gun_data],
      do: {:noreply, state}

  def handle_info({:gun_response, _conn_pid, _a, _b, _c, _d}, state), do: {:noreply, state}

  # AND a real catch-all, because enumerating gun's shapes is what just failed.
  # The list above is still worth having -- it documents the protocol and keeps
  # the intent legible -- but it must not be the only thing standing between an
  # unfamiliar message and a dead connection. Logged rather than silent: a
  # message arriving here means the list is incomplete again, and that is worth
  # knowing without it being worth an outage.
  def handle_info(msg, state) do
    Logger.warning(
      "ParlaySocket(#{state.sport}): unhandled message #{inspect(msg, limit: 5)}"
    )

    {:noreply, state}
  end

  # ------------------------------------------------------------------ frame

  # Logging every published row was how the first live connection got
  # verified end to end -- 685 real rows in 15s across 4 sports, confirmed
  # by eye. Left running, that's ~45/s of log spam across four sockets
  # forever, so this logs a one-line summary every @log_every_n rows
  # instead (same idea as parlay_ws.py's own report(), a count, not a
  # transcript).
  @log_every_n 500

  defp handle_frame(state, raw) do
    case JSON.decode(raw) do
      {:ok, %{"type" => "heartbeat"}} ->
        state

      # THE SERVER TELLS US WHEN IT HELD SOMETHING BACK, and this used to fall
      # into the `_other` clause and vanish. Every connect reported
      # snapshot_complete=false and nobody heard it, so the pool being thinner
      # than the REST listing looked like a property of streaming rather than
      # a truncation we could act on. Logged at warning precisely because it
      # is actionable: the reasons name which cap was hit.
      {:ok, %{"type" => "initial_state"} = msg} ->
        log_snapshot(state, msg)
        rows = msg["data"] || []
        state = %{state | snapshot_seen?: true}
        Enum.reduce(List.wrap(rows), state, &publish_row(&2, &1))

      # Carries the filters actually in force. Worth a line at INFO so a
      # future change to the server's defaults is visible in the log rather
      # than inferred from a shrinking pool.
      {:ok, %{"type" => "connected"} = msg} ->
        Logger.info(
          "ParlaySocket(#{state.sport}): connected, filters " <>
            "#{inspect(msg["filters"])} push_mode=#{inspect(msg["push_mode"])}"
        )

        state

      {:ok, %{"data" => data}} when is_map(data) ->
        publish_row(state, data)

      {:ok, %{"data" => data}} when is_list(data) ->
        Enum.reduce(data, state, &publish_row(&2, &1))

      {:ok, _other} ->
        state

      {:error, _} ->
        state
    end
  end

  defp log_snapshot(state, msg) do
    count = msg["count"] || length(List.wrap(msg["data"] || []))

    if msg["snapshot_complete"] == false or msg["truncated"] == true do
      Logger.warning(
        "ParlaySocket(#{state.sport}): snapshot TRUNCATED at #{count} rows " <>
          "(limit #{inspect(msg["snapshot_limit"])}) -- " <>
          "#{inspect(msg["snapshot_partial_reasons"])}. Props not in it are " <>
          "unknown to this node until a book ticks them."
      )
    else
      Logger.info("ParlaySocket(#{state.sport}): snapshot complete, #{count} rows")
    end
  end

  defp publish_row(state, row) when is_map(row) do
    envelope = ParlayProtocol.to_envelope_payload(row, state.sport)

    if ParlayProtocol.real_two_sided_player_prop?(envelope) do
      q = ParlayProtocol.to_quote(envelope)
      Phoenix.PubSub.broadcast(BoardLive.PubSub, @topic, {:tick, q})
      published = state.published_count + 1

      if rem(published, @log_every_n) == 0 do
        Logger.info("ParlaySocket(#{state.sport}): published #{published} rows so far")
      end

      %{state | published_count: published}
    else
      state
    end
  end

  defp publish_row(state, _), do: state

  # ------------------------------------------------------------- reconnect

  defp schedule_reconnect(state, class) do
    delay = ParlayProtocol.next_backoff_ms(class, state.delay_ms)
    jittered = ParlayProtocol.jittered(delay)
    Process.send_after(self(), :reconnect, jittered)
    {:noreply, %{state | delay_ms: delay, reconnect_pending?: true}}
  end

  defp log_close(state, code, :resync) do
    Logger.info("ParlaySocket(#{state.sport}): resync requested (#{code}), reconnecting promptly")
  end

  defp log_close(state, code, :refusal) do
    Logger.warning(
      "ParlaySocket(#{state.sport}): REFUSED (#{code}) -- this key is already " <>
        "streaming, or the connection cap is full. Backing off rather than " <>
        "retrying into it."
    )
  end

  defp log_close(state, code, :other) do
    Logger.warning("ParlaySocket(#{state.sport}): closed (#{code})")
  end

  defp reset_silence_timer(state) do
    ref = make_ref()
    Process.send_after(self(), {:silence_timeout, ref}, @silence_timeout_ms)
    %{state | silence_ref: ref}
  end

  # 401/403 is the ONLY shape that implicates the key. Everything else
  # explicitly clears it, so the next reader does not go looking there.
  defp upgrade_hint(status) when status in [401, 403],
    do: "-- the API key itself is the problem, not the network"

  defp upgrade_hint(429),
    do: "-- rate limited upstream, not a key problem"

  defp upgrade_hint(_status),
    do: "-- NOT an auth failure (that would be 401/403), so the key is fine and this is upstream of us"

  # ONE CONNECTION PER PROCESS, AND IT IS THIS FUNCTION'S JOB TO KEEP IT THAT WAY.
  #
  # THE 2026-10-07 CONNECTION LEAK. Twenty minutes after a reboot this node
  # held 592 ESTABLISHED TLS connections to parlay-api.com on a single API
  # key, and the dashboard showed "waiting for the first tick..." the entire
  # time. /api/health read `connected?: true, streaming?: true` for all six
  # sports with frame ages under five seconds, because the only frames
  # arriving were the handshake frames of a reconnect loop running 30 times a
  # minute. `published_count` was 0 for four of the six sports.
  #
  # Three paths abandoned a connection without closing it:
  #
  #   * the close frame WITH a code -- set conn_pid: nil first, so the pid was
  #     lost and nothing could ever close it
  #   * the bare close frame -- same
  #   * :gun_down -- kept conn_pid, and the next :gun.open overwrote it
  #
  # :gun_error and :silence_timeout called close_gun/1 and were fine, which is
  # what made this hard to see: the teardown existed, three callers just did
  # not reach it. So there is no longer a caller that CAN forget -- every path
  # that gives up on a connection goes through here, and the tests assert the
  # state invariant (conn_pid and monitor_ref both nil) that only this
  # function establishes.
  #
  # Compounding it: :gun.open was called without `retry: 0`, so every orphan
  # kept reconnecting on gun's OWN schedule, holding its connection open and
  # invisible to us -- its :gun_up no longer matched our conn_pid, so it could
  # never upgrade or deliver a frame again. The leak was self-feeding: more
  # orphans, more server-side shedding, more drops, more orphans.
  defp drop_and_reconnect(state, class),
    do: schedule_reconnect(state |> snapshot_backoff() |> teardown(), class)

  # A SNAPSHOT TOO BIG TO SURVIVE IS INDISTINGUISHABLE FROM A DEAD LINK,
  # unless you look at what the session got through before it died.
  #
  # 2026-10-07 21:21, measured on the fixed build with the connection leak
  # already gone and exactly six connections open. Four of six sports sat in
  # a 50-drops-per-minute loop for eight straight minutes, and every cycle
  # looked like this:
  #
  #   21:29:03.038  baseball_mlb: connected                       <- upgrade OK
  #   21:29:03.038  baseball_mlb: connected, filters %{"limit" => 1000, ...}
  #   21:29:04.545  baseball_mlb: connection down: :closed        <- 1.5s later
  #
  # The upgrade succeeds and the server ACKNOWLEDGES the subscription at
  # limit=1000 in the same millisecond -- so the key, the session and the
  # network are all fine -- and then the link dies before `initial_state`
  # ever arrives. mlb, nfl, ncaaf and nhl received 94-128 of those greetings
  # each and not one snapshot. basketball_wnba (533 rows) and basketball_nba
  # (0 rows) got theirs in one go and then held a single connection for the
  # rest of the night with ZERO drops.
  #
  # The split is by snapshot size, nothing else, which is also what the ten
  # close-code 1009s ("message too big") earlier the same day were saying --
  # all of them on mlb, ncaaf and nfl, none on the basketballs.
  #
  # So: a session that got as far as the server talking to us but never got
  # its snapshot asks for half as much next time. Stepping down rather than
  # pinning a lower constant because the ceiling that works is per-sport and
  # moves with the board -- CFB's 8,165 rows and WNBA's 533 do not have the
  # same answer, and 1000 was measured as RIGHT for mlb on 2026-09-29 (see
  # snapshot_limit/0) and wrong for it tonight.
  #
  # `session_frames > 0` is what distinguishes "the snapshot killed it" from
  # "the network never came up": no frames at all means we never heard from
  # the server, which is not evidence about size.
  defp snapshot_backoff(%{snapshot_seen?: true} = state), do: state

  defp snapshot_backoff(%{session_frames: 0} = state), do: state

  defp snapshot_backoff(%{snapshot_limit: limit} = state)
       when limit <= @min_snapshot_limit,
       do: state

  defp snapshot_backoff(state) do
    next = max(div(state.snapshot_limit, 2), @min_snapshot_limit)

    # WARNING, not info: this is a deliberate coverage cut. Props outside the
    # smaller snapshot are unknown to this node until a book ticks them, which
    # is the same cost log_snapshot/2 already shouts about for truncation.
    Logger.warning(
      "ParlaySocket(#{state.sport}): the server greeted us and then dropped " <>
        "the link without sending a snapshot at limit=#{state.snapshot_limit} " <>
        "-- retrying at #{next}. Smaller snapshot = fewer props known until a " <>
        "book ticks them."
    )

    %{state | snapshot_limit: next}
  end

  defp teardown(state) do
    close_gun(state)
    demonitor(state.monitor_ref)
    %{state | conn_pid: nil, stream_ref: nil, monitor_ref: nil}
  end

  # [:flush] because close_gun/1 kills the gun process: without it the :DOWN
  # for a connection we deliberately closed arrives after monitor_ref has been
  # cleared, matches no :DOWN clause, and lands in the unhandled-message
  # warning path.
  defp demonitor(nil), do: :ok
  defp demonitor(ref), do: Process.demonitor(ref, [:flush])

  # `retry: 0` IS PART OF THE LEAK FIX, not a tuning knob -- see
  # drop_and_reconnect/2. gun's default is 5 internal retries, which gave a
  # connection a reconnect policy of its own, racing the one this GenServer
  # already implements in schedule_reconnect/2. Exposed as a function so a
  # test can pin it; nothing else reads it.
  def gun_open_opts, do: %{transport: :tls, protocols: [:http], retry: 0}

  defp close_gun(%{conn_pid: nil}), do: :ok
  defp close_gun(%{conn_pid: conn_pid}), do: :gun.close(conn_pid)
end
