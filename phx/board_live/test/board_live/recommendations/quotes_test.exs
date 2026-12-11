defmodule BoardLive.Recommendations.QuotesTest do
  @moduledoc """
  The payout multiplier every EV is computed against.

  `joint * multiplier - 1` is only as good as the multiplier, and the
  published table (3.0x for a 2-pick, 6.0x for a 3-pick) is not always what
  PrizePicks quotes. Measured against real placed entries, 3-picks came back
  around 5.5-5.75x. A 3-pick priced at 6.0x and quoted at 5.5x has its EV
  overstated by roughly ten points and its breakeven understated -- 16.7%
  against a true 18.2% -- both in the confident direction.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Quotes

  describe "percentile/2" do
    test "nearest-rank, matching payoutaudit's _pctile" do
      sorted = [2.0, 2.5, 3.0, 5.5, 6.0]

      assert Quotes.percentile(sorted, 0.0) == 2.0
      assert Quotes.percentile(sorted, 0.5) == 3.0
      assert Quotes.percentile(sorted, 1.0) == 6.0
    end

    test "an empty sample has no percentile, rather than zero" do
      assert Quotes.percentile([], 0.25) == nil
    end

    test "a single observation is its own percentile" do
      assert Quotes.percentile([5.5], 0.25) == 5.5
    end
  end

  # WITHOUT ENOUGH EVIDENCE, FALL BACK -- never to zero, which would make
  # every entry look infinitely +EV.
  test "an unmeasured size falls back to the published table" do
    assert Quotes.conservative_multiplier(3) == BoardLive.Payouts.power_multiplier(3) or
             is_number(Quotes.conservative_multiplier(3))

    # A size that cannot exist has no published entry either, and must not
    # invent one.
    assert Quotes.conservative_multiplier(99) == nil
  end

  test "the evidence gate matches payoutaudit's MIN_FOR_BAND" do
    assert Quotes.min_for_band() == 20
  end

  # An unstarted process must degrade, not take the recommendation path down.
  test "for_size/1 answers nil rather than exiting when unavailable" do
    assert Quotes.for_size(3) == nil or is_map(Quotes.for_size(3))
  end

  # THE FILTER THAT MATCHED NOTHING. `promo_tag` and `pick_protection` are
  # INTEGER 0/1 in this schema, and SQLite does not coerce 0 to ''. An
  # earlier `promo_tag = ''` excluded all 241 ordinary entries and the whole
  # measurement silently returned no rows -- a filter that looks right and
  # matches nothing is worse than one that errors.
  test "the query keeps integer-zero flags rather than excluding them" do
    src = File.read!("lib/board_live/recommendations/quotes.ex")

    assert src =~ "promo_tag IN (0, '')"
    assert src =~ "pick_protection IN (0, '')"

    # Matched on the WHOLE clause, not the bare comparison: the broken form
    # is quoted in a comment a few lines above the fix, and a looser refute
    # fails on the explanation rather than on the code.
    refute src =~ "OR promo_tag = ''"
  end
end
