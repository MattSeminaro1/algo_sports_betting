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
  # 4.5 rather than 0.5: a 0.5 book line against a 6.0 board line is now
  # dropped by same_question?/1 as a different market, which would leave one
  # book and prove nothing about the two-book rule this test is for.
  test "two disagreeing books reject nothing, and are not HIGH" do
    leg = Consensus.consensus([quote_("a", 4.5), quote_("b", 6.5)])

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

  # WHAT ONE QUOTE CAN BE CAUGHT BY ON ITS OWN.
  #
  # 55% of props have exactly one book, so "compare it to the others" is not
  # available for most of the board. These two tests are the checks that need
  # no second opinion, both found on 2026-09-22 by diffing this module's
  # output against batch_pickem's.
  describe "coherent?/1 -- a quote's own two prices must form a market" do
    # THE REAL ROW. novig, Shakira Austin Points 17.5, live board
    # 2026-09-22: over -111 (a coin flip) beside under -2122 (an empty side
    # of an exchange order book). Overround 1.481.
    #
    # Devigging divides that margin out proportionally, blaming both sides
    # for one side's emptiness: the -111 over becomes 0.355, so the UNDER
    # becomes a 38.8% edge. It was the app's top recommendation that day.
    test "an exchange quote with an empty side is not a price" do
      refute Consensus.coherent?(%{over_american: -111, under_american: -2122})
    end

    test "ordinary book vig passes" do
      for {o, u} <- [{-110, -110}, {-115, -105}, {120, -145}, {-102, -127}] do
        assert Consensus.coherent?(%{over_american: o, under_american: u}),
               "#{o}/#{u} is a normal two-sided price and must survive"
      end
    end

    # The threshold is a data-quality floor, not a verdict on a venue: an
    # exchange quoting both sides tightly is as good as any book's.
    test "a tight exchange quote is kept" do
      assert Consensus.coherent?(%{over_american: -105, under_american: -108})
    end

    # Below 1.0 the book is offering both sides at a loss to itself. That is
    # a stale side, not a gift.
    test "an impossible overround is rejected too" do
      refute Consensus.coherent?(%{over_american: 110, under_american: 110})
    end

    # ABSENCE OF EVIDENCE IS NOT EVIDENCE OF A BAD QUOTE -- the same rule
    # the missing book_line already follows. Dropping these would empty the
    # push for every one-sided match.
    test "a quote missing a price is unmeasured, not incoherent" do
      assert Consensus.coherent?(%{over_american: -110, under_american: nil})
      assert Consensus.coherent?(%{})
    end

    test "an incoherent lone quote yields no leg at all" do
      q =
        quote_("novig", 17.5)
        |> Map.merge(%{pp_line: 17.5, over_american: -111, under_american: -2122})

      assert Consensus.consensus([q]) == nil
    end

    # The promotion is the damage. Two empty order books are not agreement,
    # and counting them would carry the prop from LOW to MED and lift its
    # trust weight from 0.45 to 0.72.
    test "two incoherent quotes do not corroborate each other" do
      bad = fn book ->
        quote_(book, 17.5)
        |> Map.merge(%{pp_line: 17.5, over_american: -111, under_american: -2122})
      end

      good =
        quote_("draftkings", 17.5)
        |> Map.merge(%{pp_line: 17.5, over_american: -110, under_american: -110})

      leg = Consensus.consensus([bad.("novig"), bad.("prophetx"), good])

      assert leg.n_books == 1
      assert leg.confidence == "LOW"
      assert "novig" in leg.rejected_books
      assert "prophetx" in leg.rejected_books
    end
  end

  describe "same_question?/1 -- a 0.5 line is a different market" do
    # "Over 0.5 receiving yards" is the book's TO-RECORD-A-RECEPTION market.
    # Against a PrizePicks 36.5 it reads as 36 yards of softness, and was the
    # largest fake edge on the board: 238 such rows in one 12h window.
    test "the book's yes/no rung is not the board's line" do
      refute Consensus.same_question?(%{book_line: 0.5, pp_line: 36.5})
      refute Consensus.same_question?(%{book_line: 0.5, pp_line: 6.0})
      refute Consensus.same_question?(%{book_line: 0.5, pp_line: 2.5})
    end

    # DISPLACEMENT IN GENERAL IS THE POINT OF THE APP, not a defect. A book
    # at 5.5 against a PrizePicks 4.5 is a genuinely softer line.
    test "an ordinary displaced line is still a real comparison" do
      assert Consensus.same_question?(%{book_line: 5.5, pp_line: 4.5})
      assert Consensus.same_question?(%{book_line: 0.5, pp_line: 0.5})
      assert Consensus.same_question?(%{book_line: 0.5, pp_line: 1.5})
      assert Consensus.same_question?(%{book_line: 1.5, pp_line: 36.5})
    end

    test "an unknown line cannot be judged" do
      assert Consensus.same_question?(%{book_line: nil, pp_line: 36.5})
      assert Consensus.same_question?(%{book_line: 0.5, pp_line: nil})
    end

    test "the boundary is where an alternate line stops explaining the gap" do
      assert Consensus.yes_no_min_board_line() == 2.5
    end
  end
end
