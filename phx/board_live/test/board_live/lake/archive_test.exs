defmodule BoardLive.ArchiveTest do
  @moduledoc """
  BoardLive.Archive itself isn't started in the test env (config
  :board_live, :start_archive, false -- see config/test.exs for why: the
  test suite's own synthetic {:matched, ...} broadcasts would otherwise
  write real files into data/events). Tests the pure shaping function
  directly, and the file-append behavior against a scratch repo_root
  rather than the real project directory.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Archive

  @matched %{
    player: "Aaron Judge",
    league: "MLB",
    market: "Home Runs",
    book: "draftkings",
    book_line: 0.5,
    pp_line: 0.5,
    pp_tier: "standard",
    pp_is_discounted: false,
    line_match: true,
    fair_prob_over: 0.65,
    fair_prob_under: 0.35,
    at: ~U[2026-09-11 20:00:00Z]
  }

  test "to_jsonable/1 turns the DateTime into an ISO8601 string, same convention as the rest of data/events" do
    jsonable = Archive.to_jsonable(@matched)
    assert jsonable.at == "2026-09-11T20:00:00Z"
    assert jsonable.player == "Aaron Judge"
  end

  test "the result of to_jsonable/1 round-trips through JSON.encode!/1" do
    line = @matched |> Archive.to_jsonable() |> JSON.encode!()
    assert {:ok, decoded} = JSON.decode(line)
    assert decoded["player"] == "Aaron Judge"
    assert decoded["at"] == "2026-09-11T20:00:00Z"
  end

  describe "appending to a scratch directory" do
    setup do
      tmp =
        Path.join(
          System.tmp_dir!(),
          "board_live_archive_test_#{System.unique_integer([:positive])}"
        )

      File.mkdir_p!(tmp)
      original = Application.get_env(:board_live, :repo_root)
      Application.put_env(:board_live, :repo_root, tmp)

      on_exit(fn ->
        Application.put_env(:board_live, :repo_root, original)
        File.rm_rf!(tmp)
      end)

      %{tmp: tmp}
    end

    test "a running Archive process appends one JSON line per match, under today's date partition",
         %{tmp: tmp} do
      {:ok, pid} = Archive.start_link([])
      Phoenix.PubSub.broadcast(BoardLive.PubSub, "board:matched", {:matched, @matched})
      # GenServer.call round-trips through the mailbox, so this only returns
      # once the async broadcast above has actually been handled -- no sleep
      # needed to avoid a race.
      assert Archive.stats().written == 1

      date = Date.utc_today() |> Date.to_iso8601()
      path = Path.join([tmp, "data/events", "date=#{date}", "venue=board_live", "matched.jsonl"])
      assert File.exists?(path)

      [line] = path |> File.read!() |> String.split("\n", trim: true)
      assert {:ok, decoded} = JSON.decode(line)
      assert decoded["player"] == "Aaron Judge"

      GenServer.stop(pid)
    end
  end
end
