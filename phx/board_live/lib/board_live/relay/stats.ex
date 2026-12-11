defmodule BoardLive.Relay.Stats do
  @moduledoc """
  Aggregate counters across every BoardLive.Relay.Handler connection --
  the Elixir equivalent of prediction.pickem_bridge.PickemBridge's own
  instance attributes (frames, api_frames, slips, heartbeats, clients),
  centralized here rather than per-connection because a WebSock handler
  process is ephemeral (one per tab, gone on disconnect) while the
  Control tab needs a running total that survives any single connection
  coming and going -- the same reason BoardLive.Archive holds its own
  `written` counter instead of trusting whatever process last wrote.
  """
  use GenServer

  @doc false
  def start_link(_opts), do: GenServer.start_link(__MODULE__, initial(), name: __MODULE__)

  defp initial do
    %{
      clients: 0,
      frames: 0,
      api_frames: 0,
      slips: 0,
      heartbeats: 0,
      # Websocket line deltas: applied vs dropped-as-unknown. Both are kept
      # because their RATIO is the interesting number -- a delta for an id the
      # catalogue has never seen is normal (the stream pushes projections
      # created since the last scrape), and that miss rate is the actual
      # ceiling on how fresh the stream alone can keep the board.
      ws_lines_applied: 0,
      ws_lines_unknown: 0,
      capture_bytes: 0,
      by_kind: %{}
    }
  end

  @doc "Current aggregate counters -- nil if this GenServer isn't running (mix test)."
  def stats do
    case Process.whereis(__MODULE__) do
      nil -> nil
      _pid -> GenServer.call(__MODULE__, :stats)
    end
  end

  @doc false
  def client_connected, do: bump(:client_connected)
  @doc false
  def client_disconnected, do: bump(:client_disconnected)
  @doc false
  def frame_received(kind), do: bump({:frame, kind})
  @doc false
  def api_frame_received, do: bump(:api_frame)
  @doc false
  def slip_received, do: bump(:slip)
  @doc false
  def heartbeat_received, do: bump(:heartbeat)
  @doc false
  def ws_line_applied, do: bump(:ws_line_applied)
  @doc false
  def ws_line_unknown, do: bump(:ws_line_unknown)
  @doc false
  def capture_bytes_written(n), do: bump({:capture_bytes, n})

  defp bump(event) do
    case Process.whereis(__MODULE__) do
      nil -> :ok
      _pid -> GenServer.cast(__MODULE__, {:bump, event})
    end
  end

  @impl true
  def init(state), do: {:ok, state}

  @impl true
  def handle_call(:stats, _from, state), do: {:reply, state, state}

  @impl true
  def handle_cast({:bump, :client_connected}, state) do
    {:noreply, %{state | clients: state.clients + 1}}
  end

  def handle_cast({:bump, :client_disconnected}, state) do
    {:noreply, %{state | clients: max(state.clients - 1, 0)}}
  end

  def handle_cast({:bump, {:frame, kind}}, state) do
    {:noreply,
     %{state | frames: state.frames + 1, by_kind: Map.update(state.by_kind, kind, 1, &(&1 + 1))}}
  end

  def handle_cast({:bump, :api_frame}, state),
    do: {:noreply, %{state | api_frames: state.api_frames + 1}}

  def handle_cast({:bump, :slip}, state), do: {:noreply, %{state | slips: state.slips + 1}}

  def handle_cast({:bump, :heartbeat}, state),
    do: {:noreply, %{state | heartbeats: state.heartbeats + 1}}

  def handle_cast({:bump, :ws_line_applied}, state),
    do: {:noreply, %{state | ws_lines_applied: state.ws_lines_applied + 1}}

  def handle_cast({:bump, :ws_line_unknown}, state),
    do: {:noreply, %{state | ws_lines_unknown: state.ws_lines_unknown + 1}}

  def handle_cast({:bump, {:capture_bytes, n}}, state) do
    {:noreply, %{state | capture_bytes: state.capture_bytes + n}}
  end
end
