defmodule BoardLive.DevigTest do
  @moduledoc """
  Same hand-computed sanity checks as shared/devig.py's own self-test block
  -- a straight port should reproduce the exact numbers.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Devig

  test "american_to_prob matches hand-computed values" do
    assert_in_delta Devig.american_to_prob(100), 0.5, 1.0e-9
    assert_in_delta Devig.american_to_prob(-110), 0.5238, 1.0e-3
    assert_in_delta Devig.american_to_prob(150), 0.4, 1.0e-9
  end

  test "a standard -110/-110 market devigs to 50/50 with ~4.76% vig" do
    r = Devig.devig_two_way(-110, -110)
    assert_in_delta r.prob_over, 0.5, 1.0e-9
    assert_in_delta r.overround, 0.0476, 1.0e-3
  end

  test "a lopsided market still normalizes to a valid distribution" do
    r = Devig.devig_two_way(-300, 240)
    assert_in_delta r.prob_over + r.prob_under, 1.0, 1.0e-9
    # The heavy favorite (-300) should carry noticeably more fair
    # probability than the underdog, not just "more than 50%".
    assert r.prob_over > 0.65
  end
end
