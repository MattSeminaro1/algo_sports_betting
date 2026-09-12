defmodule BoardLive.History do
  @moduledoc """
  Query BoardLive.Archive's output -- the "data lake" itself, not another
  copy of it. Reads directly from
  data/events/date=YYYY-MM-DD/venue=board_live/matched.jsonl on demand; no
  process, no cache, no state, because a query tab has no reason to hold a
  GenServer open between requests the way a continuously-updating one does.

  Bounded the same way BoardLive.Replay and BoardLive.Board are: one day's
  file already reached 18k lines / 4.5MB within about an hour of the
  archive running, so a full day (let alone every day it's ever run) is a
  real multi-hundred-thousand-line file eventually. @max_lines_scanned caps
  how much of it gets read at all; filtering and the result limit both
  apply on top of that, not instead of it.

  BoardLive.Lake.Compactor gzips finished (non-today) partitions in place,
  replacing matched.jsonl with matched.jsonl.gz -- this module reads
  either transparently (Erlang's `:compressed` file mode is plain gzip,
  the same format the compactor writes), so a query never needs to know
  or care whether the day it's asking for has been compacted yet.
  """

  @max_lines_scanned 500_000
  @default_limit 200

  @doc "Dates (as \"YYYY-MM-DD\" strings) that have an archive file, newest first."
  def available_dates do
    root = events_root()

    if File.dir?(root) do
      root
      |> File.ls!()
      |> Enum.filter(&String.starts_with?(&1, "date="))
      |> Enum.map(&String.trim_leading(&1, "date="))
      |> Enum.filter(&(matched_path(&1) != nil))
      |> Enum.sort(:desc)
    else
      []
    end
  end

  @doc """
  Matches archived for `date` ("YYYY-MM-DD"), newest first, optionally
  filtered by `:player` (case-insensitive substring), `:market` (exact),
  or `:tier` (exact). `:limit` caps the result count (default 200) --
  applied AFTER filtering, so a narrow filter can still return its most
  recent matches even from a big day rather than being cut off by the
  scan bound first.
  """
  def query(date, opts \\ []) do
    case matched_path(date) do
      nil ->
        []

      path ->
        path
        |> read_stream()
        |> Stream.take(@max_lines_scanned)
        |> Stream.map(&safe_decode/1)
        |> Stream.filter(&is_map/1)
        |> Enum.to_list()
        |> filter_rows(opts)
        # Appended oldest-first; newest-first is what every other tab in
        # this app shows, and what "recent history" means to a viewer.
        |> Enum.reverse()
        |> Enum.take(Keyword.get(opts, :limit, @default_limit))
    end
  end

  @doc false
  # Public and pure -- filtering logic tested with fixtures, not the real
  # (and real-only-if-the-archive-happens-to-have-data-today) file.
  def filter_rows(rows, opts) do
    rows
    |> maybe_filter(opts[:player], fn row, p ->
      row_player = row["player"] || ""
      String.contains?(String.downcase(row_player), String.downcase(p))
    end)
    |> maybe_filter(opts[:market], fn row, m -> row["market"] == m end)
    |> maybe_filter(opts[:tier], fn row, t -> row["pp_tier"] == t end)
    |> maybe_filter(opts[:sport], fn row, s -> row["sport"] == s end)
  end

  defp maybe_filter(rows, nil, _fun), do: rows
  defp maybe_filter(rows, "", _fun), do: rows
  defp maybe_filter(rows, value, fun), do: Enum.filter(rows, &fun.(&1, value))

  defp safe_decode(line) do
    case JSON.decode(line) do
      {:ok, decoded} -> decoded
      _ -> nil
    end
  rescue
    _ -> nil
  end

  # Prefers the uncompressed file if (improbably) both exist -- the same
  # crash-recovery-window preference BoardLive.Lake.Compactor's own
  # `candidates/2` has, so nothing here disagrees with it about which copy
  # is authoritative. Returns nil when the date has no archive at all.
  defp matched_path(date) do
    dir = Path.join([events_root(), "date=#{date}", "venue=board_live"])
    plain = Path.join(dir, "matched.jsonl")
    gz = plain <> ".gz"

    cond do
      File.exists?(plain) -> plain
      File.exists?(gz) -> gz
      true -> nil
    end
  end

  defp read_stream(path) do
    if String.ends_with?(path, ".gz") do
      File.stream!(path, [:compressed])
    else
      File.stream!(path)
    end
  end

  defp events_root do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/events")
  end
end
