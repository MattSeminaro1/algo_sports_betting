defmodule BoardLive.Lake.Monitor do
  @moduledoc """
  Observability for the data lake's size -- so "does not get too big" is
  something the Control tab can actually show, not just a hope. Scans
  data/events every @interval_ms, counts bytes/files split by
  raw (.jsonl) vs compressed (.jsonl.gz, from BoardLive.Lake.Compactor),
  and flags `over_warn?` against a configurable byte threshold
  (:board_live, :lake_warn_bytes -- defaults to 5 GB) so a real problem
  shows up as a red flag in the UI well before disk actually fills.

  Read-only: this module never deletes anything. BoardLive.Lake.Purge is
  the (manual, confirmed) delete path.

  Not entirely passive, though: when a scan finds the lake over_warn?, it
  casts BoardLive.Lake.Compactor.run_now_async/0 -- a size-driven backstop
  on top of Compactor's own fixed hourly schedule, so crossing the
  threshold doesn't sit there for up to an hour before anything reacts.
  A cast, not a call: this GenServer's own 5-minute loop never blocks on
  however long that compaction pass takes.
  """
  use GenServer

  @interval_ms 300_000
  @default_warn_bytes 5_000_000_000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{last: nil}, name: __MODULE__)

  @doc """
  The most recent scan result -- nil before the first scan completes, and
  also (same as BoardLive.ParlaySupervisor.enabled?/1's reasoning) when
  this GenServer isn't running at all, which is the normal state under
  `mix test` (:start_archive is false there) rather than an error.
  """
  def stats do
    case Process.whereis(__MODULE__) do
      nil -> nil
      _pid -> GenServer.call(__MODULE__, :stats)
    end
  end

  @impl true
  def init(state) do
    send(self(), :tick)
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state), do: {:reply, state.last, state}

  @impl true
  def handle_info(:tick, state) do
    Process.send_after(self(), :tick, @interval_ms)
    result = scan(Application.get_env(:board_live, :repo_root, "."))
    if result.over_warn?, do: BoardLive.Lake.Compactor.run_now_async()
    {:noreply, %{state | last: result}}
  end

  @doc false
  # Public and pure (aside from reading the real filesystem) so it's
  # testable against a fixture directory tree without a running GenServer.
  def scan(root) do
    # Path.wildcard needs forward-slash paths -- see the same comment in
    # BoardLive.Lake.Compactor.candidates/2.
    events_root = Path.join(Path.expand(root), "data/events")
    warn_bytes = Application.get_env(:board_live, :lake_warn_bytes, @default_warn_bytes)

    files =
      if File.dir?(events_root) do
        Path.wildcard(Path.join(events_root, "date=*/venue=*/*.jsonl*"))
      else
        []
      end

    {raw, compressed} = Enum.split_with(files, &(not String.ends_with?(&1, ".gz")))
    total_bytes = files |> Enum.map(&file_size/1) |> Enum.sum()

    dates =
      files |> Enum.map(&extract_date/1) |> Enum.reject(&is_nil/1) |> Enum.uniq() |> Enum.sort()

    %{
      total_bytes: total_bytes,
      raw_files: length(raw),
      compressed_files: length(compressed),
      days: length(dates),
      oldest_date: List.first(dates),
      newest_date: List.last(dates),
      warn_bytes: warn_bytes,
      over_warn?: total_bytes > warn_bytes,
      at: DateTime.utc_now()
    }
  end

  defp file_size(path) do
    case File.stat(path) do
      {:ok, %File.Stat{size: size}} -> size
      _ -> 0
    end
  end

  defp extract_date(path) do
    case Regex.run(~r{date=([0-9-]+)}, path) do
      [_, d] -> d
      _ -> nil
    end
  end
end
