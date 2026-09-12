defmodule BoardLive.Lake.CompactorTest do
  @moduledoc """
  Tests the pure(ish) `candidates/2`, `compress/2`, `run/1` against a
  scratch directory tree -- never the project's real data/events. The
  GenServer wrapper (scheduling) isn't tested directly; there's nothing
  interesting in it that isn't already covered by BoardLive.ArchiveTest's
  GenServer pattern, and its actual work is these three functions.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Lake.Compactor

  setup do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_compactor_test_#{System.unique_integer([:positive])}"
      )

    on_exit(fn -> File.rm_rf!(tmp) end)
    %{tmp: tmp}
  end

  describe "candidates/2" do
    test "an old, idle partition is eligible", %{tmp: tmp} do
      write_partition(tmp, "2020-01-01", "board_live", ["a", "b"], age_s: 999_999)
      assert [path] = Compactor.candidates(tmp, keep_days: 1)
      assert String.ends_with?(path, "matched.jsonl")
    end

    test "today's UTC partition is never a candidate regardless of mtime", %{tmp: tmp} do
      today = Date.utc_today() |> Date.to_iso8601()
      write_partition(tmp, today, "board_live", ["a"], age_s: 999_999)
      assert Compactor.candidates(tmp, keep_days: 1) == []
    end

    test "a recently-written old-dated partition is not eligible yet (still idling)", %{tmp: tmp} do
      write_partition(tmp, "2020-01-01", "board_live", ["a"], age_s: 5)
      assert Compactor.candidates(tmp, keep_days: 1) == []
    end

    test "already-compressed partitions are never re-offered", %{tmp: tmp} do
      write_partition(tmp, "2020-01-01", "board_live", ["a"], age_s: 999_999)
      [path] = Compactor.candidates(tmp, keep_days: 1)
      Compactor.compress(path)
      assert Compactor.candidates(tmp, keep_days: 1) == []
    end

    test "keep_days extends how many recent UTC days are left alone", %{tmp: tmp} do
      yesterday = Date.utc_today() |> Date.add(-1) |> Date.to_iso8601()
      write_partition(tmp, yesterday, "board_live", ["a"], age_s: 999_999)
      assert Compactor.candidates(tmp, keep_days: 2) == []
      assert length(Compactor.candidates(tmp, keep_days: 1)) == 1
    end

    test "covers both venue=board_live and venue=parlayapi partitions", %{tmp: tmp} do
      write_partition(tmp, "2020-01-01", "board_live", ["a"],
        age_s: 999_999,
        file: "matched.jsonl"
      )

      write_partition(tmp, "2020-01-01", "parlayapi", ["a"], age_s: 999_999, file: "events.jsonl")
      assert length(Compactor.candidates(tmp, keep_days: 1)) == 2
    end
  end

  describe "compress/2" do
    test "replaces the original with a verified .gz containing the same lines", %{tmp: tmp} do
      path = write_partition(tmp, "2020-01-01", "board_live", ["one", "two", "three"], age_s: 0)
      result = Compactor.compress(path)

      assert result.ok
      refute File.exists?(path)
      assert File.exists?(path <> ".gz")

      assert File.stream!(path <> ".gz", [:compressed]) |> Enum.to_list() ==
               ["one\n", "two\n", "three\n"]
    end

    test "a real (repetitive, multi-line) partition actually shrinks", %{tmp: tmp} do
      lines = List.duplicate("the quick brown fox jumps over the lazy dog", 500)
      path = write_partition(tmp, "2020-01-01", "board_live", lines, age_s: 0)
      result = Compactor.compress(path)

      assert result.ok
      assert result.before > result.after
    end

    test "dry_run: true changes nothing on disk", %{tmp: tmp} do
      path = write_partition(tmp, "2020-01-01", "board_live", ["a"], age_s: 0)
      result = Compactor.compress(path, dry_run: true)

      assert result.ok
      assert result.note == "dry-run"
      assert File.exists?(path)
      refute File.exists?(path <> ".gz")
    end

    test "resumes cleanly when a verified .gz already exists (crash right before delete)", %{
      tmp: tmp
    } do
      path = write_partition(tmp, "2020-01-01", "board_live", ["a", "b"], age_s: 0)
      Compactor.compress(path)
      # Simulate the crash-recovery state: .gz verified and present, original
      # somehow still there too (as if delete never ran).
      restored = write_partition(tmp, "2020-01-01", "board_live", ["a", "b"], age_s: 0)
      result = Compactor.compress(restored)

      assert result.ok
      assert result.note == "resumed"
      refute File.exists?(path)
    end

    test "a mismatched pre-existing .gz is left alone, original untouched", %{tmp: tmp} do
      path = write_partition(tmp, "2020-01-01", "board_live", ["a"], age_s: 0)
      File.write!(path <> ".gz.tmp", "garbage")
      {:ok, out} = File.open(path <> ".gz", [:write, :compressed])
      IO.binwrite(out, "totally different content\n")
      File.close(out)

      result = Compactor.compress(path)

      refute result.ok
      assert result.note =~ "does not match"
      assert File.exists?(path)
    end
  end

  describe "run/1" do
    test "compacts every eligible partition and totals before/after/saved", %{tmp: tmp} do
      write_partition(tmp, "2020-01-01", "board_live", List.duplicate("x", 100), age_s: 999_999)
      write_partition(tmp, "2020-01-02", "board_live", List.duplicate("y", 100), age_s: 999_999)

      result = Compactor.run(root: tmp, keep_days: 1)

      assert result.partitions == 2
      assert result.failed == 0
      assert result.saved > 0
      assert result.saved == result.before - result.after
    end

    test "nothing to do returns zeros, not an error", %{tmp: tmp} do
      result = Compactor.run(root: tmp, keep_days: 1)
      assert result.partitions == 0
      assert result.failed == 0
      assert result.before == 0
      assert result.after == 0
      assert result.saved == 0
      assert result.results == []
    end
  end

  defp write_partition(tmp, date, venue, lines, opts) do
    file = Keyword.get(opts, :file, "matched.jsonl")
    dir = Path.join([tmp, "data/events", "date=#{date}", "venue=#{venue}"])
    File.mkdir_p!(dir)
    path = Path.join(dir, file)
    File.write!(path, Enum.map_join(lines, "", &(&1 <> "\n")))

    age_s = Keyword.get(opts, :age_s, 0)
    if age_s > 0, do: File.touch!(path, System.os_time(:second) - age_s)

    path
  end
end
