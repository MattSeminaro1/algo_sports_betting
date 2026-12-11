defmodule BoardLive.CorrelationTest do
  use ExUnit.Case, async: true
  alias BoardLive.Correlation

  defp match_(overrides) do
    Map.merge(
      %{
        player: "Aaron Judge",
        player_team: "NYY",
        sport: "baseball_mlb",
        market: "Home Runs",
        pp_line: 0.5,
        fair_prob_over: 0.6,
        fair_prob_under: 0.4
      },
      overrides
    )
  end

  test "pairs two same-team players, computes joint prob under independence" do
    judge = match_(%{player: "Aaron Judge", fair_prob_over: 0.6, fair_prob_under: 0.4})
    stanton = match_(%{player: "Giancarlo Stanton", fair_prob_over: 0.55, fair_prob_under: 0.45})

    [pair] = Correlation.candidate_pairs([judge, stanton])

    assert pair.team == "NYY"
    assert pair.sport == "baseball_mlb"
    assert_in_delta pair.joint_prob_independent, 0.6 * 0.55, 1.0e-9
  end

  test "uses the real PrizePicks 2-leg Power multiplier and its breakeven" do
    judge = match_(%{player: "Aaron Judge"})
    stanton = match_(%{player: "Giancarlo Stanton"})

    [pair] = Correlation.candidate_pairs([judge, stanton])

    assert pair.multiplier == 3.0
    # breakeven_prob is rounded to 4 places for display, same as every
    # other probability this app shows -- delta has to allow for that.
    assert_in_delta pair.breakeven_prob, 1 / 3, 1.0e-4
    assert_in_delta pair.ev, pair.joint_prob_independent * 3.0 - 1, 1.0e-9
  end

  test "players on different teams are never paired" do
    judge = match_(%{player: "Aaron Judge", player_team: "NYY"})
    ohtani = match_(%{player: "Shohei Ohtani", player_team: "LAD"})

    assert Correlation.candidate_pairs([judge, ohtani]) == []
  end

  test "the same team code in two different sports is never paired across sports" do
    # Team abbreviations aren't unique across leagues (e.g. NBA/NFL both
    # have plausible collisions) -- group_by/2 keys on {team, sport}
    # together specifically so a real collision can't produce a
    # nonsensical cross-sport parlay. Regression guard: this was
    # previously true by construction but had no test locking it in.
    nba_player = match_(%{player: "NBA Player", player_team: "LAC", sport: "basketball_nba"})

    nfl_player =
      match_(%{player: "NFL Player", player_team: "LAC", sport: "americanfootball_nfl"})

    assert Correlation.candidate_pairs([nba_player, nfl_player]) == []
  end

  test "an exact 0.5/0.5 tie deterministically sides Over, not Under" do
    # to_leg/1's >= comparison means a genuine coinflip always picks Over
    # -- unspecified behavior otherwise, worth locking in so a future
    # refactor flipping >= to > doesn't silently flip which side every
    # tied leg reports without any test noticing.
    tied = match_(%{player: "Aaron Judge", fair_prob_over: 0.5, fair_prob_under: 0.5})
    other = match_(%{player: "Giancarlo Stanton", fair_prob_over: 0.55, fair_prob_under: 0.45})

    [pair] = Correlation.candidate_pairs([tied, other])
    tied_leg = if pair.leg_a.player == "Aaron Judge", do: pair.leg_a, else: pair.leg_b

    assert tied_leg.side == "Over"
    assert tied_leg.prob == 0.5
  end

  test "a match with no team is excluded entirely, not paired with a nil team" do
    a = match_(%{player: "A", player_team: nil})
    b = match_(%{player: "B", player_team: nil})

    assert Correlation.candidate_pairs([a, b]) == []
  end

  test "a single player alone on a team produces no pair" do
    assert Correlation.candidate_pairs([match_(%{})]) == []
  end

  test "a player's multiple matched markets collapse to only their best-edge leg" do
    judge_weak =
      match_(%{
        player: "Aaron Judge",
        market: "Hits",
        fair_prob_over: 0.51,
        fair_prob_under: 0.49
      })

    judge_strong =
      match_(%{
        player: "Aaron Judge",
        market: "Home Runs",
        fair_prob_over: 0.7,
        fair_prob_under: 0.3
      })

    stanton = match_(%{player: "Giancarlo Stanton"})

    [pair] = Correlation.candidate_pairs([judge_weak, judge_strong, stanton])

    judge_leg = if pair.leg_a.player == "Aaron Judge", do: pair.leg_a, else: pair.leg_b
    assert judge_leg.market == "Home Runs"
    assert judge_leg.prob == 0.7
  end

  test "three same-team players produce all three pairs, not just one" do
    a = match_(%{player: "A"})
    b = match_(%{player: "B"})
    c = match_(%{player: "C"})

    pairs = Correlation.candidate_pairs([a, b, c])
    player_pairs = Enum.map(pairs, &MapSet.new([&1.leg_a.player, &1.leg_b.player]))

    assert length(pairs) == 3

    assert MapSet.new([MapSet.new(["A", "B"]), MapSet.new(["A", "C"]), MapSet.new(["B", "C"])]) ==
             MapSet.new(player_pairs)
  end

  test "ranks by EV descending and respects the n limit" do
    high = [
      match_(%{player: "H1", fair_prob_over: 0.9}),
      match_(%{player: "H2", fair_prob_over: 0.9})
    ]

    low = [
      match_(%{player: "L1", fair_prob_over: 0.55}),
      match_(%{player: "L2", fair_prob_over: 0.55})
    ]

    [top | _] = Correlation.candidate_pairs(high ++ low)
    assert top.ev > 0.5

    assert length(Correlation.candidate_pairs(high ++ low, 1)) == 1
  end

  test "an empty match list yields no pairs" do
    assert Correlation.candidate_pairs([]) == []
  end
end
