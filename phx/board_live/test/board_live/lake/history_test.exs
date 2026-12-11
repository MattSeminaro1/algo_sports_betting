defmodule BoardLive.HistoryTest do
  @moduledoc """
  filter_rows/2 (pure) is tested against fixtures. query/2's file-reading
  side is tested against a scratch repo_root, same pattern as
  BoardLive.ArchiveTest -- never the project's real data/events.
  """
  use ExUnit.Case, async: false

  alias BoardLive.History

  @judge_hr %{
    "player" => "Aaron Judge",
    "market" => "Home Runs",
    "pp_tier" => "standard",
    "book" => "draftkings"
  }
  @judge_hits %{
    "player" => "Aaron Judge",
    "market" => "Hits",
    "pp_tier" => "demon",
    "book" => "fanduel"
  }
  @ohtani_hr %{
    "player" => "Shohei Ohtani",
    "market" => "Home Runs",
    "pp_tier" => "standard",
    "book" => "draftkings"
  }

  describe "filter_rows/2 (pure)" do
    test "no filters returns everything" do
      assert History.filter_rows([@judge_hr, @ohtani_hr], []) == [@judge_hr, @ohtani_hr]
    end

    test "player filter is a case-insensitive substring match" do
      assert History.filter_rows([@judge_hr, @ohtani_hr], player: "judge") == [@judge_hr]
      assert History.filter_rows([@judge_hr, @ohtani_hr], player: "JUDGE") == [@judge_hr]
      assert History.filter_rows([@judge_hr, @ohtani_hr], player: "oh") == [@ohtani_hr]
    end

    test "market filter is exact" do
      assert History.filter_rows([@judge_hr, @judge_hits], market: "Hits") == [@judge_hits]
    end

    test "tier filter is exact" do
      assert History.filter_rows([@judge_hr, @judge_hits], tier: "demon") == [@judge_hits]
    end

    test "filters compose (AND, not OR)" do
      rows = [@judge_hr, @judge_hits, @ohtani_hr]
      assert History.filter_rows(rows, player: "judge", market: "Home Runs") == [@judge_hr]
    end

    test "an empty-string filter is treated as no filter" do
      assert History.filter_rows([@judge_hr], player: "") == [@judge_hr]
    end
  end

  describe "query/2 against a scratch archive" do
    setup do
      tmp =
        Path.join(
          System.tmp_dir!(),
          "board_live_history_test_#{System.unique_integer([:positive])}"
        )

      original = Application.get_env(:board_live, :repo_root)
      Application.put_env(:board_live, :repo_root, tmp)

      on_exit(fn ->
        Application.put_env(:board_live, :repo_root, original)
        File.rm_rf!(tmp)
      end)

      %{tmp: tmp}
    end

    test "available_dates/0 is empty with no archive at all" do
      assert History.available_dates() == []
    end

    test "available_dates/0 lists dates that have a matched.jsonl, newest first", %{tmp: tmp} do
      write_matched(tmp, "2026-09-10", [@judge_hr])
      write_matched(tmp, "2026-09-12", [@ohtani_hr])
      write_matched(tmp, "2026-09-11", [@judge_hits])

      assert History.available_dates() == ["2026-09-12", "2026-09-11", "2026-09-10"]
    end

    test "query/2 returns rows newest-first (file is append order, oldest first on disk)", %{
      tmp: tmp
    } do
      write_matched(tmp, "2026-09-12", [@judge_hr, @ohtani_hr])

      assert [first, second] = History.query("2026-09-12")
      assert first["player"] == "Shohei Ohtani"
      assert second["player"] == "Aaron Judge"
    end

    test "query/2 applies filters and the limit together", %{tmp: tmp} do
      rows = [@judge_hr, @judge_hits, @ohtani_hr]
      write_matched(tmp, "2026-09-12", rows)

      # Both Judge rows match "judge" -- the filter is per-row, not
      # per-player-dedup (unlike Recommendations, History is a raw log).
      by_player = History.query("2026-09-12", player: "judge")
      assert length(by_player) == 2
      assert Enum.all?(by_player, &(&1["player"] == "Aaron Judge"))

      assert length(History.query("2026-09-12", limit: 1)) == 1
    end

    test "query/2 for a date with no archive returns an empty list, not an error" do
      assert History.query("1999-01-01") == []
    end

    test "reads a partition BoardLive.Lake.Compactor has already gzipped, transparently", %{
      tmp: tmp
    } do
      write_matched(tmp, "2026-09-01", [@judge_hr, @ohtani_hr])
      gzip_in_place!(tmp, "2026-09-01")

      assert History.available_dates() == ["2026-09-01"]
      assert [first, second] = History.query("2026-09-01")
      assert first["player"] == "Shohei Ohtani"
      assert second["player"] == "Aaron Judge"
    end

    test "prefers the plain file when both a plain and .gz copy exist", %{tmp: tmp} do
      write_matched(tmp, "2026-09-02", [@judge_hr])
      gzip_in_place!(tmp, "2026-09-02", keep_original: true)
      # If it silently preferred (or merged with) the .gz, this would still
      # pass by accident -- write different content to the plain file after
      # gzipping so only reading the RIGHT one gives the right answer.
      write_matched(tmp, "2026-09-02", [@ohtani_hr])

      assert [only] = History.query("2026-09-02")
      assert only["player"] == "Shohei Ohtani"
    end
  end

  defp write_matched(tmp, date, rows) do
    dir = Path.join([tmp, "data/events", "date=#{date}", "venue=board_live"])
    File.mkdir_p!(dir)
    lines = Enum.map_join(rows, "", &(JSON.encode!(&1) <> "\n"))
    File.write!(Path.join(dir, "matched.jsonl"), lines)
  end

  defp gzip_in_place!(tmp, date, opts \\ []) do
    plain = Path.join([tmp, "data/events", "date=#{date}", "venue=board_live", "matched.jsonl"])
    {:ok, out} = File.open(plain <> ".gz", [:write, :compressed])
    File.stream!(plain) |> Enum.each(&IO.binwrite(out, &1))
    File.close(out)
    unless Keyword.get(opts, :keep_original, false), do: File.rm!(plain)
  end
end
