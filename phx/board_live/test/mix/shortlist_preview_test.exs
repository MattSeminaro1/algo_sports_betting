defmodule Mix.Tasks.BoardLive.ShortlistPreviewTest do
  @moduledoc """
  The offline preview reconstructs a number the archive does not store, and
  the obvious way to do it is wrong.

  `line_moves.fair_prob` is P(over the BOOK's line). The leg probability
  wanted is P(the side being bet, at PrizePicks' line), floored. Reaching for
  `max(p, 1 - p)` answers for whichever side is likelier at the book's number
  -- frequently the OPPOSITE side from the one recommended -- and it reported
  a 6-leg at +178% EV built entirely on that mistake.
  """
  use ExUnit.Case, async: true

  alias Mix.Tasks.BoardLive.ShortlistPreview

  # THE REAL ROW THAT EXPOSED IT.
  #
  #   Adam Trautman  PP Over 0.5  book 1.5  fair_prob 0.3462
  #
  # The floor for "over 0.5" is P(over 1.5) = 0.3462, because a lower line is
  # easier. max(p, 1-p) gives 0.6538 -- P(UNDER 1.5) -- which says nothing
  # about the over at any line, and nearly doubles the leg.
  test "an Over leg floors at P(over), not at the larger number" do
    assert ShortlistPreview.prob_floor(0.3462, "Over") == 0.3462
    refute ShortlistPreview.prob_floor(0.3462, "Over") == 0.6538
  end

  test "an Under leg floors at 1 - P(over)" do
    assert_in_delta ShortlistPreview.prob_floor(0.3462, "Under"), 0.6538, 1.0e-9
  end

  # A leg recommending the over on a likely-over prop is the case where the
  # wrong formula happens to agree, which is why the bug survived a glance.
  test "the two agree only when the recommended side is the likelier one" do
    assert ShortlistPreview.prob_floor(0.68, "Over") == 0.68
    assert_in_delta ShortlistPreview.prob_floor(0.68, "Under"), 0.32, 1.0e-9
  end

  # A missing side must not silently flip the leg. Over is the default
  # everywhere else in this codebase.
  test "a nil side is treated as Over rather than inverted" do
    assert ShortlistPreview.prob_floor(0.41, nil) == 0.41
  end
end
