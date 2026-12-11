defmodule BoardLive.Lake.MonitorTest do
  @moduledoc """
  Tests `scan/1` (pure aside from real filesystem reads) against a scratch
  directory tree. The GenServer wrapper just calls this on a timer --
  nothing to test there beyond what `scan/1` already covers.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Lake.Monitor

  setup do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_monitor_test_#{System.unique_integer([:positive])}"
      )

    original_warn = Application.get_env(:board_live, :lake_warn_bytes)

    on_exit(fn ->
      File.rm_rf!(tmp)
      Application.put_env(:board_live, :lake_warn_bytes, original_warn)
    end)

    %{tmp: tmp}
  end

  test "no data/events directory at all: zeros, not an error", %{tmp: tmp} do
    result = Monitor.scan(tmp)
    assert result.total_bytes == 0
    assert result.raw_files == 0
    assert result.compressed_files == 0
    assert result.days == 0
    assert result.oldest_date == nil
    assert result.newest_date == nil
    refute result.over_warn?
  end

  test "counts raw vs compressed files and total bytes across days", %{tmp: tmp} do
    write(tmp, "2026-01-01", "board_live", "matched.jsonl", "12345")
    write(tmp, "2026-01-02", "board_live", "matched.jsonl.gz", "67")
    write(tmp, "2026-01-02", "parlayapi", "events.jsonl", "890")

    result = Monitor.scan(tmp)
    assert result.raw_files == 2
    assert result.compressed_files == 1
    assert result.total_bytes == 5 + 2 + 3
    assert result.days == 2
    assert result.oldest_date == "2026-01-01"
    assert result.newest_date == "2026-01-02"
  end

  test "over_warn? flips once total size passes the configured threshold", %{tmp: tmp} do
    write(tmp, "2026-01-01", "board_live", "matched.jsonl", String.duplicate("x", 100))
    Application.put_env(:board_live, :lake_warn_bytes, 1000)
    refute Monitor.scan(tmp).over_warn?

    Application.put_env(:board_live, :lake_warn_bytes, 10)
    assert Monitor.scan(tmp).over_warn?
  end

  defp write(tmp, date, venue, file, content) do
    dir = Path.join([tmp, "data/events", "date=#{date}", "venue=#{venue}"])
    File.mkdir_p!(dir)
    File.write!(Path.join(dir, file), content)
  end
end
