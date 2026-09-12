defmodule BoardLive.Lake.Compactor do
  @moduledoc """
  Gzips finished data/events partitions -- the Elixir equivalent of
  run/compact_events.py, extended to cover BoardLive.Archive's own
  matched.jsonl (Python's version only ever globbed events.jsonl, so it
  never touched this venue). Runs on both venues under one job now that
  the whole live/matching/archive path lives here: `date=*/venue=*/*.jsonl`.

  Same safety order as the Python original: write the .gz, verify it
  byte-for-byte (as decompressed content, via BoardLive.Lake.Compactor
  hashing both sides) against the original, and only then delete the
  source. A partition still being written to is protected two ways: by
  @min_idle_seconds (mtime must be old enough) and by keep_days (today's
  UTC partition is never even a candidate). Killed mid-job leaves a
  verified .gz sitting next to its still-uncompressed original -- the next
  run's "resumed" branch below finishes it rather than redoing the work,
  exactly like the Python version.

  Elixir's `:compressed` file mode reads/writes plain gzip (the same
  format `gzip.open` produces in Python and DuckDB reads natively), so a
  compacted partition here is transparently readable by
  BoardLive.History, Python's shared.eventlog, and DuckDB alike -- nothing
  downstream needs to know which state a partition is in.
  """
  use GenServer
  require Logger

  @interval_ms 3_600_000
  @min_idle_seconds 3600
  @default_keep_days 1

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{last: nil}, name: __MODULE__)

  @doc """
  The result of the most recent compaction pass -- nil before the first
  one, and also when this GenServer isn't running at all (the normal
  `mix test` state, same reasoning as BoardLive.Lake.Monitor.stats/0).
  """
  def stats do
    case Process.whereis(__MODULE__) do
      nil -> nil
      _pid -> GenServer.call(__MODULE__, :stats)
    end
  end

  @doc """
  Runs a pass immediately (used by the Control tab's "Compact now"
  button). Returns nil rather than crashing if the GenServer isn't
  running.
  """
  def run_now do
    case Process.whereis(__MODULE__) do
      nil -> nil
      _pid -> GenServer.call(__MODULE__, :run_now, 120_000)
    end
  end

  @impl true
  def init(state) do
    schedule()
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state), do: {:reply, state.last, state}

  def handle_call(:run_now, _from, state) do
    result = run(root: repo_root())
    log_result(result)
    {:reply, result, %{state | last: result}}
  end

  @impl true
  def handle_info(:tick, state) do
    schedule()
    result = run(root: repo_root())
    log_result(result)
    {:noreply, %{state | last: result}}
  end

  defp schedule, do: Process.send_after(self(), :tick, @interval_ms)
  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")

  defp log_result(%{partitions: 0, failed: 0}), do: :ok

  defp log_result(%{partitions: p, failed: f, saved: saved}) do
    Logger.info(
      "BoardLive.Lake.Compactor: compacted #{p} partition(s), #{f} failed, saved #{saved} bytes"
    )
  end

  # -- pure-ish (does real I/O, but no scheduling/state) -- tested directly --

  @doc false
  def run(opts \\ []) do
    root = Keyword.get(opts, :root, ".")
    keep_days = Keyword.get(opts, :keep_days, @default_keep_days)
    dry_run = Keyword.get(opts, :dry_run, false)
    now = Keyword.get(opts, :now, System.os_time(:second))

    results =
      root
      |> candidates(keep_days: keep_days, now: now)
      |> Enum.map(&compress(&1, dry_run: dry_run))

    before = results |> Enum.map(& &1.before) |> Enum.sum()
    aft = results |> Enum.map(& &1.after) |> Enum.sum()
    ok = Enum.count(results, & &1.ok)

    %{
      partitions: ok,
      failed: length(results) - ok,
      before: before,
      after: aft,
      saved: before - aft,
      results: results,
      at: DateTime.utc_now()
    }
  end

  @doc false
  def candidates(root, opts \\ []) do
    keep_days = Keyword.get(opts, :keep_days, @default_keep_days)
    now = Keyword.get(opts, :now, System.os_time(:second))
    cutoff = Date.utc_today() |> Date.add(-(max(keep_days, 1) - 1))
    # Path.wildcard needs forward-slash paths -- System.tmp_dir!/0 (and
    # some Windows env vars generally) mix backslashes into an otherwise
    # forward-slash path, which silently makes the glob match nothing.
    # Path.expand/1 normalizes that.
    events_root = Path.join(Path.expand(root), "data/events")

    if File.dir?(events_root) do
      events_root
      |> Path.join("date=*/venue=*/*.jsonl")
      |> Path.wildcard()
      |> Enum.filter(&eligible?(&1, cutoff, now))
      |> Enum.sort()
    else
      []
    end
  end

  defp eligible?(path, cutoff, now) do
    with [_, day_str] <- Regex.run(~r{date=([0-9-]+)}, path),
         {:ok, day} <- Date.from_iso8601(day_str),
         true <- Date.compare(day, cutoff) == :lt,
         %File.Stat{mtime: mtime} <- File.stat!(path, time: :posix),
         true <- now - mtime >= @min_idle_seconds do
      true
    else
      _ -> false
    end
  end

  @doc false
  def compress(path, opts \\ []) do
    dry_run = Keyword.get(opts, :dry_run, false)
    before = File.stat!(path).size
    gz = path <> ".gz"
    res = %{path: path, before: before, after: 0, ok: false, note: ""}

    cond do
      dry_run ->
        %{res | ok: true, note: "dry-run"}

      File.exists?(gz) ->
        if same_contents?(path, gz) do
          drop(path, %{res | after: File.stat!(gz).size, ok: true, note: "resumed"})
        else
          %{res | note: "existing .gz does not match; left both in place"}
        end

      true ->
        write_and_verify(path, gz, res)
    end
  rescue
    e -> %{path: path, before: 0, after: 0, ok: false, note: Exception.message(e)}
  end

  defp write_and_verify(path, gz, res) do
    tmp = gz <> ".tmp"

    try do
      write_gz(path, tmp)

      if same_contents?(path, tmp) do
        File.rename!(tmp, gz)
        drop(path, %{res | after: File.stat!(gz).size, ok: true})
      else
        File.rm(tmp)
        %{res | note: "verify FAILED; original untouched"}
      end
    rescue
      e ->
        File.rm(tmp)
        %{res | note: Exception.message(e)}
    end
  end

  defp write_gz(path, tmp) do
    {:ok, out} = File.open(tmp, [:write, :compressed])

    try do
      path |> File.stream!() |> Enum.each(&IO.binwrite(out, &1))
    after
      File.close(out)
    end
  end

  defp same_contents?(plain_path, gz_path) do
    sha256(plain_path, compressed: false) == sha256(gz_path, compressed: true)
  end

  defp sha256(path, opts) do
    modes = if Keyword.get(opts, :compressed), do: [:compressed], else: []

    path
    |> File.stream!(1_048_576, modes)
    |> Enum.reduce(:crypto.hash_init(:sha256), &:crypto.hash_update(&2, &1))
    |> :crypto.hash_final()
  end

  defp drop(path, res) do
    case File.rm(path) do
      :ok ->
        res

      {:error, reason} ->
        # Windows: something still has the file open. The .gz is verified,
        # so nothing is lost -- next run's `candidates/2` won't offer this
        # path again if it's compressed (it globs *.jsonl only), so this
        # count as a permanent "leaked" original unless something deletes
        # it -- reported, not silently dropped.
        Logger.warning(
          "BoardLive.Lake.Compactor: gz written and verified for #{path}, " <>
            "original still locked (#{inspect(reason)})"
        )

        %{res | after: res.after + res.before, note: "gz written, original still locked"}
    end
  end
end
