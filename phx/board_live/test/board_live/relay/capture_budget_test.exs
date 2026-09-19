defmodule BoardLive.Relay.CaptureBudgetTest do
  @moduledoc """
  The raw-frame capture budget must bound the DAY, not the run.

  It was counted in GenServer state alone, so it reset to zero on every
  restart. A restart loop multiplied it without limit -- 595 capture files on
  2026-09-17, 370 on 09-18, 1.37 GB in total, of frames nothing reads
  programmatically. The whole time, every log line said the budget was being
  enforced, because per-run it was. That is the worst shape for a limit to
  fail in: loudly correct and quietly unbounded.

  captured_today/2 seeds the tally from what is already on disk. It takes its
  directory and date as arguments precisely so this can be driven with real
  files in a tmp dir rather than mocked.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Relay.Handler

  @today "20260919"

  defp write(dir, name, bytes) do
    File.write!(Path.join(dir, name), String.duplicate("x", bytes))
  end

  setup do
    dir = Path.join(System.tmp_dir!(), "capture_test_#{System.unique_integer([:positive])}")
    File.mkdir_p!(dir)
    on_exit(fn -> File.rm_rf(dir) end)
    {:ok, dir: dir}
  end

  test "an empty directory has consumed nothing", %{dir: dir} do
    assert Handler.captured_today(dir, @today) == 0
  end

  test "a missing directory is zero, not a crash" do
    assert Handler.captured_today("/no/such/dir/anywhere", @today) == 0
  end

  # THE BUG. Three runs today, each under the per-run budget, together far
  # over it. Counted per run they all pass; counted per day they do not.
  test "every run today is counted, not just the current one", %{dir: dir} do
    write(dir, "capture_#{@today}_090000.jsonl", 1_000)
    write(dir, "capture_#{@today}_100000.jsonl", 2_000)
    write(dir, "capture_#{@today}_110000.jsonl", 3_000)

    assert Handler.captured_today(dir, @today) == 6_000
  end

  test "yesterday's files do not count against today", %{dir: dir} do
    write(dir, "capture_20260918_235900.jsonl", 9_000)
    write(dir, "capture_#{@today}_000100.jsonl", 1_000)

    assert Handler.captured_today(dir, @today) == 1_000
  end

  # Matched on the NAME, not mtime: a backup, a copy or a sync rewrites mtime
  # and would silently re-admit an old day's bytes into today's budget.
  test "an unrelated file in the directory is ignored", %{dir: dir} do
    write(dir, "capture_#{@today}_090000.jsonl", 1_000)
    write(dir, "README.txt", 5_000)
    write(dir, "capture_bogus_name.jsonl", 5_000)

    assert Handler.captured_today(dir, @today) == 1_000
  end
end
