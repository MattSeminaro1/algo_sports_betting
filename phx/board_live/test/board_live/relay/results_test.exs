defmodule BoardLive.Relay.ResultsTest do
  @moduledoc """
  shared/results.py has its own hand-worked examples in its docstring
  (the whole reason it's a standalone, import-nothing module) -- these
  mirror them directly.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Relay.Results

  test "canonical/1 lowercases and folds the known aliases" do
    assert Results.canonical("Won") == "won"
    assert Results.canonical("loss") == "lost"
    assert Results.canonical("cashout") == "cashed_out"
    assert Results.canonical("canceled") == "cancelled"
    assert Results.canonical(nil) == ""
  end

  test "settled_spellings/0 includes both canonical results and their aliases" do
    spellings = Results.settled_spellings()

    for canonical <- ~w(won lost partial_win cashed_out refunded cancelled void) do
      assert canonical in spellings
    end

    for alias_ <- ~w(loss cashout canceled) do
      assert alias_ in spellings
    end
  end

  test "an unsettled result (e.g. \"open\") is not in settled_spellings/0" do
    refute "open" in Results.settled_spellings()
  end
end
