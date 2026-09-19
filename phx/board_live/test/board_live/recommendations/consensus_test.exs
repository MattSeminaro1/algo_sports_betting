defmodule BoardLive.ConsensusTest do
  @moduledoc """
  The selection rule that decides what gets pushed to a phone.

  It used to be `max_by(line_edge)` -- "the book that disagrees most with
  PrizePicks" -- and the book that disagrees most is usually the one that is
  wrong. The first test below is the real 2026-09-19 board row that made this
  urgent: underdog quoting 0.5 for a pitcher's strikeouts while six other
  books sat at 5.5-6.5. That leg was ranked FIRST, with edge 11.0, and
  recommended UNDER 6.0 while four honest books said OVER.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Consensus

  defp quote_(book, book_line, opts \\ []) do
    %{
      projection_id: Keyword.get(opts, :pid, "15028372"),
      player: "Cam Schlittler",
      player_team: "NYY",
      market: "Pitcher Strikeouts",
      pp_line: 6.0,
      book: book,
      book_line: book_line,
      pp_prob_floor: Keyword.get(opts, :prob, 0.50),
      line_edge: book_line && abs(6.0 - book_line) / max(book_line, 0.5),
      fair_prob_over: Keyword.get(opts, :prob, 0.50),
      fair_prob_under: 1.0 - Keyword.get(opts, :prob, 0.50)
    }
  end

  # THE BUG, as it actually appeared on the board.
  test "a corrupt lone line is rejected when the other books agree" do
    quotes = [
      quote_("underdog", 0.5, prob: 0.6922),
      quote_("novig", 5.5),
      quote_("prophetx", 5.5),
      quote_("bet365", 6.5),
      quote_("betmgm", 6.5),
      quote_("draftkings", 6.5),
      quote_("fanduel", 6.5)
    ]

    leg = Consensus.consensus(quotes)

    assert "underdog" in leg.rejected_books,
           "the 0.5 quote survived -- this is the leg that got pushed"
    assert leg.n_books == 6
    assert leg.book_line_median == 6.5
    assert leg.book_line in [5.5, 6.5], "a rejected outlier was chosen as the representative"
  end

  test "the representative is the book nearest the consensus, not the softest" do
    quotes = [
      quote_("fanatics", 35.5, prob: 0.5446),
      quote_("caesars", 39.5),
      quote_("draftkings", 39.5),
      quote_("sleeper", 39.5),
      quote_("betmgm", 42.5)
    ]

    leg = Consensus.consensus(quotes)

    assert leg.book_line == 39.5
    assert "fanatics" in leg.rejected_books
  end

  # WITH TWO BOOKS THERE IS NO MIDDLE. The midpoint of a disagreement says
  # nothing about which side is right, so rejecting on it would be picking a
  # winner by coin flip and calling it consensus.
  test "two disagreeing books reject nothing, and are not HIGH" do
    leg = Consensus.consensus([quote_("a", 0.5), quote_("b", 6.5)])

    assert leg.rejected_books == []
    assert leg.n_books == 2
    assert leg.confidence == "MED"
  end

  test "a single book is LOW and nothing is rejected" do
    leg = Consensus.consensus([quote_("solo", 4.5)])

    assert leg.n_books == 1
    assert leg.confidence == "LOW"
    assert leg.dispersion == nil, "one book cannot disagree with itself"
  end

  # Book COUNT is not agreement.
  test "three books that agree are HIGH; three that do not are MED" do
    agree =
      Consensus.consensus([
        quote_("a", 5.5, prob: 0.50),
        quote_("b", 5.5, prob: 0.51),
        quote_("c", 5.5, prob: 0.52)
      ])

    disagree =
      Consensus.consensus([
        quote_("a", 5.5, prob: 0.42),
        quote_("b", 5.5, prob: 0.53),
        quote_("c", 5.5, prob: 0.61)
      ])

    assert agree.confidence == "HIGH"
    assert agree.dispersion <= Consensus.max_high_dispersion()
    assert disagree.confidence == "MED"
    assert disagree.dispersion > Consensus.max_high_dispersion()
  end

  # A book re-quotes constantly. Counting its repeats as corroboration would
  # manufacture a consensus out of one opinion -- the same failure from the
  # opposite direction.
  test "one book quoting repeatedly is still one book" do
    leg =
      Consensus.consensus([
        quote_("sleeper", 5.5),
        quote_("sleeper", 5.5),
        quote_("sleeper", 5.5)
      ])

    assert leg.n_books == 1
    assert leg.confidence == "LOW"
  end

  # Two games for one player are two props. Merging them would compare
  # tonight's line against next week's and call the gap a disagreement.
  test "two projections for one player stay separate props" do
    legs =
      Consensus.by_prop([
        quote_("a", 5.5, pid: "111"),
        quote_("b", 5.5, pid: "111"),
        quote_("a", 9.5, pid: "222")
      ])

    assert length(legs) == 2
  end

  # ABSENCE OF EVIDENCE IS NOT EVIDENCE OF A BAD QUOTE. This first asserted
  # that an uncorroborated leg yields nil -- which silently emptied the
  # entire phone push for every match with no book_line, and 21 tests caught
  # it. A leg that cannot be compared is still a real leg; it is marked LOW
  # and de-rated, not deleted.
  test "a prop with no comparable book line survives as LOW" do
    leg = Consensus.consensus([quote_("a", nil)])

    refute is_nil(leg), "an uncorroborated leg was deleted rather than de-rated"
    assert leg.confidence == "LOW"
    assert leg.book_line_median == nil
    assert leg.n_books == 1
  end

  test "an empty quote list is still nothing" do
    assert Consensus.consensus([]) == nil
  end

  # The weights are batch_pickem/daily.py's _CONF_WEIGHT. The two runtimes
  # cannot import each other, so drift is only caught here.
  test "trust weights match the batch report's" do
    assert Consensus.trust_weight("HIGH") == 1.0
    assert Consensus.trust_weight("MED") == 0.72
    assert Consensus.trust_weight("LOW") == 0.45
    assert Consensus.trust_weight("nonsense") == 0.45
  end

  test "median handles both parities" do
    assert Consensus.median([3.0, 1.0, 2.0]) == 2.0
    assert Consensus.median([1.0, 2.0, 3.0, 4.0]) == 2.5
  end
end
