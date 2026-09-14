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

  Three ways a compaction pass gets triggered, on top of the manual
  "Compact now" button:

    * a short @initial_delay_ms after boot, not the full @interval_ms --
      a server that's been up 5 minutes shouldn't have to wait most of an
      hour before its first pass, especially right after a restart where
      yesterday's partitions are already idle and eligible immediately.
    * BoardLive.Lake.Monitor casts `run_now_async/0` the moment a scan
      finds the lake over its configured size warning -- a size-driven
      backstop on top of the fixed hourly schedule, so growth past the
      threshold doesn't sit there for up to an hour before the next
      scheduled pass even looks at it.

  **Found live, the hard way:** the actual work (candidates/2, compress/2
  -- real gzip + sha256 over however many gigabytes are eligible) used to
  run straight inside this GenServer's own handle_info/handle_cast. The
  first real backlog it ever hit was a 7.6 GB leftover events.jsonl from
  the retired algo-stream collector, and for the several minutes that took
  to compress, EVERY `stats/0` call -- including the one
  BoardLiveWeb.DashboardLive.mount/3 makes on every single page load --
  blocked until it finished, so the whole dashboard 500'd for anyone
  loading it. Fixed by moving the actual run onto its own unlinked
  `Task.start/1`, reporting back via a plain message
  (`{:compaction_result, result}`) -- this GenServer's mailbox, and so
  every `stats/0` caller, now stays responsive for the entire duration of
  even a multi-minute pass. `running?` in state guards against two passes
  racing each other's identical .gz.tmp path if a size-triggered cast
  lands while the hourly timer's own pass (or another cast) is still out.
  """
  use GenServer
  require Logger

  @interval_ms 3_600_000
  @initial_delay_ms 60_000
  @min_idle_seconds 3600
  @default_keep_days 1

  def start_link(_opts),
    do: GenServer.start_link(__MODULE__, %{last: nil, running?: false}, name: __MODULE__)

  @doc """
  The result of the most recent completed compaction pass -- nil before
  the first one finishes, and also when this GenServer isn't running at
  all (the normal `mix test` state, same reasoning as
  BoardLive.Lake.Monitor.stats/0). Never blocks on a pass that's
  currently running -- see the moduledoc.
  """
  def stats do
    case Process.whereis(__MODULE__) do
      nil -> nil
      _pid -> GenServer.call(__MODULE__, :stats)
    end
  end

  @doc """
  Triggers a pass (used by the Control tab's "Compact now" button, and by
  BoardLive.Lake.Monitor when a scan is over_warn?). Returns immediately
  either way -- the actual work happens off-process (see the moduledoc);
  poll `stats/0` for the result once it's done. A no-op when the
  GenServer isn't running, or when a pass is already in flight.
  """
  def run_now_async do
    case Process.whereis(__MODULE__) do
      nil -> :ok
      _pid -> GenServer.cast(__MODULE__, :run_now)
    end
  end

  @impl true
  def init(state) do
    Process.send_after(self(), :tick, @initial_delay_ms)
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state), do: {:reply, state.last, state}

  @impl true
  def handle_cast(:run_now, state), do: {:noreply, start_async_run(state)}

  @impl true
  def handle_info(:tick, state) do
    schedule()
    {:noreply, start_async_run(state)}
  end

  def handle_info({:compaction_result, result}, state) do
    log_result(result)
    {:noreply, %{state | last: result, running?: false}}
  end

  # Already running: drop this trigger rather than starting a second Task
  # against the same repo_root -- two concurrent passes could both pick
  # the same eligible file and race each other writing the same .gz.tmp
  # path (compress/2 has no cross-process lock of its own; this state
  # flag IS the lock).
  defp start_async_run(%{running?: true} = state), do: state

  defp start_async_run(state) do
    parent = self()
    root = repo_root()

    Task.start(fn ->
      # A bare Task.start/1 is unlinked and unsupervised -- an uncaught
      # exception here would otherwise die silently with no visible
      # symptom beyond `running?` getting stuck true forever. compress/2
      # already rescues per-file; this is the outer belt-and-braces so a
      # completion message (success or failure) always comes back.
      result =
        try do
          run(root: root)
        rescue
          e ->
            Logger.error("BoardLive.Lake.Compactor: pass crashed: #{Exception.message(e)}")

            %{
              partitions: 0,
              failed: 1,
              before: 0,
              after: 0,
              saved: 0,
              results: [],
              at: DateTime.utc_now()
            }
        end

      send(parent, {:compaction_result, result})
    end)

    %{state | running?: true}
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

    root
    |> candidates(keep_days: keep_days, now: now)
    |> Enum.map(&compress(&1, dry_run: dry_run))
    |> aggregate()
  end

  @doc false
  # Split out so the "a failure must not look like a saving" fix is
  # directly testable against a hand-built results list, rather than
  # needing to force a real compress/2 failure (mid-write file changes,
  # permission errors, a genuinely corrupt disk) through the full pipeline
  # just to prove an arithmetic rule.
  def aggregate(results) do
    # Only successful results count toward before/after/saved -- a failed
    # compress/2 still carries the real source size in :before (useful for
    # its own log line), but summing that into the run-wide total made a
    # FAILURE look like it "saved" its full file size (before=size,
    # after=0, so before-after=size): found live, a repeatedly-failing
    # 476MB partition was logging "saved 476878923 bytes" on the very
    # passes that saved nothing at all.
    succeeded = Enum.filter(results, & &1.ok)
    before = succeeded |> Enum.map(& &1.before) |> Enum.sum()
    aft = succeeded |> Enum.map(& &1.after) |> Enum.sum()

    %{
      partitions: length(succeeded),
      failed: length(results) - length(succeeded),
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

      File.exists?(gz) and same_contents?(path, gz) ->
        drop(path, %{res | after: File.stat!(gz).size, ok: true, note: "resumed"})

      true ->
        # Either no .gz yet, or a mismatched one -- found live: a mismatch
        # used to be a permanent dead end ("left both in place", logged
        # identically every single hourly pass forever with no path back
        # except manually deleting the .gz by hand). The ORIGINAL source
        # is still intact either way (nothing here ever deletes it before
        # a fresh verified .gz exists), so a mismatched .gz is always safe
        # to just regenerate from it -- whatever produced the bad copy
        # (a crash mid-write, two processes racing the same .tmp path, a
        # disk hiccup) doesn't matter; the source of truth never moved.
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
