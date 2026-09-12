defmodule BoardLive.Archive do
  @moduledoc """
  The missing "archived data lake" step from the original design (In-memory
  match -> archived data lake -> ml and insights for jobs (python)). Until
  now every match existed only as a PubSub broadcast and a bounded in-memory
  list in the LiveView -- nothing durable, gone the moment the process
  restarted or the list rolled past @max_rows.

  Appends every match to a JSONL file, one per UTC day, under
  data/events/date=YYYY-MM-DD/venue=board_live/matched.jsonl -- mirroring
  run/stream.py's own event-log directory convention exactly
  (date=.../venue=.../*.jsonl) so this lands somewhere Python's existing
  tooling already knows how to find, rather than inventing a second
  location or format for what is, at bottom, the same kind of thing:
  a durable, append-only record of what was seen and when.

  Deliberately minimal: no rotation beyond the daily directory, no
  compaction, no schema versioning, a plain File.write per match rather
  than a buffered handle. Extend it when there's a real consumer (a
  backtest that wants this data, a Python job reading it) with real
  requirements, not speculatively.
  """
  use GenServer
  require Logger

  @topic "board:matched"

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{written: 0}, name: __MODULE__)

  @doc "Cumulative rows written this run -- for the control panel."
  def stats, do: GenServer.call(__MODULE__, :stats)

  @impl true
  def init(state) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, @topic)
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state), do: {:reply, state, state}

  @impl true
  def handle_info({:matched, matched}, state) do
    case append(matched) do
      :ok -> {:noreply, %{state | written: state.written + 1}}
      :error -> {:noreply, state}
    end
  end

  defp append(matched) do
    path = path_for_today()
    File.mkdir_p!(Path.dirname(path))
    line = matched |> to_jsonable() |> JSON.encode!()
    File.write(path, line <> "\n", [:append, :utf8])
  rescue
    e ->
      Logger.warning("BoardLive.Archive: failed to write (#{Exception.message(e)})")
      :error
  else
    :ok ->
      :ok

    {:error, reason} ->
      Logger.warning("BoardLive.Archive: write failed: #{inspect(reason)}")
      :error
  end

  @doc false
  # Public and pure: what actually goes on disk, separated from the file
  # I/O around it so the shape is testable without a filesystem.
  #
  # DateTime doesn't have a built-in JSON encoding via the `JSON` module (it
  # would try to encode the struct's raw fields, not a string) -- ISO8601 is
  # what every other file under data/events already uses, so this matches
  # that rather than inventing a second timestamp convention.
  def to_jsonable(matched) do
    Map.update!(matched, :at, &DateTime.to_iso8601/1)
  end

  defp path_for_today do
    root = Application.get_env(:board_live, :repo_root, ".")
    date = Date.utc_today() |> Date.to_iso8601()
    Path.join([root, "data/events", "date=#{date}", "venue=board_live", "matched.jsonl"])
  end
end
