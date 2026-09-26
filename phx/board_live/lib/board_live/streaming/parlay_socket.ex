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
    case :gun.open(@host, @port, %{transport: :tls, protocols: [:http]}) do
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

  @impl true
  def handle_info({:gun_up, conn_pid, _protocol}, %{conn_pid: conn_pid} = state) do
    path =
      "/v1/ws/odds/#{state.sport}?apiKey=#{state.api_key}" <>
        "&kinds=prop&limit=#{@snapshot_limit}"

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
         delay_ms: ParlayProtocol.initial_other_backoff_ms()
     })}
  end

  # An upgrade that didn't succeed (bad key, host rejected it outright,
  # etc.) surfaces as an ordinary HTTP response instead of a websocket
  # upgrade -- worth logging the status plainly since a 401/403 here means
  # "the key is wrong", not "the network hiccuped", and looks identical to
  # every other disconnect otherwise.
  def handle_info(
        {:gun_response, conn_pid, _stream_ref, _is_fin, status, _headers},
        %{conn_pid: conn_pid} = state
      ) do
    Logger.warning(
      "ParlaySocket(#{state.sport}): upgrade rejected with HTTP #{status} " <>
        "(401/403 means the API key itself is the problem, not the network)"
    )

    close_gun(state)
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, :other)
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
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, class)
  end

  def handle_info(
        {:gun_ws, conn_pid, stream_ref, :close},
        %{conn_pid: conn_pid, stream_ref: stream_ref} = state
      ) do
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, :other)
  end

  def handle_info({:gun_error, conn_pid, _stream_ref, reason}, %{conn_pid: conn_pid} = state) do
    Logger.warning("ParlaySocket(#{state.sport}): gun error: #{inspect(reason)}")
    close_gun(state)
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, :other)
  end

  # The TCP connection itself dropped without a clean WS close frame -- no
  # code to classify, so :other (exponential backoff).
  def handle_info({:gun_down, conn_pid, _proto, reason, _killed}, %{conn_pid: conn_pid} = state) do
    if state.reconnect_pending? do
      {:noreply, state}
    else
      Logger.warning("ParlaySocket(#{state.sport}): connection down: #{inspect(reason)}")
      schedule_reconnect(%{state | stream_ref: nil}, :other)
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
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, :other)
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

    close_gun(state)
    schedule_reconnect(%{state | conn_pid: nil, stream_ref: nil}, :other)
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

  defp close_gun(%{conn_pid: nil}), do: :ok
  defp close_gun(%{conn_pid: conn_pid}), do: :gun.close(conn_pid)
end
