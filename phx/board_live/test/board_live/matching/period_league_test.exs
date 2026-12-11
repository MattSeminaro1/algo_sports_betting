defmodule BoardLive.PeriodLeagueTest do
  @moduledoc """
  A first-quarter line is not a soft full-game line.

  PrizePicks lists period markets as their own leagues -- NFL1H, NFL1Q,
  NFL2H, CFB1H -- while the stat name stays "Receptions". BoardLive.MarketMap
  keys on the stat alone, so a first-QUARTER prop matched happily against a
  book quoting the FULL GAME:

      Malik Washington  NFL1Q receptions  pp 0.5  vs  book 3.5
      (caesars, draftkings, fanduel, hardrock, sleeper and underdog, all 3.5)

  line_edge came out 0.857 -- the largest on the board -- and monotonicity
  then "floored" P(over 0.5 in one quarter) at P(over 3.5 across four). Those
  are different quantities, so the floor guarantees nothing. Worse, these
  sorted FIRST precisely because the mismatch was biggest: one of them
  suppressed an entire push earlier the same day.

  batch_pickem is immune by omission -- NFL1H and NFL1Q are absent from its
  LEAGUES map, so it never prices them. These tests make that decision
  explicit here rather than accidental.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Matcher

  defp row(league) do
    %{
      player: "Malik Washington",
      player_team: "MIA",
      league: league,
      stat_type: "Receptions",
      tier: "standard",
      line_score: 0.5,
      base_line_score: 0.5,
      is_discounted: false,
      flash?: false,
      start_time: nil
    }
  end

  defp quote_ do
    %{
      player: "Malik Washington",
      market: "player_receptions",
      line: 3.5,
      over_american: -110,
      under_american: -110,
      book: "fanduel",
      sport: "americanfootball_nfl"
    }
  end

  test "a first-quarter prop does not match a full-game quote" do
    assert Matcher.match(quote_(), [row("NFL1Q")]) == nil
  end

  test "first-half and second-half are excluded too" do
    assert Matcher.match(quote_(), [row("NFL1H")]) == nil
    assert Matcher.match(quote_(), [row("NFL2H")]) == nil
    assert Matcher.match(quote_(), [row("CFB1H")]) == nil
  end

  # The full-game league must still match, or this guard would silently
  # delete the ordinary board along with the period markets.
  test "the full-game league still matches" do
    m = Matcher.match(quote_(), [row("NFL")])

    refute is_nil(m), "the guard removed ordinary NFL props"
    assert m.pp_line == 0.5
    assert m.book_line == 3.5
  end

  test "MLB and other leagues are untouched" do
    for league <- ~w(MLB CFB NBA WNBA SOCCER) do
      refute Matcher.period_league?(row(league)),
             "#{league} was mistaken for a period market"
    end
  end

  # Anchored at the END, so a league merely CONTAINING a digit-letter pair is
  # not caught. "R6" is an esports league, not a sixth period.
  test "the pattern is anchored and does not over-match" do
    refute Matcher.period_league?(row("R6"))
    refute Matcher.period_league?(row("CS2"))
    refute Matcher.period_league?(row("Dota2"))
    assert Matcher.period_league?(row("NFL1Q"))
  end

  test "a missing league is not treated as a period market" do
    refute Matcher.period_league?(%{})
    refute Matcher.period_league?(%{league: nil})
  end

  # -------------------------------------------------------------------------
  # HOCKEY NUMBERS ITS PERIODS, added 2026-09-29 with icehockey_nhl's
  # subscription in BoardLive.ParlaySupervisor. `\d(H|Q)$` was written when NFL
  # and CFB were the only streamed leagues with period markets, so it encoded
  # "period" as the two letters those two happened to use. NHL1P and NHL2P
  # carry stat names BYTE-IDENTICAL to full-game NHL -- measured on the
  # 2026-09-29 board: "Shots On Goal" 105 rows, "Points" 67, "Goals" 39,
  # "Goalie Saves" 36 -- so subscribing NHL without widening the guard would
  # have reintroduced the Malik Washington bug in a new sport.
  # -------------------------------------------------------------------------
  defp nhl_row(league, stat \\ "Shots On Goal", line \\ 0.5) do
    %{
      player: "Kevin Lankinen",
      player_team: "VAN",
      league: league,
      stat_type: stat,
      tier: "standard",
      line_score: line,
      base_line_score: line,
      is_discounted: false,
      flash?: false,
      start_time: nil
    }
  end

  defp nhl_quote(market \\ "player_shots_on_goal", line \\ 2.5) do
    %{
      player: "Kevin Lankinen",
      market: market,
      line: line,
      over_american: -110,
      under_american: -110,
      book: "fanduel",
      sport: "icehockey_nhl"
    }
  end

  test "an NHL period prop does not match a full-game quote" do
    assert Matcher.match(nhl_quote(), [nhl_row("NHL1P")]) == nil
    assert Matcher.match(nhl_quote(), [nhl_row("NHL2P")]) == nil
  end

  test "NHL1P and NHL2P are recognised as period leagues" do
    assert Matcher.period_league?(nhl_row("NHL1P"))
    assert Matcher.period_league?(nhl_row("NHL2P"))
    # The shape generalises rather than being two hardcoded strings -- a third
    # period turning up on the board must not need another commit.
    assert Matcher.period_league?(nhl_row("NHL3P"))
  end

  # The point of the whole change: NHL full-game rows must still match, or
  # subscribing the sport buys nothing.
  test "full-game NHL still matches, on every stat the change mapped" do
    for {market, stat} <- [
          {"player_shots_on_goal", "Shots On Goal"},
          {"player_goals", "Goals"},
          {"player_points", "Points"},
          {"player_assists", "Assists"},
          {"player_blocked_shots", "Blocked Shots"},
          {"player_total_saves", "Goalie Saves"}
        ] do
      m = Matcher.match(nhl_quote(market), [nhl_row("NHL", stat)])

      refute is_nil(m), "the guard or the map removed ordinary NHL #{stat} props"
      assert m.league == "NHL"
      assert m.market == stat
    end
  end

  # -------------------------------------------------------------------------
  # SEASON-LONG LINES, the same units bug pointing the other way. NHLSZN
  # carries "Points" at 57.5-128.5 against a single-game quote of 0.5, and 156
  # of its 175 rows are `standard`, so the default tier filter does not screen
  # them. Enum.min_by on |line_score - quote.line| hides this whenever the
  # player also has a full-game row; 22 of 45 NHLSZN "Points" rows had no
  # full-game sibling on the 2026-09-29 board, and for those it does not hide.
  # -------------------------------------------------------------------------
  test "a season-long total does not match a single-game quote" do
    assert Matcher.match(nhl_quote("player_points", 0.5), [nhl_row("NHLSZN", "Points", 84.5)]) ==
             nil
  end

  test "season leagues are recognised across every sport that has one" do
    for league <- ~w(NHLSZN NFLSZN NBASZN) do
      assert Matcher.period_league?(row(league)),
             "#{league} season totals would be matched against a single game"
    end
  end

  # NFLSZN is the live one: NFL is streamed today, and NFLSZN's stat names
  # ("Receiving Yards", "Pass Yards" at 3499.5-3999.5, "Pass TDs" at
  # 19.5-29.5) are already in BoardLive.MarketMap. It has never produced a bad
  # match only because all 47 of its rows are demon or goblin and
  # @default_tiers admits neither -- luck, not a guard. Asserted at `standard`
  # so the test does not rest on that luck.
  test "a season-long NFL total is rejected even at standard tier" do
    season = %{row("NFLSZN") | stat_type: "Pass Yards", line_score: 3999.5, tier: "standard"}

    game_quote = %{
      player: "Malik Washington",
      market: "player_passing_yards",
      line: 248.5,
      over_american: -110,
      under_american: -110,
      book: "fanduel",
      sport: "americanfootball_nfl"
    }

    assert Matcher.match(game_quote, [season]) == nil
  end

  # NO CURRENTLY-MATCHING LEAGUE MAY CHANGE BEHAVIOUR. Every league on the
  # 2026-09-29 board that is NOT a period or season market, pinned by name --
  # this is the regression guard for widening the regex, and the reason `SZN`
  # is anchored and `P` is required to follow a digit.
  test "widening the guard did not catch any full-game league" do
    full_game =
      ~w(BAD BOXING CFB CS2 DARTS Dota2 HANDBALL KBO LoL MLB MLBLIVE NBA NFL NHL NPB
         PGA SOCCER SPECIALS TENNIS UFC VAL WNBA)

    for league <- full_game do
      refute Matcher.period_league?(row(league)),
             "#{league} was mistaken for a period or season market"
    end
  end

  # The letters are only periods when a NUMBER precedes them, which is what
  # keeps "PGA", "VAL" and a bare trailing P from being caught.
  test "a trailing letter without a digit is not a period" do
    refute Matcher.period_league?(row("PGA"))
    refute Matcher.period_league?(row("NHLP"))
    refute Matcher.period_league?(row("P"))
    refute Matcher.period_league?(row("SZN2"))
  end
end
