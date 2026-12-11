defmodule BoardLive.Recommendations.Shortlist do
  @moduledoc """
  The entries worth sending to a phone: a RANKED list, best first, sharing no
  players.

  SHAPED LIKE batch_pickem/daily.py's push, because the two should not answer
  the same board differently. That one sends `_selected_plays(5)` -- five
  entries by risk-adjusted EV, deduped so no player appears twice, topped up
  with the best below-breakeven entries when fewer than MIN_TOP_PLAYS clear,
  each labelled. This did something else entirely: one per SIZE, so exactly
  three items however good or bad they were -- a fixed shape rather than a
  ranking, which is why the two reports never resembled each other.

  Sizes are capped at 2..3, matching what batch_pickem builds and what the
  placed-entry record supports -- see @sizes. An earlier version of this note
  argued the cap hid "better 4-leg entries"; the measured results say
  otherwise.

  WHY NO SHARED PLAYERS, and it is not tidiness. Two entries containing the
  same leg are not independent bets: when that leg misses they both lose, so
  stacking them multiplies exposure while looking like diversification.
  PrizePicks also allows a player in only one entry, so the second is not
  placeable anyway. A flash/discount leg is likewise usable once.

  BUILT FROM WHAT THE TAB ALREADY SHOWS -- BoardLive.ParlayBuilder for the
  parlays and BoardLive.Correlation.best_leg_per_player/1 for the singles, not
  a second ranking that could disagree with the screen. A push that recommends
  something the dashboard does not show is a bug that is very hard to notice.

  WHAT THIS DOES NOT INCLUDE, and it is deliberate: same-team correlated pairs.
  BoardLive.Correlation surfaces those as a SIGNAL, and every EV number in this
  app assumes independent legs -- an assumption that is roughly fine across
  different games and plainly wrong inside one. Pushing a same-game stack
  priced as if independent would overstate its EV in the confident direction,
  which is the worst direction. See BoardLive.ParlayBuilder's moduledoc.
  """

  alias BoardLive.{Consensus, Correlation, ParlayBuilder}
  alias BoardLive.Recommendations.{Dnp, Filters, Flash, Quotes}

  # 2..3, WHICH IS WHAT THE MEASURED RESULTS SUPPORT.
  #
  # This was briefly 2..6, on the reasoning that capping at 3 hid better
  # entries. The arithmetic did favour six legs -- PrizePicks pays 37.5x, so
  # six legs at a ~0.6 floor each price out around +75% EV against a 3-leg's
  # +30%. What that number omits is that a 6-leg lands about one time in
  # twenty.
  #
  # The `entries` table settles it, because it holds what was actually
  # PLACED and how it went:
  #
  #     size    pays    need   actual  entries  net
  #     2-leg   3.0x   0.333    0.336      284  -$283
  #     3-leg   6.0x   0.167    0.213       99  +$61
  #     4-leg  10.0x   0.100    0.045       25  -$140
  #     6-leg  37.5x   0.027    0.000       18  -$160
  #
  # Sizes 2 and 3 clear breakeven; 4 and 6 are not close. Recommending a
  # 6-leg meant recommending the one size with no recorded win at all.
  #
  # HONESTLY, THE BIG-SIZE SAMPLES ARE THIN: 0 wins from 18 six-leg entries
  # is unsurprising on its own (about a 61% chance even at breakeven), and 25
  # four-leg entries settle little. The load-bearing evidence is the other
  # direction -- 2-leg and 3-leg have 284 and 99 entries behind them and both
  # clear their bar. batch_pickem reaches the same place by construction: its
  # sections build n_legs=2 and n_legs=3 and nothing larger.
  @sizes 2..3

  # batch_pickem/daily.py: _selected_plays(n=5) and MIN_TOP_PLAYS = 3.
  @top_n 5
  def top_n, do: @top_n
  @min_top_plays 3

  # Enough candidates per size that dropping overlaps still leaves a full
  # list. At the previous 5 per size, de-duplicating by player routinely
  # emptied the tail.
  @candidates_per_size 25

  # NOTHING IS BETTER THAN A LOSING BET.
  #
  # This pushed "Best play: -15.5% EV" with a 47.4% single, because it ranked
  # what was available and sent the top of the list regardless of whether the
  # top was worth having. On a quiet board -- between slates, or before
  # lineups fill in -- the best available play is routinely a bad one, and a
  # notification saying "Best play" is read as a recommendation, not as a
  # ranking.
  #
  # batch_pickem/daily.py has the same floor and an explicit
  # _no_plays_diagnosis for when nothing clears it. "Nothing worth betting" is
  # a real and useful answer; the push now gives it.
  @min_single_prob 0.50
  @min_parlay_ev 0.0

  # AN ENTRY CANNOT BE PLACED ONCE ITS EARLIEST LEG'S GAME STARTS, so the
  # binding time is the soonest-starting leg -- batch_pickem/daily.py's
  # `_apply_locks` drops these for the same reason.
  #
  # Found by diffing the two pushes on the same board: Elixir offered a 2-leg
  # tagged "[!! STARTED]". Labelling it was not enough; it was being ranked
  # and sent as a recommendation you could not act on.
  #
  # BoardLive.Board deliberately keeps `in_progress` rows because PrizePicks
  # and the books both price live, and that is right for the Live Board. It is
  # not right here: these entries are priced off a PRE-GAME devigged book line,
  # and the pick locks at first pitch regardless.
  @min_secs_to_lock 0

  # AND A LEG CANNOT BE WEEKS AWAY EITHER. batch_pickem/daily.py bounds this
  # with `_slate_cutoff()` -- local midnight two days out -- and records why:
  #
  #   "On 2026-09-01 that put UNDER Tre' Harris and UNDER Carnell Tate, both
  #    Sept-14 games, into every top play: they were the highest-probability
  #    legs on the board, so they became the partner for all three flashes at
  #    once. Such an entry ties the money up for two weeks, and a same-slate
  #    pair's measured lift says nothing about it."
  #
  # Elixir had no bound at all -- only "has it started yet" -- and the board
  # reaches a long way ahead. Measured 2026-09-21: 2,783 bettable props 2-7
  # days out and 425 beyond a week, the furthest on 2026-10-31. Nothing
  # stopped a 31 October leg from becoming the highest-probability partner in
  # tonight's entry.
  #
  # That last clause matters more since correlation landed: the lift in
  # `correlations_by_tier` was measured on SAME-GAME pairs. It is not a
  # statement about two legs six weeks apart.
  # TIGHTENED FROM TWO DAYS TO 24 HOURS, 2026-10-12, and the reason is the one
  # above taken one step further: the lift in `correlations_by_tier` was
  # measured on SAME-GAME pairs, and a pair 40 hours apart is no more the thing
  # that was measured than a pair six weeks apart. Measured on the live board
  # at 19:05 that day: 452 standard rows inside 24 hours, 60 in the 24-48 hour
  # band, 508 beyond 48. So the cap gives up about an eighth of the near pool
  # and shuts out a next-week tail bigger than the band between.
  #
  # Same number as batch_pickem.daily.BET_HORIZON_H, which is the batch
  # recommender's copy of this policy. Two definitions because two languages;
  # if one moves the other moves, and a test in each pins the value.
  #
  # NOT THE SAME THING AS Filters.to_game, which is the user narrowing the view
  # and may be any value up to this. This is the bound the recommender itself
  # will not cross, filter or no filter.
  @max_hours_ahead 24

  @doc false
  def max_hours_ahead, do: @max_hours_ahead

  @doc """
  `%{plays: [play], positive_count: n, single: leg | nil, generated_at: DateTime}`.

  `plays` is ranked best-first and shares no players. `positive_count` says
  how many of them are actually +EV, which is what separates "four real
  plays" from "nothing good, here is the least bad" -- the caller needs both
  numbers to write an honest title.

  An empty list rather than an error when the board is thin: "nothing worth
  sending" is a real answer.

  `filters` narrows what may be offered -- see
  BoardLive.Recommendations.Filters. It defaults to nothing narrowed, so
  every existing caller sees exactly what it saw before, and it is carried
  out on the result as `:filters` so `to_message/1` can say what the numbers
  were taken from.
  """
  def build(matches, n \\ @top_n, filters \\ Filters.default()) when is_list(matches) do
    ranked = ranked_plays(matches, max(n, @min_top_plays), filters)
    positive = Enum.filter(ranked, &(&1.ev > @min_parlay_ev))

    plays =
      if length(positive) >= @min_top_plays do
        Enum.take(positive, n)
      else
        # TOP UP RATHER THAN SEND NOTHING -- the batch's rule. An empty push
        # is indistinguishable from a broken one, and "here is the best
        # available, all of it under breakeven" is a genuinely different and
        # more useful message. Every topped-up entry is labelled wherever it
        # is rendered.
        positive ++ Enum.take(ranked -- positive, @min_top_plays - length(positive))
      end

    %{
      plays: plays,
      positive_count: length(positive),
      # THE SINGLE OBEYS `:to_game` AND NOTHING ELSE. `:legs` and
      # `:correlation` are statements about an ENTRY -- a lone leg has no
      # size and no pair -- so applying them here would silently blank the
      # "best single leg" line whenever a parlay filter was set, which reads
      # as "there is nothing good" rather than "you asked about parlays".
      single: best_single(Filters.legs(matches, filters)),
      filters: filters,
      generated_at: DateTime.utc_now()
    }
  end

  @doc false
  # Every entry to offer, best risk-adjusted first, sharing no player and no
  # flash leg.
  #
  # GREEDY, NOT FILTERED, and the difference is the whole list. Building every
  # parlay once and then discarding overlaps produced ONE entry: ParlayBuilder
  # combines only its top @default_top_k legs, so every candidate is drawn
  # from the same dozen players, and a 6-leg winner consumes half of them.
  # Removing the used players and asking again gives each round a fresh pool
  # to work with.
  #
  # Cheap despite the loop: each round is a fresh combination over ~12 legs,
  # and there are at most @top_n rounds.
  def ranked_plays(matches, n \\ @top_n, filters \\ Filters.default()) do
    # FLASH LEGS JOIN HERE, not through the matcher. No book quotes a promo
    # line, so BoardLive.Matcher never emits one and the pool could never
    # contain it -- which is why batch_pickem's +53% top play had no Elixir
    # counterpart at all. See BoardLive.Recommendations.Flash.
    legs = (matches |> Correlation.best_leg_per_player()) ++ Flash.legs()

    # DROP LOCKED LEGS BEFORE BUILDING, not after.
    #
    # ParlayBuilder truncates to its top @default_top_k legs BY EDGE, so
    # rejecting locked entries afterwards is far too late: if those twelve
    # happen to be locked, every candidate it produces is locked, all of them
    # are thrown away, and the greedy loop stops on the first round.
    #
    # Measured on a real evening board: 268 unlocked legs across 113 distinct
    # teams, and the shortlist returned NOTHING -- because the highest-edge
    # legs were all from games already underway, which is exactly what you
    # would expect late in a slate. Same shape as the single's filter-then-
    # select bug, in the half that was not fixed with it.
    take_rounds(
      legs
      |> playable()
      # RE-CHECK THE BOARD, because Universe is a pool and not a snapshot. A
      # match held since 17:06 can describe a row that PrizePicks has since
      # moved to another tier, and recommending the old side is the bug reported
      # three times running. See reject_moved_rows/2.
      |> reject_moved_rows()
      |> Enum.reject(&(leg_locked?(&1) or too_far_ahead?(&1)))
      # The user's own hour cap, applied in the same place and for the same
      # reason as @max_hours_ahead above: before the builder truncates.
      |> Filters.legs(filters),
      n,
      [],
      filters
    )
  end

  defp take_rounds(_legs, 0, acc, _filters), do: Enum.reverse(acc)

  defp take_rounds(legs, n, acc, filters) do
    best =
      [
        legs: legs,
        sizes: Filters.sizes(filters, @sizes),
        limit_per_size: @candidates_per_size
      ]
      |> then(&ParlayBuilder.possible_parlays([], &1))
      |> Enum.reject(&locked?/1)
      # FILTER, THEN SELECT. Rejecting after `max_by` would take the best
      # entry, discover it is not the kind asked for, and return nothing --
      # while dozens of qualifying entries sat behind it. That exact
      # inversion has cost this app a whole push twice.
      |> Enum.filter(&Filters.keep_play?(&1, filters))
      |> Enum.max_by(&(&1.ranked_ev || &1.ev), fn -> nil end)

    case best do
      nil ->
        Enum.reverse(acc)

      play ->
        used = MapSet.new(play.legs, & &1.player)
        remaining = Enum.reject(legs, &MapSet.member?(used, &1.player))
        take_rounds(remaining, n - 1, [play | acc], filters)
    end
  end

  @doc false
  def dedupe_by_player(plays) do
    {kept, _players, _flash} =
      Enum.reduce(plays, {[], MapSet.new(), MapSet.new()}, fn play, {kept, players, flash} ->
        names = MapSet.new(play.legs, & &1.player)
        flashes = play.legs |> Enum.filter(&Map.get(&1, :flash?)) |> MapSet.new(& &1.player)

        cond do
          not MapSet.disjoint?(names, players) ->
            {kept, players, flash}

          not MapSet.disjoint?(flashes, flash) ->
            {kept, players, flash}

          true ->
            {[play | kept], MapSet.union(players, names), MapSet.union(flash, flashes)}
        end
      end)

    Enum.reverse(kept)
  end

  defp best_single([]), do: nil

  defp best_single(matches) do
    matches
    |> Correlation.best_leg_per_player()
    |> playable()
    # THE SINGLE IS A SEPARATE PATH and needs the same board re-check as the
    # parlays. It does not run through ranked_plays/3, so screening only there
    # left the headline bet -- the most prominent line in the whole push -- still
    # able to name a row PrizePicks had moved to another tier. Caught by
    # MovedRowWiringTest, which failed on exactly this after the parlay half was
    # already fixed.
    |> reject_moved_rows()
    # Ranked the same way the Recommendations tab ranks, so the phone and the
    # screen never disagree about what the best play is. Before this the tab
    # led with the softest line while the push led with the biggest book edge,
    # which are different rows.
    #
    # Trust now breaks the tie before edge does, so a corroborated leg leads
    # over an equally-displaced lone quote. See BoardLive.Consensus.
    # FILTER, THEN SELECT -- and the order is the whole thing.
    #
    # This applied the floor AFTER max_by, so it picked the single softest
    # line on the board and then discarded it if that one leg happened to
    # sit under a coinflip -- returning NOTHING while 207 other legs cleared
    # the bar. Pressing the push button answered "only a coinflip" on a board
    # with 45% of its legs above one.
    |> Enum.filter(&worth_betting?/1)
    |> Enum.max_by(&{Map.get(&1, :line_edge, 0.0), trust(&1), &1.edge}, fn -> nil end)
  end

  # A leg whose probability is under even money is a losing bet however soft
  # the line looks.
  #
  # `prob` is a FLOOR when the lines differ, so this is deliberately strict:
  # a leg is kept only if it clears a coinflip on the number we can actually
  # defend, never on the higher one monotonicity implies but cannot pin down.
  # Malik Washington Over 0.5 Receptions floors at 0.4694 against a book line
  # of 3.5 -- his true chance of one catch is far higher, but this app cannot
  # say how much higher, and a push is not the place to bet on an inference.
  # The leg immediately behind it (David Njoku, floor 0.5548, line 80% softer)
  # is both defensible AND heavily displaced, which is the better
  # recommendation anyway.
  defp worth_betting?(leg) do
    (Map.get(leg, :prob) || 0.0) > @min_single_prob and not leg_locked?(leg) and
      not too_far_ahead?(leg)
  end

  @doc false
  # An entry locks with its EARLIEST leg.
  def locked?(play), do: Enum.any?(play.legs, &leg_locked?/1)

  # A nil countdown is NOT locked: a board row with no start time is a gap in
  # the data, and silently dropping those would shrink the pool for a reason
  # unrelated to whether the game has started.
  # Beyond the betting horizon -- see @max_hours_ahead. nil is NOT too far: a
  # missing start time is a gap in the data, and dropping legs for it would
  # shrink the pool for a reason unrelated to when the game is.
  defp too_far_ahead?(leg) do
    case Map.get(leg, :secs_to_game) do
      s when is_number(s) -> s > @max_hours_ahead * 3_600
      _ -> false
    end
  end

  defp leg_locked?(leg) do
    case Map.get(leg, :secs_to_game) do
      s when is_number(s) -> s <= @min_secs_to_lock
      _ -> false
    end
  end

  defp trust(leg), do: Consensus.trust_weight(Map.get(leg, :confidence, "LOW"))

  @doc false
  # KNOWN SCRATCHES DO NOT GET PUSHED AT ALL. On screen an unconfirmed leg is
  # worth showing with a warning, because you can look at it and decide. On a
  # lock screen it is a recommendation, and recommending a player who is not
  # in tonight's posted lineup is recommending a void.
  #
  # :unconfirmed is only ever set where lineups are actually published and the
  # player is absent from them -- never for a league with no feed, and never
  # before the day's lineups post. So this drops known scratches and nothing
  # else. Filtered rather than de-rated: there is no edge large enough to make
  # a leg that cannot be graded worth taking.
  def playable(legs) do
    Enum.reject(legs, &(Map.get(&1, :lineup) == :unconfirmed))
  end

  @doc """
  Drop legs whose board row has MOVED since the match was made.

  REPORTED THREE TIMES, and the first two fixes could not have worked. The
  complaint each time was that the app recommends a demon or goblin on a side
  PrizePicks will not accept -- "it told me to bet the under on a demon", "it
  keeps telling me to bet the over on goblins", and then "still giving my demons
  and goblins to bet the opposite way".

  What was actually happening, measured on the live node 2026-10-02:
  BoardLive.Recommendations.Universe is an ACCUMULATING pool -- 5,969 matches
  held as `:ets.tab2list` -- and a match is a snapshot of one quote against one
  board row at one instant. PrizePicks moves rows between tiers through the day;
  that is what a demon IS, a line moved against you. The pool kept the stale
  snapshot and the shortlist ranked it hours later with the tier and side that
  were true then.

      Universe:    Hampus Lindholm Points 0.5  tier "standard"  at 22:06:03Z
      live board:  Hampus Lindholm Points 0.5  tier "demon", wager_sides "over"
      pushed:      UNDER 0.5 Points

  Same shape for Kyle Connor Points 0.5 (now goblin/over, pushed Over) and Kalif
  Raymond Receptions 3.5 (now demon). For all three there is no longer ANY
  standard row at that number, so Matcher.match/3 would refuse them outright
  today -- the leg only exists because it was legal when it was built.

  WHY THE EARLIER FIXES MISSED IT. Matcher.reject_untakeable_side/2 runs at MATCH
  time against the row as it was then, so a row that flips afterwards is invisible
  to it. tier_tag/1 reads the current board, but only to annotate the push -- it
  names the collision, it does not refuse the bet. This is the missing third
  check: the row has to still be takeable at RECOMMENDATION time, which is the
  only moment that matches when the bet is actually placed.

  Rows are looked up fresh from BoardLive.Board, and a leg is dropped when the
  row has vanished from that number, its tier is no longer one the matcher is
  configured to accept, or its current `wager_sides` refuses the leg's side.

  Flash legs are exempt: a promo is over-only by construction and has no book
  quote, so BoardLive.Recommendations.Flash builds it straight from the row that
  is on the board right now and there is no staleness to check.
  """
  def reject_moved_rows(legs, tiers \\ nil) do
    Enum.reject(legs, &moved?(&1, tiers || live_tiers()))
  end

  @doc """
  reject_moved_rows/2 for raw MATCHES rather than built legs -- what the
  Recommendations TAB ranks.

  The push ran this check and the tab did not, so the two disagreed in the
  worst direction: the screen kept offering the row the phone had already
  dropped. 2026-10-15, George Kittle Receptions 5.5 was the tab's top pick as
  standard after PrizePicks last listed it standard at 20:25 and relisted that
  number as a demon at 21:04 -- held for up to Universe's 3 hours.

  A match names its side `pp_side` and its promo flag `pp_flash`, where a leg
  says `side` and `flash?`; the side falls back the way top_recommendations
  does, so the side checked is the side shown.
  """
  def reject_moved_matches(matches, tiers \\ nil) do
    tiers = tiers || live_tiers()
    Enum.reject(matches, &moved?(as_leg(&1), tiers))
  end

  defp as_leg(m) do
    side =
      Map.get(m, :pp_side) ||
        if((Map.get(m, :fair_prob_over) || 0) >= (Map.get(m, :fair_prob_under) || 0),
          do: "Over",
          else: "Under"
        )

    m
    |> Map.put(:side, side)
    |> Map.put(:flash?, Map.get(m, :pp_flash, false))
  end

  # The filter the matcher is ACTUALLY running, not the compiled-in default --
  # demon and goblin can be switched on from the Control tab, and this check
  # must not quietly veto a choice made there. Falls back to the default when
  # the Matcher is not running, which is the case in most tests.
  defp live_tiers do
    MapSet.new(BoardLive.Matcher.tier_filter())
  rescue
    _ -> MapSet.new(BoardLive.Matcher.default_tiers())
  catch
    :exit, _ -> MapSet.new(BoardLive.Matcher.default_tiers())
  end

  defp moved?(leg, tiers) do
    cond do
      Map.get(leg, :flash?, false) ->
        false

      # NO ROWS FOR THIS PLAYER AT ALL means the question cannot be answered,
      # not that the answer is no. The Board is an ETS table owned by another
      # process: during a reload, before the first scrape, or in any test that
      # never started it, every lookup comes back empty. Dropping on that would
      # silently empty every push -- a far worse failure than the one being
      # fixed, and indistinguishable from a quiet board. The reported bug has
      # the player present and the ROW moved, which is caught below.
      player_rows(leg) == [] ->
        false

      # Same reasoning, one case narrower: without a line there is nothing to
      # look the row up BY, so this is unverifiable rather than moved. It should
      # not arise -- the matcher takes pp_line straight from row.line_score --
      # which is exactly why it must not be the thing that empties a push.
      is_nil(Map.get(leg, :pp_line)) ->
        false

      true ->
        case current_row(leg) do
          nil -> true
          row -> not acceptable?(row, leg, tiers)
        end
    end
  end

  defp player_rows(leg) do
    case Map.get(leg, :player) do
      nil ->
        []

      player ->
        player |> BoardLive.Names.name_key() |> BoardLive.Board.rows_for()
    end
  rescue
    _ -> []
  end

  # The board row this leg would actually be placed against: same player, same
  # stat, same NUMBER. Line is part of the identity -- a standard 3.5 and a
  # demon 5.5 are different offers, and matching on player and stat alone would
  # let a row at another number vouch for this one.
  defp current_row(leg) do
    market = Map.get(leg, :market)
    line = Map.get(leg, :pp_line)

    if is_nil(line) do
      nil
    else
      Enum.find(player_rows(leg), fn r ->
        Map.get(r, :stat_type) == market and Map.get(r, :line_score) == line
      end)
    end
  end

  defp acceptable?(row, leg, tiers) do
    tier = Map.get(row, :tier)
    takeable = Map.get(row, :wager_sides)
    side = Map.get(leg, :side)

    tier in tiers and takeable_side?(takeable, side)
  end

  # Mirrors Matcher.reject_untakeable_side/2 deliberately: 1,873 standard rows
  # carry a NULL `wager_sides`, and treating that absence as a refusal would
  # throw away real bets. A missing field is "unknown", not "no".
  defp takeable_side?(takeable, _side) when takeable in [nil, "", "under_or_over"],
    do: true

  defp takeable_side?("over", "Over"), do: true
  defp takeable_side?("under", "Under"), do: true
  defp takeable_side?(_takeable, _side), do: false

  @doc """
  The shortlist as (title, body) for a notification.

  Plain text and narrow: this is read on a lock screen, so every line has to
  survive being truncated and still mean something.
  """
  def to_message(%{plays: [], single: nil} = shortlist) do
    # THE FILTER IS THE FIRST THING TO SAY WHEN THERE IS NOTHING. "Nothing
    # clears a coinflip" and "nothing clears a coinflip WITHIN 3 HOURS" are
    # different findings, and a push that gives the first when the second is
    # true sends someone to check a board that is actually fine.
    {"No plays worth sending",
     "Nothing on the board currently clears a coinflip after devigging.
" <>
       "That is a real answer, not a failure: on a quiet board the best
" <>
       "available play is routinely a losing one." <> filter_note(shortlist)}
  end

  def to_message(%{plays: plays} = shortlist) do
    positive = Map.get(shortlist, :positive_count, length(plays))

    header =
      if positive == 0 and plays != [],
        do: ["!! NOTHING IS +EV RIGHT NOW -- best available only, all under breakeven.", ""],
        else: []

    # AT THE TOP, NOT BURIED WITH THE CAVEATS. This changes what the entries
    # below ARE -- they are the best of a narrowed board, not the best of the
    # board -- so it has to be read before them, not after.
    scope =
      case Filters.describe(Map.get(shortlist, :filters) || Filters.default()) do
        nil -> []
        note -> ["[filtered: #{note}]", ""]
      end

    blocks =
      plays
      |> Enum.with_index(1)
      |> Enum.flat_map(&play_block/1)

    single = single_line(Map.get(shortlist, :single))

    # THE CAVEAT TRAVELS WITH THE NUMBERS. Every EV here multiplies each leg's
    # own devigged probability, so it assumes the legs are independent and is
    # not a measured joint rate. On screen that warning sits in the tab; in a
    # push there is no surrounding page to carry it, and an EV with no caveat
    # reads as a promise.
    body =
      (scope ++
         header ++
         blocks ++
         if(single, do: ["" | single], else: []) ++
         [
           "",
           quote_note(plays),
           "EV assumes independent legs (not a measured joint rate).",
           ">= means the PrizePicks line is softer than the book's, so the",
           "true probability is at least that and likely higher.",
           "Lines move -- re-check before entering."
         ])
      |> List.flatten()
      |> Enum.join("
")

    {title(plays, positive), body}
  end

  defp filter_note(shortlist) do
    case Filters.describe(Map.get(shortlist, :filters) || Filters.default()) do
      nil -> ""
      note -> "\n\nNote that this was filtered: #{note}. The unfiltered board may have plays."
    end
  end

  # ONE ENTRY, in batch_pickem/daily.py's own shape: rank, confidence, EV, the
  # size, the multiplier to verify, when it locks, then the legs.
  # ONE LINE, not one per entry: the quote spread is a property of the app,
  # not of any single play, and a lock screen has no room to repeat it.
  defp quote_note(plays) do
    plays
    |> Enum.map(& &1.size)
    |> Enum.uniq()
    |> Enum.map(&Quotes.variance_note/1)
    |> Enum.reject(&is_nil/1)
    |> case do
      [] -> []
      notes -> ["", "Quotes vary -- " <> Enum.join(notes, "; ") <> "."]
    end
  end

  defp play_block({p, i}) do
    under = if (p.ev || 0.0) > @min_parlay_ev, do: "", else: "  [UNDER BREAKEVEN]"

    head =
      "##{i}  [#{Map.get(p, :confidence, "LOW")}]  #{pct(p.ev)} EV  |  " <>
        "#{p.size}-leg  |  need #{mult(needed(p))}+#{lock_tag(p)}#{under}"

    legs =
      Enum.map(p.legs, fn l ->
        "  - #{l.player} #{l.side} #{l.pp_line} #{l.market}" <>
          "#{flash_tag(l)}#{leg_evidence(l)}"
      end)

    conc =
      case Map.get(p, :concentrated_players, []) do
        [] -> []
        names -> ["  [!] same player twice: #{Enum.join(names, ", ")}"]
      end

    [head] ++ legs ++ conc ++ [""]
  end

  # HOW LONG YOU HAVE. A play you read after the line locks is not a play, and
  # a push is read at an unpredictable delay -- batch_pickem prints the same
  # tag for the same reason.
  defp lock_tag(p) do
    case p.legs |> Enum.map(&Map.get(&1, :secs_to_game)) |> Enum.reject(&is_nil/1) do
      [] ->
        ""

      secs ->
        m = div(Enum.min(secs), 60)

        cond do
          m <= 0 ->
            "   [!! STARTED]"

          m <= 15 ->
            "   [!! LOCKS IN #{m}m -- verify the line is still live]"

          m < 180 ->
            "   [locks in #{m}m]"

          true ->
            "   [locks in #{div(m, 60)}h#{String.pad_leading(to_string(rem(m, 60)), 2, "0")}m]"
        end
    end
  end

  defp leg_evidence(l) do
    n = Map.get(l, :n_books, 1)
    books = if n == 1, do: "1 book", else: "#{n} books"
    "  (#{Map.get(l, :confidence, "LOW")}, #{books}#{tier_tag(l)}#{lineup_tag(l)}#{dnp_tag(l)})"
  end

  # CAN THIS LEG VOID because the player never plays? Only for leagues that do
  # not confirm participation -- see BoardLive.Recommendations.Dnp. A
  # did-not-play refunds rather than loses, but it re-prices the whole entry a
  # size down, which is not the outcome the EV beside it describes.
  # THE BAR IS THE QUOTE YOU WILL ACTUALLY GET, not the published one.
  #
  # `p.multiplier` is BoardLive.Payouts' table -- 6.0x for a 3-pick. Real
  # entries were quoted 5.5x often enough that pricing against 6.0x
  # understates the breakeven (16.7% against a true 18.2%) in the confident
  # direction. See BoardLive.Recommendations.Quotes.
  defp needed(p), do: Quotes.conservative_multiplier(p.size) || p.multiplier

  defp dnp_tag(l) do
    case Dnp.note(Map.get(l, :league), Map.get(l, :n_books)) do
      "" -> ""
      note -> ", #{note}"
    end
  end

  # THE TITLE IS THE PART MOST PUSHES ARE JUDGED BY -- often the only part
  # read. batch_pickem leads with the COUNT of +EV plays and the best EV, so
  # a glance distinguishes "four real plays" from "nothing, here is the least
  # bad". Naming one player looked the same either way.
  defp title([], _), do: "No plays worth sending"

  defp title([best | _] = plays, 0),
    do: "No +EV right now (#{length(plays)} shown, best #{pct(best.ev)})"

  defp title([best | _], positive),
    do: "#{positive} +EV play(s), best #{pct(best.ev)} on a #{best.size}-leg"

  defp single_line(nil), do: nil

  defp single_line(l) do
    # ">= 52%", not "52% fair", whenever the PrizePicks line differs from the
    # book's. The number IS a floor there (see Matcher.put_pp_view/5), and a
    # push has no surrounding page to explain that -- "52% fair" on a lock
    # screen reads as a measurement of the line being offered.
    soft = Map.get(l, :line_edge, 0.0)
    prob = if soft > 0, do: ">=#{pct(l.prob)}", else: "#{pct(l.prob)} fair"
    softer = if soft > 0, do: "  (PP line #{pct(soft)} softer)", else: ""

    [
      # NOT an entry: PrizePicks needs two picks minimum, so this is the best
      # single LEG to build around, not something placeable on its own. Kept
      # because it is the most useful thing on a board too thin to make a
      # good entry from.
      "BEST SINGLE LEG (not placeable alone)",
      "  #{l.player} (#{l.team})#{flash_tag(l)} #{l.side} #{l.pp_line} #{l.market} -- #{prob}#{softer}",
      "  #{evidence(l)}"
    ]
  end

  # HOW MANY BOOKS STAND BEHIND THIS, on the notification itself. A push has
  # no surrounding page, so "62%" with nothing beside it reads as a
  # measurement whether one book said it or seven agreed. The line that got
  # this app into trouble -- underdog alone quoting 0.5 for a pitcher's
  # strikeouts -- would now print "1 book (LOW)" instead of passing as fact.
  defp evidence(l) do
    n = Map.get(l, :n_books, 1)
    conf = Map.get(l, :confidence, "LOW")
    books = if n == 1, do: "1 book", else: "#{n} books"
    rejected = Map.get(l, :rejected_books, [])

    dropped =
      if rejected == [],
        do: "",
        else: "  [ignored #{Enum.join(rejected, ", ")} -- off consensus]"

    "#{conf} -- #{books}#{tier_tag(l)}#{lineup_tag(l)}#{dropped}"
  end

  # A SCRATCHED PLAYER IS NOT A BAD BET, IT IS NOT A BET. The leg voids and
  # the entry re-prices a size down -- a different outcome from the one the
  # EV above describes. Only MLB can say this; :unknown (every other league,
  # and MLB before lineups post) prints nothing rather than implying either
  # answer.
  defp lineup_tag(l) do
    case Map.get(l, :lineup) do
      :unconfirmed -> ", NOT IN LINEUP"
      _ -> ""
    end
  end

  # A flash line is SINGLE-USE: PrizePicks allows one discounted entry, so
  # two flash legs in one push is a play that cannot be placed twice.
  defp flash_tag(l), do: if(Map.get(l, :flash?), do: "  [FLASH]", else: "")

  # WHICH OF THE OFFERS AT THIS NUMBER, because there is often more than one.
  #
  # Reported 2026-10-01 as "why does Elixir keep telling me to bet the over on
  # goblins". It was not: the tier filter is standard-only and was verified so.
  # The push was SILENT about which offer it meant.
  #
  # PrizePicks lists the same player, stat and LINE NUMBER as separate
  # projections at different tiers. Justin Stevenson Receptions 4.5 exists twice
  # today -- projection 15354938 `standard, under_or_over` and 15356323 `goblin,
  # over`. The push printed "Over 4.5 Receptions" and in the app you find two
  # entries at 4.5, one of them wearing a goblin icon. Measured on today's
  # board: 140 (player, stat, line) triples carry more than one tier, 71 of them
  # a goblin beside the standard.
  #
  # Tapping the goblin is a worse bet at IDENTICAL risk -- the same number for a
  # reduced payout -- so the ambiguity costs money in the one direction a reader
  # cannot detect from the push.
  #
  # Hiding "standard" was deliberate and wrong for exactly the reason it looked
  # right: it IS the common case, and the one thing the reader needs is "take the
  # plain one, not the goblin at the same number". So the tier is named whenever
  # another tier shares the line, and still omitted when there is nothing to
  # confuse it with.
  defp tier_tag(l) do
    case Map.get(l, :tier) do
      nil ->
        ""

      tier ->
        case other_tiers_at_this_line(l) do
          [] when tier == "standard" -> ""
          [] -> ", #{tier}"
          # ASCII ONLY. This string reaches an ntfy push and a Windows console,
          # and a single non-Latin-1 character in this file has twice taken a run
          # down with UnicodeEncodeError after it had already written the report
          # ("Laura Juskaite", 2026-08-25; a U+0117 name, 2026-09-20). An em dash
          # here would be the same bug in a new place.
          others -> ", take the #{tier} -- NOT the #{Enum.join(others, "/")} at this number"
        end
    end
  end

  # The OTHER tiers PrizePicks lists at this same player, stat and line number.
  #
  # Named rather than counted, because "another tier shares this line" does not
  # tell the reader what to avoid and "NOT the goblin" does. The goblin is the
  # dangerous one: same number, reduced payout, so taking it is strictly worse at
  # identical risk.
  #
  # Reads BoardLive.Board's ETS table directly and returns [] rather than raising
  # when it is absent: `rows_for/1` is a bare :ets.lookup, so a caller in a
  # process that never started the Board -- a test, a mix task -- would otherwise
  # crash the whole shortlist to annotate one leg. A missing annotation is
  # cosmetic; a crash is not.
  defp other_tiers_at_this_line(l) do
    player = Map.get(l, :player)
    market = Map.get(l, :market)
    line = Map.get(l, :pp_line)
    tier = Map.get(l, :tier)

    if is_nil(player) or is_nil(line) do
      []
    else
      player
      |> BoardLive.Names.name_key()
      |> BoardLive.Board.rows_for()
      |> Enum.filter(fn r ->
        Map.get(r, :stat_type) == market and Map.get(r, :line_score) == line and
          Map.get(r, :tier) != tier
      end)
      |> Enum.map(&Map.get(&1, :tier))
      |> Enum.reject(&is_nil/1)
      |> Enum.uniq()
      |> Enum.sort()
    end
  rescue
    _ -> []
  end

  defp pct(nil), do: "?"
  defp pct(v) when is_number(v), do: "#{Float.round(v * 100, 1)}%"
  defp mult(nil), do: "?x"
  defp mult(v) when is_number(v), do: "#{Float.round(v * 1.0, 2)}x"
end
