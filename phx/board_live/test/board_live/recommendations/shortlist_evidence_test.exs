defmodule BoardLive.Recommendations.ShortlistEvidenceTest do
  @moduledoc """
  What the phone actually says.

  A push has no surrounding page, so every number on it is read as a claim.
  "62%" with nothing beside it reads identically whether one book said it or
  seven agreed -- and the leg that started all this (underdog alone quoting
  0.5 for a pitcher's strikeouts) would have printed exactly that.

  These assert the evidence travels WITH the numbers, which is the whole
  difference between this push and the batch report it is meant to match.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Shortlist

  defp leg(over \\ %{}) do
    Map.merge(
      %{
        player: "Aaron Judge",
        team: "NYY",
        market: "Hits",
        pp_line: 1.5,
        side: "Over",
        prob: 0.58,
        edge: 0.08,
        line_edge: 0.0,
        n_books: 5,
        confidence: "HIGH",
        rejected_books: [],
        tier: "standard",
        flash?: false,
        lineup: :confirmed
      },
      over
    )
  end

  # Builds the new shortlist shape around a single supplementary leg, which is
  # where the per-leg evidence (books, tier, flash, lineup) is rendered.
  defp msg(shortlist) do
    shortlist
    |> Map.put_new(:plays, [])
    |> Map.put_new(:positive_count, 0)
    |> Shortlist.to_message()
    |> elem(1)
  end

  defp with_play(parlay), do: msg(%{plays: [parlay], positive_count: 1, single: nil})

  test "the evidence behind a single is on the notification" do
    body = msg(%{single: leg()})

    assert body =~ "HIGH"
    assert body =~ "5 books"
  end

  test "a lone quote says so, rather than reading as a measurement" do
    body = msg(%{single: leg(%{n_books: 1, confidence: "LOW"})})

    assert body =~ "LOW"
    assert body =~ "1 book"
    refute body =~ "1 books"
  end

  # The specific failure that motivated BoardLive.Consensus: a book quoting
  # a different market entirely. Naming what was dropped is what makes the
  # rejection auditable rather than a silent disappearance.
  test "a rejected outlier book is named" do
    body = msg(%{single: leg(%{rejected_books: ["underdog"]})})

    assert body =~ "ignored underdog"
    assert body =~ "off consensus"
  end

  test "a non-standard tier is labelled, standard is not" do
    assert msg(%{single: leg(%{tier: "goblin"})}) =~ "goblin"
    refute msg(%{single: leg(%{tier: "standard"})}) =~ "standard,"
  end

  test "a flash line is flagged, because it is single-use" do
    assert msg(%{single: leg(%{flash?: true})}) =~ "FLASH"
    refute msg(%{single: leg()}) =~ "FLASH"
  end

  # :unknown is every non-MLB league. It must print nothing at all -- not a
  # warning, which would read as doubt about a player nobody doubted.
  test "an unknown lineup status says nothing about the lineup" do
    refute msg(%{single: leg(%{lineup: :unknown})}) =~ "LINEUP"
  end

  test "a parlay carries breakeven, the payout to verify, and its weakest leg" do
    parlay = %{
      size: 2,
      legs: [leg(), leg(%{player: "Juan Soto"})],
      multiplier: 3.0,
      ev: 0.12,
      ranked_ev: 0.12,
      joint_prob_independent: 0.336,
      breakeven_prob: 0.577,
      confidence: "MED",
      concentrated_players: []
    }

    body = with_play(parlay)

    # batch_pickem's own header shape: rank, confidence, EV, size, and the
    # multiplier the app must actually be paying.
    assert body =~ "#1"
    assert body =~ "[MED]"
    assert body =~ "need"
    assert body =~ "2-leg"
  end

  # Two legs on one player are not independent, so the joint printed beside
  # them overstates the entry. Named rather than silently dropped.
  test "a repeated player in one entry is called out" do
    parlay = %{
      size: 2,
      legs: [leg(), leg(%{market: "Total Bases"})],
      multiplier: 3.0,
      ev: 0.12,
      ranked_ev: 0.12,
      joint_prob_independent: 0.336,
      breakeven_prob: 0.577,
      confidence: "MED",
      concentrated_players: ["Aaron Judge"]
    }

    body = with_play(parlay)

    assert body =~ "same player twice"
    assert body =~ "Aaron Judge"
  end

  # A scratched player's leg voids; the entry re-prices a size down. That is
  # not the outcome the EV describes, so it is not pushed at all.
  test "a known scratch is dropped from the shortlist, not merely labelled" do
    assert Shortlist.playable([leg(%{lineup: :unconfirmed})]) == []
    assert length(Shortlist.playable([leg(%{lineup: :confirmed})])) == 1
    assert length(Shortlist.playable([leg(%{lineup: :unknown})])) == 1
  end

  # THE ORDERING BUG, and it is the reason the push button answered "only a
  # coinflip" on a board where 207 of 459 legs cleared one.
  #
  # The floor was applied AFTER max_by, so the single softest line on the
  # board was selected and then discarded when that one leg sat under even
  # money -- taking every other qualifying leg with it. Filter decides who is
  # eligible; max_by decides who wins among them.
  test "a failing softest leg does not suppress the qualifying ones" do
    matches = [
      # Softest line on the board, but under a coinflip: must not be chosen,
      # and must not take the others down with it.
      %{
        player: "Softest Loser", player_team: "AAA", sport: "s", league: "NFL",
        market: "Receptions", pp_line: 0.5, pp_side: "Over",
        pp_prob_floor: 0.47, line_edge: 0.86, book: "b1",
        fair_prob_over: 0.47, fair_prob_under: 0.53
      },
      # Less displaced, but defensible.
      %{
        player: "Real Play", player_team: "BBB", sport: "s", league: "NFL",
        market: "Receptions", pp_line: 0.5, pp_side: "Over",
        pp_prob_floor: 0.55, line_edge: 0.80, book: "b1",
        fair_prob_over: 0.55, fair_prob_under: 0.45
      }
    ]

    %{single: single} = Shortlist.build(matches)

    refute is_nil(single), "the whole shortlist was suppressed by one failing leg"
    assert single.player == "Real Play"
  end

  test "a board where nothing clears a coinflip really does send nothing" do
    matches = [
      %{
        player: "Loser One", player_team: "AAA", sport: "s", league: "NFL",
        market: "Receptions", pp_line: 0.5, pp_side: "Over",
        pp_prob_floor: 0.47, line_edge: 0.86, book: "b1",
        fair_prob_over: 0.47, fair_prob_under: 0.53
      }
    ]

    assert %{single: nil} = Shortlist.build(matches)
  end

  # AN ENTRY LOCKS WITH ITS EARLIEST LEG. Found by diffing the Elixir push
  # against batch_pickem's on the same board: Elixir offered a 2-leg tagged
  # "[!! STARTED]" -- ranked and sent as a recommendation that could not be
  # placed. batch_pickem drops these in _apply_locks for the same reason.
  test "an entry whose earliest leg has started is not offered" do
    live_leg = %{
      player: "Already Playing", player_team: "AAA", sport: "s", league: "MLB",
      market: "Hits", pp_line: 0.5, pp_side: "Over", pp_prob_floor: 0.62,
      line_edge: 0.5, book: "b1", secs_to_game: -120,
      fair_prob_over: 0.62, fair_prob_under: 0.38
    }

    future = %{live_leg | player: "Not Yet", player_team: "BBB", secs_to_game: 7200}
    third = %{live_leg | player: "Also Later", player_team: "CCC", secs_to_game: 9000}

    %{plays: plays} = Shortlist.build([live_leg, future, third])

    for p <- plays, l <- p.legs do
      refute l.player == "Already Playing",
             "an entry containing a started game was offered"
    end
  end

  test "a started leg is not offered as the best single either" do
    started = %{
      player: "Already Playing", player_team: "AAA", sport: "s", league: "MLB",
      market: "Hits", pp_line: 0.5, pp_side: "Over", pp_prob_floor: 0.90,
      line_edge: 0.9, book: "b1", secs_to_game: -60,
      fair_prob_over: 0.90, fair_prob_under: 0.10
    }

    assert %{single: nil} = Shortlist.build([started])
  end

  # THE HIGHEST-EDGE LEGS ARE OFTEN THE LOCKED ONES late in a slate, and
  # ParlayBuilder truncates to its top @default_top_k BY EDGE. Rejecting
  # locked entries after building is therefore too late: if those top legs are
  # all locked, every candidate is locked, all are discarded, and the greedy
  # loop stops on round one.
  #
  # Measured on a real evening board: 268 unlocked legs across 113 distinct
  # teams, and the shortlist returned NOTHING.
  test "locked high-edge legs do not starve the builder of unlocked ones" do
    # Big edges, all already started -- these sort to the top by edge.
    locked =
      for i <- 1..12 do
        %{
          player: "Locked #{i}", player_team: "L#{i}", sport: "s", league: "MLB",
          market: "Hits", pp_line: 0.5, pp_side: "Over", pp_prob_floor: 0.80,
          line_edge: 0.9, book: "b1", secs_to_game: -300,
          fair_prob_over: 0.80, fair_prob_under: 0.20
        }
      end

    # Smaller edges, but actually bettable.
    open =
      for i <- 1..4 do
        %{
          player: "Open #{i}", player_team: "O#{i}", sport: "s", league: "MLB",
          market: "Hits", pp_line: 1.5, pp_side: "Over", pp_prob_floor: 0.70,
          line_edge: 0.1, book: "b1", secs_to_game: 7200,
          fair_prob_over: 0.70, fair_prob_under: 0.30
        }
      end

    %{plays: plays} = Shortlist.build(locked ++ open)

    refute plays == [],
           "the builder saw only locked legs and gave up while 4 open ones existed"

    for p <- plays, l <- p.legs do
      refute String.starts_with?(l.player, "Locked"),
             "a started game reached the output"
    end
  end

  # A LEG WEEKS AWAY IS NOT TONIGHT'S BET. batch_pickem bounds this with
  # _slate_cutoff (local midnight two days out) and records what happened
  # without it: two Sept-14 games became the partner for all three flashes at
  # once on Sept-1, because they were the highest-probability legs on the
  # board. Such an entry ties the money up for a fortnight.
  #
  # Elixir had no bound -- only "has it started". Measured 2026-09-21, the
  # board carried 2,783 bettable props 2-7 days out and 425 beyond a week,
  # reaching 2026-10-31. A real run put Bailey Stockton (110.5h out) into the
  # top play until this landed.
  test "a leg beyond the slate window is not offered" do
    soon = fn player, team, secs ->
      %{
        player: player, player_team: team, sport: "s", league: "MLB",
        market: "Hits", pp_line: 0.5, pp_side: "Over", pp_prob_floor: 0.70,
        line_edge: 0.2, book: "b1", secs_to_game: secs,
        fair_prob_over: 0.70, fair_prob_under: 0.30
      }
    end

    # Five days out, and the strongest leg on the board.
    far = %{soon.("Far Future", "FFF", 110 * 3600) | pp_prob_floor: 0.95}

    legs = [
      far,
      soon.("Tonight A", "AAA", 6 * 3600),
      soon.("Tonight B", "BBB", 8 * 3600),
      soon.("Tonight C", "CCC", 9 * 3600)
    ]

    %{plays: plays, single: single} = Shortlist.build(legs)

    for p <- plays, l <- p.legs do
      refute l.player == "Far Future",
             "a game five days out reached an entry"
    end

    refute single && single.player == "Far Future",
           "a game five days out was offered as the best single leg"
  end

  # Inside the window is the common case and must be untouched -- a bound that
  # also drops tomorrow's slate would empty the push every evening.
  test "tomorrow's games are still inside the window" do
    leg_tomorrow = %{
      player: "Tomorrow", player_team: "TTT", sport: "s", league: "MLB",
      market: "Hits", pp_line: 0.5, pp_side: "Over", pp_prob_floor: 0.72,
      line_edge: 0.2, book: "b1", secs_to_game: 19 * 3600,
      fair_prob_over: 0.72, fair_prob_under: 0.28
    }

    other = %{leg_tomorrow | player: "Also Tomorrow", player_team: "UUU"}
    third = %{leg_tomorrow | player: "Third", player_team: "VVV"}

    %{plays: plays} = Shortlist.build([leg_tomorrow, other, third])

    refute plays == [], "the window dropped tomorrow's slate"
  end

  test "an empty board still produces a sendable message" do
    {title, body} = Shortlist.to_message(%{plays: [], positive_count: 0, single: nil})

    assert title =~ "No plays"
    assert body != ""
  end
end
