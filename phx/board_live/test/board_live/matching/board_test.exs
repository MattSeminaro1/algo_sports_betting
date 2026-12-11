defmodule BoardLive.BoardTest do
  @moduledoc """
  Tests index_rows/1 -- the pure part -- against small fixture rows shaped
  like real data/board_latest.jsonl entries, not the real 30MB file.
  """
  use ExUnit.Case, async: true
  alias BoardLive.Board

  @judge_hr %{
    "player_display_name" => "Aaron Judge",
    "player_team" => "NYY",
    "league" => "MLB",
    "stat_type" => "Home Runs",
    "line_score" => 0.5,
    "tier" => "standard",
    "is_discounted" => false
  }

  @judge_hits %{
    "player_display_name" => "Aaron Judge",
    "player_team" => "NYY",
    "league" => "MLB",
    "stat_type" => "Hits",
    "line_score" => 1.5,
    "tier" => "demon",
    "is_discounted" => false
  }

  test "groups multiple stats for the same player under one name_key" do
    index = Board.index_rows([@judge_hr, @judge_hits])
    rows = index["aaron judge"]

    assert length(rows) == 2
    assert Enum.any?(rows, &(&1.stat_type == "Home Runs" and &1.line_score == 0.5))
    assert Enum.any?(rows, &(&1.stat_type == "Hits" and &1.line_score == 1.5))
  end

  test "different players get different keys" do
    other = %{@judge_hr | "player_display_name" => "Shohei Ohtani"}
    index = Board.index_rows([@judge_hr, other])

    assert Map.has_key?(index, "aaron judge")
    assert Map.has_key?(index, "shohei ohtani")
    refute index["aaron judge"] == index["shohei ohtani"]
  end

  test "a row missing a required field is dropped, not crashed on" do
    missing_line = Map.delete(@judge_hr, "line_score")
    missing_name = Map.delete(@judge_hr, "player_display_name")

    assert Board.index_rows([missing_line]) == %{}
    assert Board.index_rows([missing_name]) == %{}
  end

  test "line_score is always a float, even from an integer JSON value" do
    int_line = %{@judge_hr | "line_score" => 1}
    index = Board.index_rows([int_line])
    assert index["aaron judge"] |> hd() |> Map.get(:line_score) === 1.0
  end

  # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
  # clean checkout -- data/ is gitignored. Excluded in CI with
  # `--exclude real_data`; still runs by default for anyone with the data.
  @tag :real_data
  test "rows_for/1 reads the live ETS table maintained by the running Board process" do
    # BoardLive.Board is already running as part of the app's supervision
    # tree, loaded from data/board.db or data/board_latest.jsonl on this
    # box (whichever it preferred -- see prefer/2 below) -- this exercises
    # the real table rather than a fixture.
    assert BoardLive.Board.row_count() > 0
  end

  test "all_rows/0 flattens the same live table across every player" do
    # row_count/0 FIRST: it's a GenServer.call, which necessarily blocks
    # until the process's own handle_continue(:load, ...) has finished --
    # all_rows/0 reads the ETS table directly, with no such guarantee, so
    # calling it before anything has forced the initial load to complete
    # can genuinely see an empty table on a very early/fast test run.
    # Found exactly that way: 0 rows here, 2487 from row_count/0 moments
    # later. Calling row_count/0 first makes this deterministic instead
    # of a startup race.
    count = BoardLive.Board.row_count()
    all = BoardLive.Board.all_rows()

    # Same real, running table as above -- the Coverage tab's league
    # breakdown reads this directly, so it has to actually flatten every
    # player's row list, not just count keys.
    assert length(all) >= count
    assert Enum.all?(all, &Map.has_key?(&1, :stat_type))
    assert Enum.all?(all, &Map.has_key?(&1, :league))
  end

  describe "index_db_rows/1 (data/board.db, the live-updated source)" do
    @judge_db_row %{
      player: "Aaron Judge",
      team: "NYY",
      league: "MLB",
      stat: "Home Runs",
      line: 0.5,
      tier: "standard",
      is_promo: 0,
      flash_line: nil
    }

    test "groups by name_key, same output shape as index_rows/1" do
      index = Board.index_db_rows([@judge_db_row])
      [row] = index["aaron judge"]

      assert row.player == "Aaron Judge"
      assert row.player_team == "NYY"
      assert row.league == "MLB"
      assert row.stat_type == "Home Runs"
      assert row.line_score == 0.5
      assert row.tier == "standard"
      assert row.is_discounted == false
    end

    test "is_discounted is true when is_promo is set" do
      row = %{@judge_db_row | is_promo: 1}
      [indexed] = Board.index_db_rows([row])["aaron judge"]
      assert indexed.is_discounted == true
    end

    test "is_discounted is true from flash_line alone, even when is_promo is 0" do
      # parse.py's own definition on the scrape side: flash_sale_line_score
      # present OR is_promo -- board.db carries these as two separate
      # columns, so treating is_promo alone as equivalent would silently
      # under-count flash-only discounts.
      row = %{@judge_db_row | is_promo: 0, flash_line: 0.5}
      [indexed] = Board.index_db_rows([row])["aaron judge"]
      assert indexed.is_discounted == true
    end

    test "a row missing a required field is dropped, not crashed on" do
      missing_line = Map.delete(@judge_db_row, :line)
      assert Board.index_db_rows([missing_line]) == %{}
    end

    test "line is always a float, even from an integer value" do
      int_line = %{@judge_db_row | line: 1}
      [row] = Board.index_db_rows([int_line])["aaron judge"]
      assert row.line_score === 1.0
    end
  end

  describe "prefer/2 (board.db vs. the board_latest.jsonl fallback)" do
    test "board.db wins whenever it has any rows at all" do
      db = %{"aaron judge" => [%{player: "from db"}]}
      jsonl = %{"aaron judge" => [%{player: "from jsonl"}]}
      assert Board.prefer(db, jsonl) == db
    end

    test "falls back to jsonl only when board.db is completely empty" do
      jsonl = %{"aaron judge" => [%{player: "from jsonl"}]}
      assert Board.prefer(%{}, jsonl) == jsonl
    end

    test "both empty is still just an empty index, not an error" do
      assert Board.prefer(%{}, %{}) == %{}
    end
  end

  describe "only what you can actually bet on" do
    # THE BOARD IS AN ARCHIVE AS MUCH AS A MENU. shared/boardstore.py keeps
    # rows for 36 hours, so a 17:00 scrape leaves last night's games sitting
    # beside tonight's. Measured 2026-09-17 on the real board: of 45,681 rows,
    # 15,378 were `finished` -- the game was over -- plus 2,289 suspended and
    # 2,088 removed. 44% unbettable, and nothing filtered it; this module did
    # not even SELECT the status column, so live quotes were matched against
    # finished games and ranked next to real opportunities.
    defp row(status) do
      %{
        player: "A Player",
        stat: "Hits",
        line: 1.5,
        team: "AAA",
        league: "MLB",
        tier: "standard",
        status: status
      }
    end

    test "finished, suspended and removed rows never reach the index" do
      for status <- ~w(finished suspended removed) do
        assert BoardLive.Board.index_db_rows([row(status)]) == %{},
               "a #{status} row was indexed as bettable"
      end
    end

    test "pre_game and in_progress are kept" do
      # in_progress deliberately: PrizePicks offers live lines and the
      # ParlayAPI quotes are live too, so that pairing is legitimate.
      for status <- ~w(pre_game in_progress) do
        assert map_size(BoardLive.Board.index_db_rows([row(status)])) == 1,
               "a #{status} row was dropped"
      end
    end

    # A MISSING status must be KEPT. The jsonl fallback and older rows may not
    # carry one, and silently emptying the board because a column was absent
    # would be far worse than including a stale row: the matcher would stop
    # matching and every health check would still read green.
    test "a row with no status is kept rather than silently dropped" do
      no_status = Map.delete(row("pre_game"), :status)
      assert map_size(BoardLive.Board.index_db_rows([no_status])) == 1
    end
  end

  describe "flash sales and time to game" do
    defp flash_row(attrs) do
      Map.merge(
        %{
          player: "A Player",
          stat: "Hits",
          line: 57.5,
          team: "AAA",
          league: "MLB",
          tier: "standard",
          status: "pre_game"
        },
        attrs
      )
    end

    # A FLASH SALE REPLACES THE LINE, it does not annotate it. A real row on
    # 2026-09-17 carried line=57.5 with flash_line=34.5 for DJ Moore Receiving
    # Yards -- 40% softer, and the single biggest discount PrizePicks offers.
    # Only the boolean is_discounted used to survive into the index, so the
    # matcher paired book quotes against 57.5, a number nobody could bet.
    test "the indexed line is the flash line, not the one it was cut from" do
      [row] =
        flash_row(%{flash_line: 34.5})
        |> List.wrap()
        |> BoardLive.Board.index_db_rows()
        |> Map.values()
        |> hd()
        |> List.wrap()

      assert row.line_score == 34.5, "matching would use a line you cannot bet"
      assert row.base_line_score == 57.5, "the pre-discount line is worth keeping"
      assert row.flash?
      assert row.is_discounted
    end

    test "a normal row keeps its own line and is not marked flash" do
      [row] =
        flash_row(%{})
        |> List.wrap()
        |> BoardLive.Board.index_db_rows()
        |> Map.values()
        |> hd()
        |> List.wrap()

      assert row.line_score == 57.5
      assert row.base_line_score == 57.5
      refute row.flash?
    end

    test "start_time is carried through for the countdown" do
      [row] =
        flash_row(%{start_time: "2026-09-17T20:15:00.000-04:00"})
        |> List.wrap()
        |> BoardLive.Board.index_db_rows()
        |> Map.values()
        |> hd()
        |> List.wrap()

      assert row.start_time == "2026-09-17T20:15:00.000-04:00"
    end
  end
end
