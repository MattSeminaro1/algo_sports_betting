defmodule BoardLive.Lake.Purge do
  @moduledoc """
  Manual, explicit deletion of old data/events partitions -- the
  "ability to purge data if needed" the lake needs alongside compaction
  and monitoring. Deliberately NOT scheduled: unlike
  BoardLive.Lake.Compactor (safe, reversible-in-spirit since nothing is
  lost) this is real, permanent deletion of history, so it only ever runs
  when a human clicks the Control tab's Purge button (which itself asks
  for confirmation via a `data-confirm` prompt before the click event is
  even sent).

  Whole `date=YYYY-MM-DD` directories are removed -- both venues, raw and
  compressed alike -- rather than picking through individual files, since
  a partial day is not a meaningfully smaller unit of "history" than a
  whole one once you're deleting it.
  """
  require Logger

  @doc """
  `date=...` directories under data/events strictly older than
  `older_than_days` (UTC), oldest first.
  """
  def candidates(root, older_than_days) do
    # Path.expand/1 normalizes to forward slashes -- dir_size/1 below uses
    # Path.wildcard, which (like BoardLive.Lake.Compactor's) needs that.
    events_root = Path.join(Path.expand(root), "data/events")
    cutoff = Date.utc_today() |> Date.add(-older_than_days)

    if File.dir?(events_root) do
      events_root
      |> File.ls!()
      |> Enum.filter(&partition_older_than?(&1, cutoff))
      |> Enum.sort()
      |> Enum.map(&Path.join(events_root, &1))
    else
      []
    end
  end

  defp partition_older_than?("date=" <> day_str, cutoff) do
    case Date.from_iso8601(day_str) do
      {:ok, day} -> Date.compare(day, cutoff) == :lt
      _ -> false
    end
  end

  defp partition_older_than?(_, _cutoff), do: false

  @doc """
  Deletes every partition returned by `candidates/2`. Returns
  `%{deleted_dirs: n, freed_bytes: n, dirs: [...]}`. Real, permanent,
  irreversible -- call only from a confirmed user action.
  """
  def purge!(root, older_than_days) do
    dirs = candidates(root, older_than_days)
    freed = dirs |> Enum.map(&dir_size/1) |> Enum.sum()
    Enum.each(dirs, &File.rm_rf!/1)

    if dirs != [] do
      Logger.warning(
        "BoardLive.Lake.Purge: deleted #{length(dirs)} partition(s) older than " <>
          "#{older_than_days}d, freed #{freed} bytes: #{inspect(dirs)}"
      )
    end

    %{deleted_dirs: length(dirs), freed_bytes: freed, dirs: dirs}
  end

  defp dir_size(dir) do
    dir
    |> Path.join("**")
    |> Path.wildcard(match_dot: true)
    |> Enum.filter(&File.regular?/1)
    |> Enum.map(fn f -> File.stat!(f).size end)
    |> Enum.sum()
  end
end
