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
  path prediction.price_slip.py reads), and the same kind/heartbeat
  counters BoardLive.Relay.Stats exposes to the Control tab.

  NOT ported here (see the moduledoc on BoardLive.Relay for the honest
  reason): board upserts into board.db (needs shared/identity.py's
  player/game resolver, 825 lines, a project of its own) and account/
  entry/transaction capture (needs shared/accountstore.py, 1293 lines).
  Both endpoints are still recognized and counted (api_frames), just not
  parsed or written anywhere yet -- board.db and the account tables stay
  exclusively Python's to write until that follow-on work exists.
  """
  @behaviour WebSock

  require Logger

  @api_hosts ~w(api.prizepicks.com api.prizepicks.net prizepicks.com/api)
  @capture_body_max 256 * 1024
  @capture_budget 64 * 1024 * 1024

  @impl true
  def init(_opts) do
    BoardLive.Relay.Stats.client_connected()
    Logger.info("BoardLive.Relay: extension connected")
    {:ok, %{capture_fh: nil, capture_bytes: 0, capture_full: false, slip_fh: nil}}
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

  # -- API frame recognition (board/account) -- counted, not yet parsed;
  # see the moduledoc for why board.db and account writes stay Python --

  defp maybe_handle_api(state, frame) do
    url = to_string(Map.get(frame, "url") || "")

    if url != "" and Enum.any?(@api_hosts, &String.contains?(url, &1)) do
      BoardLive.Relay.Stats.api_frame_received()
    end

    state
  end

  # -- raw capture: every frame, big bodies stubbed out, budget-capped --

  defp capture(state, frame) do
    body = Map.get(frame, "data") || ""

    {frame, truncated_note} =
      if is_binary(body) and byte_size(body) > @capture_body_max do
        {Map.merge(frame, %{"data" => "", "body_omitted_bytes" => byte_size(body)}), true}
      else
        {frame, false}
      end

    _ = truncated_note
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

  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")
  defp capture_dir, do: Path.join(repo_root(), "data/pickem_capture")
  defp slip_dir, do: Path.join(repo_root(), "data/pickem_slips")
end
