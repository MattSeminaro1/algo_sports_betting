defmodule BoardLive.Relay.Handler do
  @moduledoc """
  WebSock handler for the PrizePicks browser extension's relay --
  prediction.pickem_extension/relay.js dials in exactly the same way it
  dials prediction.pickem_bridge.py today (ws://127.0.0.1:PORT, raw JSON
  text frames, no auth, no subprotocol): connect, send one JSON object
  per frame, reconnect with backoff on disconnect. Nothing about relay.js
  or hook.js needs to change for this to receive the same traffic --
  see BoardLive.Relay's moduledoc for why this listens on a DIFFERENT
  port than the real bridge for now.

  Ported here, faithfully: raw capture (bounded per-body and per-run,
  same limits as Python), slip snapshot capture (the fixed slip_latest.json
  path prediction.price_slip.py reads), the same kind/heartbeat counters
  BoardLive.Relay.Stats exposes to the Control tab, AND (as of the second
  pass) board upserts into data/board.db's `board` table plus
  account_snapshots/entries writes -- see BoardLive.Relay.Store's
  moduledoc for exactly what those do and don't populate (identity.py's
  player/game resolution and several accountstore.py columns are
  deliberately not ported; see there for why each one specifically is
  safe to skip).

  Still NOT ported: entry_legs (needs the same JSON:API `included`
  resolution accountstore.record_legs/2 does, for a table nothing here
  reads yet either). The transactions table WAS ported 2026-09-15, for
  the Performance tab's real-time deposits/withdrawals -- see
  BoardLive.Relay.Transactions for the detection heuristic (the
  endpoint has no fixed name, so this can't just match a URL the way
  /projections or /v1/entries can) and BoardLive.Relay.Store's
  record_transactions/3 for the write itself.
  """
  @behaviour WebSock

  require Logger

  alias BoardLive.Relay.{BoardProjections, PushFrame, Store, Transactions}

  @api_hosts ~w(api.prizepicks.com api.prizepicks.net prizepicks.com/api)
  @account_url "/users/current"
  @entries_url "/v1/entries"
  @capture_body_max 256 * 1024

  # THE BUDGET IS PER DAY, NOT PER RUN, and that distinction is worth 1.3 GB.
  #
  # It used to be counted in GenServer state alone, so it reset to zero every
  # time the process restarted. A restart loop therefore multiplied it without
  # any limit: 595 capture files on 2026-09-17 and 370 on 09-18, totalling
  # 1.37 GB of raw frames nothing reads programmatically -- while every log
  # line said the budget was being enforced, because per-run it was.
  #
  # Seeded from what is ALREADY on disk for today at open time, so a restart
  # resumes the day's tally instead of starting a fresh one.
  @capture_budget 64 * 1024 * 1024

  @impl true
  def init(_opts) do
    BoardLive.Relay.Stats.client_connected()
    Logger.info("BoardLive.Relay: extension connected")
    {:ok,
     %{
       capture_fh: nil,
       # Today's bytes already on disk, not 0 -- see @capture_budget.
       capture_bytes: captured_today(),
       capture_full: false,
       slip_fh: nil
     }}
  end

  @impl true
  def handle_in({raw, opcode: :text}, state) do
    frame = decode(raw)
    kind = Map.get(frame, "kind", "?")
    BoardLive.Relay.Stats.frame_received(kind)

    state =
      state
      |> maybe_handle_slip(frame, kind)
      |> maybe_handle_heartbeat(frame, kind)
      |> maybe_handle_ws(frame, kind)
      |> maybe_handle_api(frame)
      |> capture(frame)

    {:ok, state}
  end

  def handle_in(_other, state), do: {:ok, state}

  @impl true
  def handle_info(_msg, state), do: {:ok, state}

  @impl true
  def terminate(_reason, state) do
    BoardLive.Relay.Stats.client_disconnected()
    if state.capture_fh, do: File.close(state.capture_fh)
    if state.slip_fh, do: File.close(state.slip_fh)
    Logger.info("BoardLive.Relay: extension disconnected")
    :ok
  end

  # -- decoding --

  defp decode(raw) do
    case JSON.decode(raw) do
      {:ok, %{} = decoded} -> decoded
      _ -> %{"kind" => "unparseable", "data" => String.slice(raw, 0, 2000)}
    end
  rescue
    _ -> %{"kind" => "unparseable", "data" => String.slice(raw, 0, 2000)}
  end

  # -- slip capture: prediction.price_slip.py's "the slip on screen right
  # now" contract -- fixed path, superseded on every edit, same as
  # PickemBridge._write_slip --

  defp maybe_handle_slip(state, frame, "dom_slip") do
    BoardLive.Relay.Stats.slip_received()
    write_slip(frame)

    Logger.info(
      "BoardLive.Relay: SLIP #{Map.get(frame, "n_side_tokens")} legs" <>
        multiplier_suffix(frame)
    )

    state
  end

  defp maybe_handle_slip(state, _frame, _kind), do: state

  defp multiplier_suffix(frame) do
    case Map.get(frame, "multiplier") do
      nil -> ""
      m -> ", #{m}x displayed"
    end
  end

  defp write_slip(frame) do
    dir = slip_dir()
    File.mkdir_p!(dir)
    date = Date.utc_today() |> Date.to_iso8601(:basic)
    line = JSON.encode!(frame) <> "\n"
    File.write!(Path.join(dir, "slips_#{date}.jsonl"), line, [:append, :utf8])
    # Compact, not pretty-printed like Python's json.dumps(indent=2) --
    # Elixir's built-in JSON module has no pretty-print option. Cosmetic
    # only: prediction.price_slip.py just reads valid JSON off this path,
    # it doesn't care about the whitespace.
    File.write!(Path.join(dir, "slip_latest.json"), JSON.encode!(frame))
  rescue
    e -> Logger.warning("BoardLive.Relay: failed to write slip (#{Exception.message(e)})")
  end

  # -- heartbeat: relay.js/hook.js's own liveness signal, not page traffic --

  defp maybe_handle_heartbeat(state, frame, "hook_installed") do
    BoardLive.Relay.Stats.heartbeat_received()

    if (BoardLive.Relay.Stats.stats() || %{}).heartbeats == 1 do
      Logger.info(
        "BoardLive.Relay: hook alive in the page: #{Map.get(frame, "url", "")} " <>
          "wsHooked=#{Map.get(frame, "wsHooked")}"
      )
    end

    state
  end

  defp maybe_handle_heartbeat(state, _frame, _kind), do: state

  # -- websocket deltas: the other half of how the board stays current --
  #
  # maybe_handle_api/2 below routes on frame["url"], which ws_recv frames do
  # not have -- so until 2026-09-16 every websocket push fell through to
  # capture/2 and was written to disk and otherwise ignored. That is why a
  # single open tab only ever refreshed the ONE league the page had fetched
  # /projections for, while the socket was pushing deltas for fourteen.
  #
  # See BoardLive.Relay.PushFrame for the envelope and, more importantly, for
  # what a delta does NOT contain.
  defp maybe_handle_ws(state, frame, "ws_recv") do
    case PushFrame.line_change(Map.get(frame, "data")) do
      nil ->
        state

      %{id: id, line: line, status: status} ->
        case Store.touch_board_line(board_db_path(), id, line, status) do
          n when n > 0 -> BoardLive.Relay.Stats.ws_line_applied()
          _ -> BoardLive.Relay.Stats.ws_line_unknown()
        end

        state
    end
  rescue
    # One malformed push must not kill a socket carrying tens of thousands of
    # them per session.
    e ->
      Logger.warning("BoardLive.Relay: ws delta failed (#{Exception.message(e)})")
      state
  end

  defp maybe_handle_ws(state, _frame, _kind), do: state

  # -- API frame recognition + board/account writes --
  #
  # Frame shape: {"url": "...", "data": "<the response body, as a STRING>"}
  # -- hook.js hands the body over unparsed, so every branch below does its
  # own json.loads-equivalent on frame["data"], separate from the outer
  # frame decode that already happened in handle_in/2. Never let a bad
  # body (a truncated capture, a non-JSON error page) crash the
  # connection -- same "capture first, never gate on interpreting it"
  # principle pickem_bridge.py itself follows.

  defp maybe_handle_api(state, frame) do
    url = to_string(Map.get(frame, "url") || "")

    if url != "" and Enum.any?(@api_hosts, &String.contains?(url, &1)) do
      BoardLive.Relay.Stats.api_frame_received()
      route_api_frame(url, Map.get(frame, "data"))
    end

    state
  end

  defp route_api_frame(url, body) when is_binary(body) do
    cond do
      String.contains?(url, "/projections") -> store_board(body)
      String.contains?(url, @account_url) -> store_account(body)
      String.contains?(url, @entries_url) -> store_entries(body)
      true -> maybe_store_transactions(url, body)
    end
  rescue
    e -> Logger.warning("BoardLive.Relay: API frame handling failed (#{Exception.message(e)})")
  end

  defp route_api_frame(_url, _body), do: :ok

  # The transaction endpoint has no fixed name (see BoardLive.Relay.
  # Transactions' moduledoc) -- checked LAST, after the three known
  # routes above, and against the BODY shape, not the URL alone.
  defp maybe_store_transactions(url, body) do
    case JSON.decode(body) do
      # /member_transactions' real shape: a LIST at the top level, each
      # item wrapping its own row under "data".
      {:ok, decoded} when is_list(decoded) ->
        rows = Transactions.unwrap(decoded)
        if rows != [], do: Store.record_transactions(board_db_path(), rows)

      # Any other endpoint whose `data` list looks like a ledger, by URL
      # hint or by body shape.
      {:ok, %{"data" => data}} when is_list(data) ->
        if Transactions.url_hints_transactions?(url) or Transactions.looks_like_ledger?(data) do
          Store.record_transactions(board_db_path(), data)
        end

      _ ->
        :ok
    end
  end

  defp store_board(body) do
    with {:ok, doc} <- JSON.decode(body) do
      rows = BoardProjections.rows(doc)

      if rows != [] do
        Store.upsert_board_rows(board_db_path(), rows, "live")
      end
    end
  end

  defp store_account(body) do
    with {:ok, %{"data" => %{"attributes" => attrs}}} when is_map(attrs) <- JSON.decode(body) do
      Store.record_account(board_db_path(), attrs)
    end
  end

  defp store_entries(body) do
    with {:ok, %{"data" => data}} when is_list(data) <- JSON.decode(body) do
      Store.record_entries(board_db_path(), data)
    end
  end

  # -- raw capture: every frame, big bodies stubbed out, budget-capped --

  defp capture(state, frame) do
    body = Map.get(frame, "data") || ""

    frame =
      if is_binary(body) and byte_size(body) > @capture_body_max do
        Map.merge(frame, %{"data" => "", "body_omitted_bytes" => byte_size(body)})
      else
        frame
      end

    line = JSON.encode!(frame) <> "\n"
    line_size = byte_size(line)

    cond do
      state.capture_bytes + line_size > @capture_budget ->
        unless state.capture_full do
          Logger.warning(
            "BoardLive.Relay: capture budget reached (#{div(@capture_budget, 1_048_576)}MB); " <>
              "no longer writing raw frames this run"
          )
        end

        %{state | capture_full: true}

      true ->
        fh = ensure_capture_fh(state)
        IO.write(fh, line)
        BoardLive.Relay.Stats.capture_bytes_written(line_size)
        %{state | capture_fh: fh, capture_bytes: state.capture_bytes + line_size}
    end
  rescue
    e ->
      Logger.warning("BoardLive.Relay: capture write failed (#{Exception.message(e)})")
      state
  end

  defp ensure_capture_fh(%{capture_fh: fh}) when not is_nil(fh), do: fh

  defp ensure_capture_fh(_state) do
    dir = capture_dir()
    File.mkdir_p!(dir)
    stamp = Calendar.strftime(DateTime.utc_now(), "%Y%m%d_%H%M%S")
    path = Path.join(dir, "capture_#{stamp}.jsonl")
    {:ok, fh} = File.open(path, [:append, :utf8])
    Logger.info("BoardLive.Relay: capturing raw frames -> #{path}")
    fh
  end

  @doc false
  # How many capture bytes today has already produced, across every run.
  #
  # Files are named capture_YYYYMMDD_HHMMSS.jsonl, so today's are a prefix
  # match -- no stat of the whole directory's mtimes, and no dependence on
  # mtime at all, which a backup or a copy would rewrite.
  #
  # Never raises: a missing directory, an unreadable file or a name that does
  # not parse all mean "nothing counted yet". Capture is a debugging aid, and
  # it must not be the reason the relay fails to start.
  def captured_today(dir \\ nil, today \\ nil) do
    dir = dir || capture_dir()
    today = today || Calendar.strftime(DateTime.utc_now(), "%Y%m%d")
    prefix = "capture_#{today}_"

    case File.ls(dir) do
      {:ok, names} ->
        names
        |> Enum.filter(&String.starts_with?(&1, prefix))
        |> Enum.reduce(0, fn name, acc ->
          case File.stat(Path.join(dir, name)) do
            {:ok, %{size: size}} -> acc + size
            _ -> acc
          end
        end)

      _ ->
        0
    end
  end

  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")
  defp capture_dir, do: Path.join(repo_root(), "data/pickem_capture")
  defp slip_dir, do: Path.join(repo_root(), "data/pickem_slips")
  defp board_db_path, do: Path.join(repo_root(), "data/board.db")
end
