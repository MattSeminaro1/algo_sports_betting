defmodule BoardLive.MoveRecorderTest do
  @moduledoc """
  The change detection, which is the whole mechanism: everything else here is
  an INSERT.

  It has to get two opposite things right at once. Too eager and the table is
  269,471 rows a day of pure repetition (measured on one real day) rather than
  6,725 -- the 40x that makes it viable in SQLite at all. Too lazy and a real
  line move is silently lost, which is unrecoverable and invisible.

  note/2 is pure -- state in, state out -- so every case here runs with no
  PubSub, no database, and no process.
  """
  use ExUnit.Case, async: true

  alias BoardLive.MoveRecorder

  defp fresh, do: %{last: %{}, pending: [], written: 0, skipped: 0}

  defp match(overrides \\ %{}) do
    Map.merge(
      %{
        projection_id: "14690451",
        player: "Cam Edwards",
        book: "sleeper",
        pp_line: 47.5,
        book_line: 47.5,
        over_american: -110,
        under_american: -110,
        secs_to_game: 41_000
      },
      overrides
    )
  end

  test "the first observation of a series is written" do
    state = MoveRecorder.note(fresh(), match())

    assert length(state.pending) == 1
    assert state.skipped == 0
  end

  test "an identical re-observation is skipped" do
    state =
      fresh()
      |> MoveRecorder.note(match())
      |> MoveRecorder.note(match())

    assert length(state.pending) == 1, "the repeat was recorded as a change"
    assert state.skipped == 1
  end

  # THE ONE THAT MAKES THE MECHANISM WORK AT ALL. secs_to_game changes on
  # every single observation by definition -- it is a countdown. Including it
  # in the state comparison would make every observation a "change" and turn
  # the 40x compression into 1x, silently, while still looking correct.
  test "a changed countdown alone is NOT a change" do
    state =
      fresh()
      |> MoveRecorder.note(match())
      |> MoveRecorder.note(match(%{secs_to_game: 40_000}))
      |> MoveRecorder.note(match(%{secs_to_game: 39_000}))

    assert length(state.pending) == 1
    assert state.skipped == 2
  end

  test "a moved PrizePicks line is a change" do
    state =
      fresh()
      |> MoveRecorder.note(match())
      |> MoveRecorder.note(match(%{pp_line: 49.5}))

    assert length(state.pending) == 2
  end

  test "a moved book line is a change" do
    state =
      fresh()
      |> MoveRecorder.note(match())
      |> MoveRecorder.note(match(%{book_line: 46.5}))

    assert length(state.pending) == 2
  end

  # The line can hold while the PRICE moves, and that is a real market move --
  # it is most of what devigging reads. A state keyed on the lines alone would
  # record the line as flat all day and lose it.
  test "a re-priced line at the same number is a change" do
    state =
      fresh()
      |> MoveRecorder.note(match())
      |> MoveRecorder.note(match(%{over_american: -135, under_american: 105}))

    assert length(state.pending) == 2
  end

  # SEVEN BOOKS QUOTE THE SAME PLAYER and disagree by a point at any instant.
  # Keyed without `book`, every disagreement reads as a move and the series
  # oscillates between bookmakers rather than showing the market.
  test "two books on one projection are two independent series" do
    state =
      fresh()
      |> MoveRecorder.note(match(%{book: "sleeper", book_line: 47.5}))
      |> MoveRecorder.note(match(%{book: "underdog", book_line: 46.5}))
      |> MoveRecorder.note(match(%{book: "sleeper", book_line: 47.5}))

    assert length(state.pending) == 2, "a book switch was mistaken for a move"
    assert state.skipped == 1, "sleeper's unchanged repeat should be skipped"
  end

  # A player plays again tomorrow. PrizePicks issues a NEW projection_id per
  # game, so keying on it already separates them -- asserted so a later
  # "simplification" to player+stat cannot quietly merge two games.
  test "two games for one player are two independent series" do
    state =
      fresh()
      |> MoveRecorder.note(match(%{projection_id: "111", pp_line: 47.5}))
      |> MoveRecorder.note(match(%{projection_id: "222", pp_line: 52.5}))

    assert length(state.pending) == 2
    assert map_size(state.last) == 2
  end

  # Nothing moved, because there was nothing to move against. The match is
  # still archived to JSONL; it is simply not a LINE STATE.
  test "a match with no book quote is skipped" do
    state = MoveRecorder.note(fresh(), match(%{book_line: nil}))

    assert state.pending == []
    assert state.skipped == 1
  end

  test "a line that returns to a previous value is recorded again" do
    # Not deduplicated against history, only against the PREVIOUS state:
    # 47.5 -> 49.5 -> 47.5 is two real moves, and the last one matters.
    state =
      fresh()
      |> MoveRecorder.note(match(%{pp_line: 47.5}))
      |> MoveRecorder.note(match(%{pp_line: 49.5}))
      |> MoveRecorder.note(match(%{pp_line: 47.5}))

    assert length(state.pending) == 3
  end
end
