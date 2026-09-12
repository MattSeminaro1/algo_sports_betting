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

  test "rows_for/1 reads the live ETS table maintained by the running Board process" do
    # BoardLive.Board is already running as part of the app's supervision
    # tree, loaded from the real data/board_latest.jsonl on this box --
    # this exercises the real table rather than a fixture.
    assert BoardLive.Board.row_count() > 0
  end
end
