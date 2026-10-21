defmodule BoardLiveWeb.DashboardLiveTest do
  @moduledoc """
  Proves the GenServer -> PubSub -> LiveView wire without needing a real
  browser: Phoenix.LiveViewTest runs an actual LiveView process in-memory and
  lets us push a PubSub broadcast at it directly, on the same "board:ticks"
  topic BoardLive.ParlaySocket publishes to for real.
  """
  use BoardLiveWeb.ConnCase, async: true
  import Phoenix.LiveViewTest

  test "starts on the live tab at zero ticks", %{conn: conn} do
    {:ok, view, html} = live(conn, "/")
    assert html =~ "Live Board (0)"
    assert html =~ "waiting for the first tick"
    assert has_element?(view, "button", "Matched Props (0)")
  end

  test "a broadcast tick updates the rendered table with no page reload", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    fake_quote = %{
      id: 1,
      player: "Test Player",
      sport: "basketball_nba",
      market: "points",
      line: 25.5,
      over_american: -115,
      under_american: 105,
      book: "testbook",
      at: DateTime.utc_now()
    }

    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.ParlaySocket.topic(),
      {:tick, fake_quote}
    )

    html = render(view)
    # An exact count is safe here: BoardLive.ParlaySocket isn't started in
    # the test env (:start_parlay_stream is false), and BoardLive.Replay
    # (which used to tick synthetically once a second in every env,
    # including tests) was removed outright 2026-09-15 -- nothing else
    # broadcasts to this topic, so this broadcast is the only tick.
    assert html =~ "Live Board (1)"
    assert html =~ "Test Player"
    assert html =~ "testbook"
    # -115 / +105: the odds column, and the explicit + sign on plus money so
    # it can't be misread as another negative number.
    assert html =~ "-115"
    assert html =~ "+105"
    assert html =~ "basketball_nba"
  end

  test "tick times render in America/Chicago, not UTC", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.ParlaySocket.topic(),
      {:tick,
       %{
         id: 1,
         player: "Clock Player",
         sport: "baseball_mlb",
         market: "hits",
         line: 0.5,
         over_american: -110,
         under_american: -110,
         book: "testbook",
         at: ~U[2026-09-17 06:46:05Z]
       }}
    )

    html = render(view)
    assert html =~ "At (CT)"
    assert html =~ "01:46:05"
    refute html =~ "06:46:05"
  end

  test "the stream filter narrows Live Board to one sport and back to all", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    nba_quote = %{
      id: 1,
      player: "NBA Player",
      sport: "basketball_nba",
      market: "points",
      line: 20.5,
      over_american: -110,
      under_american: -110,
      book: "testbook",
      at: DateTime.utc_now()
    }

    mlb_quote = %{nba_quote | id: 2, player: "MLB Player", sport: "baseball_mlb"}

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.ParlaySocket.topic(), {:tick, nba_quote})
    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.ParlaySocket.topic(), {:tick, mlb_quote})
    render(view)

    html =
      view
      |> element("button[phx-click='filter_live_sport'][phx-value-sport='basketball_nba']")
      |> render_click()

    assert html =~ "NBA Player"
    refute html =~ "MLB Player"

    html_all =
      view
      |> element("button[phx-click='filter_live_sport'][phx-value-sport='all']")
      |> render_click()

    assert html_all =~ "NBA Player"
    assert html_all =~ "MLB Player"
  end

  # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
  # clean checkout -- data/ is gitignored. Excluded in CI with
  # `--exclude real_data`; still runs by default for anyone with the data.
  @tag :real_data
  test "coverage tab explains the real matching join, not coverage_audit.py's output", %{
    conn: conn
  } do
    # BARRIER BEFORE THE FIRST RENDER, and the ordering is the entire fix.
    #
    # BoardLive.Board fills its ETS table from handle_continue(:load, ...), so
    # start_link/1 returns before the 45,000 rows are there and all_rows/0
    # legitimately answers [] for a moment. This test renders board-derived
    # content, so it was racing a SQLite read -- which is why it failed
    # intermittently for weeks and got wrongly blamed on the season changing.
    #
    # It must come before the first render_click, not after: clicking a tab
    # that is ALREADY selected assigns the same value, so LiveView's change
    # tracking correctly skips re-rendering and hands back the cached markup.
    # A barrier placed after the click therefore fixed nothing and the test
    # still saw the empty-board render.
    #
    # row_count/0 is a GenServer.call, and a GenServer runs its :continue
    # before serving any call, so this returns only once the load is done.
    assert BoardLive.Board.row_count() > 0, "board never loaded"

    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Coverage") |> render_click()
    # It's a DIFFERENT coverage question than run/coverage_audit.py's --
    # regression guard so a future edit can't collapse the two back together.
    assert html =~ "is a DIFFERENT thing and stays Python"
    assert html =~ "How a quote gets matched, in order"
    assert html =~ "Name join"
    assert html =~ "BoardLive.Names.name_key"
    assert html =~ "Market join"
    assert html =~ "Stat + tier filter"
    assert html =~ "Devig"
    assert html =~ "Line selection"
    assert html =~ "Enum.min_by"
    # The live market table, sourced from BoardLive.MarketMap itself, not a
    # hand-copied list that could drift.
    assert html =~ "player_home_runs"
    assert html =~ "Home Runs"
    assert html =~ "Unmapped markets"
    # Grouped by league, computed live off the real board.db this dev box has.
    #
    # NO LONGER PINNED TO A SPECIFIC LEAGUE. This asserted `html =~ "MLB ("`,
    # which read as a strong test and was really a bet on what happened to be
    # on the board when it ran. It failed intermittently for weeks and finally
    # failed outright on a September evening, because the board is rescraped
    # daily and MLB's markets simply are not always the ones present -- nothing
    # to do with the code under test. A test that fails because the season
    # moved on teaches you to ignore it.
    #
    # What is actually worth asserting is that the grouping RENDERS: a league
    # heading with a count beside it, whichever league that is today.
    assert html =~ "by league"
    assert html =~ "BoardLive.Board.all_rows/0"

    assert html =~ ~r/[A-Z]{2,10}[0-9A-Z]* \(\d+/,
           "no league grouping rendered at all"
  end

  # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
  # clean checkout -- data/ is gitignored. Excluded in CI with
  # `--exclude real_data`; still runs by default for anyone with the data.
  @tag :real_data
  test "performance tab reads the real data/board.db without crashing", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Performance") |> render_click()

    # Deposits and withdrawals only, off this dev box's real ledger -- real
    # rows rendered, not the empty states.
    assert html =~ "Deposited"
    assert html =~ "Withdrawn"
    assert html =~ "Net over time"
    assert html =~ "<polyline"
    assert html =~ "By month"
    assert html =~ "Month (CT)"
    assert html =~ "September 2026"
    assert html =~ "January 2025"
    assert html =~ "Recent deposits &amp; withdrawals"
    refute html =~ "no deposits or withdrawals"
    # The betting view is gone, at the user's request.
    for gone <- ["Balance snapshots", "Recent entries", "By entry type", "ROI", "Staked"] do
      refute html =~ gone
    end

    # The page re-renders every second; without ignoring "open" each patch
    # snapped the section shut within 300ms of being clicked open.
    assert html =~ ~r/id="perf-how-computed"[^>]*phx-mounted=/
  end

  # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
  # clean checkout -- data/ is gitignored. Excluded in CI with
  # `--exclude real_data`; still runs by default for anyone with the data.
  @tag :real_data
  test "the Performance tab updates live on :transactions_updated, no reload", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Performance") |> render_click()

    # The real broadcast BoardLive.Relay.Store.record_transactions/3 sends
    # on a real write -- pushed directly here rather than writing to the
    # shared real board.db (which every other real-data test in this file
    # only ever reads), same as every other :tick/:matched test in this
    # file pushes its own PubSub message rather than waiting for a real
    # collector. Proves the subscription + handle_info + re-render wiring
    # without mutating shared state.
    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.Relay.Store.topic(),
      :transactions_updated
    )

    html = render(view)
    assert html =~ "Recent deposits &amp; withdrawals"
    assert html =~ "September 2026"
  end

  # SMOKE TEST AGAINST THIS BOX'S REAL data/ DIRECTORY, so it cannot run on a
  # clean checkout -- data/ is gitignored. Excluded in CI with
  # `--exclude real_data`; still runs by default for anyone with the data.
  @tag :real_data
  test "the Performance tab re-reads on :performance_updated from the Watcher", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Performance") |> render_click()

    # What BoardLive.Performance.Watcher sends when an OUTSIDE writer (the
    # daily Python reconciliation) changes board.db -- pushed directly, same
    # reasoning as the :transactions_updated test above.
    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.Performance.topic(),
      :performance_updated
    )

    html = render(view)
    assert html =~ "Daily check"
    assert html =~ "September 2026"
    refute html =~ "no deposits or withdrawals"
  end

  test "a broadcast match updates Matched Props and Recommendations", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    matched = %{
      player: "Aaron Judge",
      sport: "baseball_mlb",
      league: "MLB",
      player_team: "NYY",
      market: "Home Runs",
      book: "draftkings",
      book_line: 0.5,
      pp_line: 0.5,
      pp_tier: "standard",
      pp_is_discounted: false,
      line_match: true,
      fair_prob_over: 0.65,
      fair_prob_under: 0.35,
      at: DateTime.utc_now()
    }

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, matched})

    matched_html = view |> element("button", "Matched Props (1)") |> render_click()
    assert matched_html =~ "Aaron Judge"
    assert matched_html =~ "0.65"

    rec_html = view |> element("button", "Recommendations") |> render_click()
    assert rec_html =~ "Aaron Judge"
    assert rec_html =~ "Over"
    # The tier ("standard") must show up on Recommendations too, not just
    # Matched Props -- that's the whole point of carrying pp_tier through
    # top_recommendations/2.
    assert rec_html =~ "standard"
  end

  test "recommendations tab explains its edge metric is simplified, not real EV", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Recommendations") |> render_click()
    assert html =~ "NOT PrizePicks-specific EV"
  end

  test "possible parlays shows a real same-team pair with real payout math", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    judge = %{
      player: "Aaron Judge",
      sport: "baseball_mlb",
      player_team: "NYY",
      league: "MLB",
      market: "Home Runs",
      book: "draftkings",
      book_line: 0.5,
      pp_line: 0.5,
      pp_tier: "standard",
      pp_is_discounted: false,
      line_match: true,
      fair_prob_over: 0.6,
      fair_prob_under: 0.4,
      at: DateTime.utc_now()
    }

    stanton = %{judge | player: "Giancarlo Stanton", fair_prob_over: 0.55, fair_prob_under: 0.45}

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, judge})
    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, stanton})

    html = view |> element("button", "Recommendations") |> render_click()

    assert html =~ "Possible parlays"
    assert html =~ "Aaron Judge"
    assert html =~ "Giancarlo Stanton"
    # real 2-pick Power multiplier
    assert html =~ "3.0x"
    assert html =~ "NOT a measured correlation study"
  end

  test "possible legs builds a cross-team parlay and rejects a same-team-only pool", %{
    conn: conn
  } do
    {:ok, view, _html} = live(conn, "/")

    judge = %{
      player: "Aaron Judge",
      sport: "baseball_mlb",
      player_team: "NYY",
      league: "MLB",
      market: "Home Runs",
      book: "draftkings",
      book_line: 0.5,
      pp_line: 0.5,
      pp_tier: "standard",
      pp_is_discounted: false,
      line_match: true,
      fair_prob_over: 0.6,
      fair_prob_under: 0.4,
      at: DateTime.utc_now()
    }

    ohtani = %{
      judge
      | player: "Shohei Ohtani",
        player_team: "LAD",
        fair_prob_over: 0.55,
        fair_prob_under: 0.45
    }

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, judge})
    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, ohtani})

    html = view |> element("button", "Recommendations") |> render_click()

    assert html =~ "Possible legs (2-6 leg parlays)"
    assert html =~ "AT LEAST 2 DIFFERENT TEAMS"
    # NYY + LAD -- a real cross-team 2-leg parlay should have formed.
    assert html =~ "Aaron Judge"
    assert html =~ "Shohei Ohtani"
    refute html =~ "need at least 2 different teams"
  end

  test "the recommendations sport filter narrows single-leg rows to one sport", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    nba = %{
      player: "NBA Rec Player",
      sport: "basketball_nba",
      player_team: "DEN",
      league: "NBA",
      market: "Points",
      book: "draftkings",
      book_line: 20.5,
      pp_line: 20.5,
      pp_tier: "standard",
      pp_is_discounted: false,
      line_match: true,
      fair_prob_over: 0.6,
      fair_prob_under: 0.4,
      at: DateTime.utc_now()
    }

    mlb = %{nba | player: "MLB Rec Player", sport: "baseball_mlb", player_team: "NYY"}

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, nba})
    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Matcher.topic(), {:matched, mlb})
    view |> element("button", "Recommendations") |> render_click()

    html =
      view
      |> element(
        "button[phx-click='filter_recommendations_sport'][phx-value-sport='basketball_nba']"
      )
      |> render_click()

    assert html =~ "NBA Rec Player"
    refute html =~ "MLB Rec Player"
  end

  # THE TAB MUST SAY WHEN IT IS NOT SHOWING EVERYTHING. A filter left on
  # from an hour ago looks exactly like a quiet board -- fewer rows, fewer
  # plays, nothing visibly wrong -- so the difference has to be stated
  # rather than inferred.
  test "recommendation filters default to off and announce themselves when on", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Recommendations") |> render_click()

    assert html =~ "No filters applied -- this is the whole board."
    refute html =~ "Showing a NARROWED board"

    narrowed =
      view
      |> form("#rec-filters", %{"to_game" => "3", "legs" => "any", "correlation" => "any"})
      |> render_change()

    assert narrowed =~ "Showing a NARROWED board"
    assert narrowed =~ "&lt;= 3h to game"
    # The push must be described as following the screen, because it does.
    assert narrowed =~ "phone push will send what you see here"

    cleared = view |> element("button[phx-click='clear_rec_filters']") |> render_click()

    assert cleared =~ "No filters applied -- this is the whole board."
  end

  # THE PUSHER IS NOT STARTED IN TESTS (config/test.exs: it would subscribe to
  # the match topic and persist into the REAL data/ directory), so this cannot
  # exercise the paused STATE -- pusher_test.exs does that against the
  # callbacks directly. What it can and must cover is the wiring: a dead
  # scheduler must not take the Control tab down when you touch the very
  # control meant to turn it off. Before the setters caught :exit, this click
  # killed the LiveView.
  test "the pause control survives a scheduler that is not running", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "Scheduled push to phone"
    # The attribute, not the label: HEEx renders button text with surrounding
    # whitespace, so matching ">pause<" fails for a reason unrelated to the
    # control being present.
    assert html =~ "phx-click=\"toggle_push_paused\"",
           "no pause control on the Control tab"

    after_click =
      view |> element("button[phx-click='toggle_push_paused']") |> render_click()

    assert after_click =~ "scheduler is not running",
           "a dead scheduler was not reported"

    assert render(view) =~ "Scheduled push to phone", "the LiveView went down"
  end

  test "the leg and correlation filters are offered and selectable", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Recommendations") |> render_click()

    # Every option the parser accepts is actually offered, so a reader cannot
    # reach a setting the dropdown does not show or vice versa.
    for {_v, label} <- BoardLive.Recommendations.Filters.options(:to_game),
        do: assert(html =~ label)

    both =
      view
      |> form("#rec-filters", %{
        "to_game" => "any",
        "legs" => "2",
        "correlation" => "correlated"
      })
      |> render_change()

    # Both narrowings at once, named together.
    assert both =~ "2-leg only"
    assert both =~ "correlated only"
  end

  # A CHANGE EVENT CARRIES THE WHOLE FORM, so switching one dropdown back to
  # its widest value must actually widen -- not leave a stale narrowing in
  # place because the params were merged into the previous state.
  test "returning a dropdown to its widest value clears that narrowing", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Recommendations") |> render_click()

    view
    |> form("#rec-filters", %{"to_game" => "6", "legs" => "3", "correlation" => "any"})
    |> render_change()

    widened =
      view
      |> form("#rec-filters", %{"to_game" => "any", "legs" => "3", "correlation" => "any"})
      |> render_change()

    assert widened =~ "3-leg only"
    refute widened =~ "6h to game"
  end

  test "control tab lists all 4 streamed sports and shows rates at zero before any poll", %{
    conn: conn
  } do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "baseball_mlb"
    assert html =~ "americanfootball_nfl"
    assert html =~ "0.0/s"
    # ParlaySupervisor isn't running in the test env (config :board_live,
    # :start_parlay_stream, false) -- every sport should render as off/no
    # rather than crash the mount.
    assert html =~ "off"
  end

  test "toggling a sport in the control panel doesn't crash even with no live infrastructure",
       %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Control") |> render_click()
    html = view |> element("button[phx-value-sport='baseball_mlb']") |> render_click()
    assert html =~ "baseball_mlb"
  end

  test "control tab shows a checkbox per real tier, only the defaults checked", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "Tier filter"

    # Every real tier gets a checkbox, but only the DEFAULT set starts checked.
    # Demon and goblin are offered and unticked -- available, not automatic.
    for tier <- BoardLive.Matcher.all_tiers() do
      assert has_element?(view, "input[type='checkbox'][phx-value-tier='#{tier}']")
    end

    for tier <- BoardLive.Matcher.default_tiers() do
      assert has_element?(view, "input[type='checkbox'][phx-value-tier='#{tier}'][checked]")
    end

    for tier <- BoardLive.Matcher.all_tiers() -- BoardLive.Matcher.default_tiers() do
      refute has_element?(view, "input[type='checkbox'][phx-value-tier='#{tier}'][checked]")
    end
  end

  test "control tab's unmapped markets section shows a real gap once one is seen", %{
    conn: conn
  } do
    # BoardLive.Matcher is a real, always-running singleton shared across
    # the whole suite (same non-isolation the tier_filter tests already
    # call out) -- unmapped_markets can carry entries from other tests by
    # the time this one runs, so this only asserts on the section existing
    # and on the ONE distinctive key this test itself adds, never on the
    # map being empty.
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()
    assert html =~ "Unmapped markets"

    market = "__dashboard_test_only_unmapped_market__"

    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.ParlaySocket.topic(),
      {:tick,
       %{
         id: 1,
         player: "Nobody On The Board",
         sport: "baseball_mlb",
         market: market,
         line: 1.5,
         over_american: -110,
         under_american: -110,
         book: "testbook",
         at: DateTime.utc_now()
       }}
    )

    # BoardLive.Matcher.stats/0 round-trips through its own mailbox, so
    # this only returns once the tick above has actually been handled.
    # Sending :poll_control directly (rather than waiting out the real
    # 1s timer already ticking in every mounted LiveView) and then
    # calling render/1 -- itself a synchronous round-trip to the view's
    # own process -- gets the same "carry matcher_stats into assigns"
    # effect without a real sleep: both messages come from this same
    # test process to the same view.pid, so Erlang's FIFO delivery
    # guarantees :poll_control is fully handled before render/1 returns.
    BoardLive.Matcher.stats()
    send(view.pid, :poll_control)

    assert render(view) =~ market
  end

  test "unchecking a tier updates BoardLive.Matcher's real filter, and re-checking restores it",
       %{conn: conn} do
    # BoardLive.Matcher.tier_filter is a real, shared, running-in-every-env
    # singleton (async: true means other test files may be reading it
    # concurrently) -- restore the default regardless of how this test ends,
    # not just on its own happy path.
    on_exit(fn -> BoardLive.Matcher.set_tier_filter(BoardLive.Matcher.default_tiers()) end)

    # Sets its OWN starting state rather than inheriting whatever the default
    # happens to be. This test used to assume every tier was on, so changing
    # the default to standard-only inverted its meaning: the demon click it
    # called "unchecking" became a check. A toggle test should prove the
    # round trip, not encode today's default.
    BoardLive.Matcher.set_tier_filter(BoardLive.Matcher.all_tiers())

    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Control") |> render_click()

    view |> element("input[phx-value-tier='demon']") |> render_click()
    refute has_element?(view, "input[phx-value-tier='demon'][checked]")
    assert BoardLive.Matcher.tier_filter() == ~w(goblin standard)

    html = view |> element("input[phx-value-tier='demon']") |> render_click()
    assert html =~ "demon"
    # tier_filter/0 returns its tiers sorted; all_tiers/0 returns them in
    # the order they're actually observed on the board -- same set, not
    # the same order, so compare as sets rather than lists.
    assert MapSet.new(BoardLive.Matcher.tier_filter()) ==
             MapSet.new(BoardLive.Matcher.all_tiers())
  end

  test "demon and goblin are off by default, and turning one on is one click", %{conn: conn} do
    on_exit(fn -> BoardLive.Matcher.set_tier_filter(BoardLive.Matcher.default_tiers()) end)
    BoardLive.Matcher.set_tier_filter(BoardLive.Matcher.default_tiers())

    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Control") |> render_click()

    assert BoardLive.Matcher.tier_filter() == ~w(standard)

    view |> element("input[phx-value-tier='demon']") |> render_click()
    assert BoardLive.Matcher.tier_filter() == ~w(demon standard)
  end

  test "control tab's data lake section renders even with the lake GenServers not running",
       %{conn: conn} do
    # :start_archive is false in config/test.exs, so BoardLive.Lake.Monitor
    # and .Compactor never start -- this section must say so, not crash.
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "Data lake"
    assert html =~ "running (normal with :start_archive"
    assert html =~ "no compaction run yet"
  end

  test "control tab's relay section renders even with BoardLive.Relay.Stats not running", %{
    conn: conn
  } do
    # Same :start_archive gate as the lake section above -- BoardLive.Relay
    # doesn't start under `mix test` either.
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "PrizePicks extension relay"
    assert html =~ "isn&#39;t running (normal with :start_archive"
  end

  test "compact_lake_now doesn't crash when BoardLive.Lake.Compactor isn't running", %{
    conn: conn
  } do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Control") |> render_click()
    html = view |> element("button", "Compact now") |> render_click()
    assert html =~ "Data lake"
  end

  test "purging with a real scratch repo_root deletes old partitions and reports the result", %{
    conn: conn
  } do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_dashboard_purge_test_#{System.unique_integer([:positive])}"
      )

    original = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original)
      File.rm_rf!(tmp)
    end)

    old_day = Date.utc_today() |> Date.add(-90) |> Date.to_iso8601()
    dir = Path.join([tmp, "data/events", "date=#{old_day}", "venue=board_live"])
    File.mkdir_p!(dir)
    File.write!(Path.join(dir, "matched.jsonl"), "0123456789")

    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Control") |> render_click()

    html =
      view
      |> form("#purge-lake-form", %{"days" => "30"})
      |> render_submit()

    assert html =~ "deleted 1 partition"
    refute File.dir?(dir)
  end

  test "history tab renders without crashing and explains what it queries", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "History") |> render_click()
    assert html =~ "BoardLive.Archive"
    assert html =~ "own output directly"
  end

  test "changing the history form's player field re-queries and updates the assign", %{
    conn: conn
  } do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "History") |> render_click()

    # Whatever's really on disk (this dev box has a real archive from
    # tonight's runs; a fresh checkout would show "no archive yet" instead)
    # -- this only asserts the form round-trips a value, not specific rows,
    # which is what history_test.exs's scratch-dir tests already cover
    # hermetically.
    html = view |> element("form") |> render_change(%{"player" => "zzz_no_such_player"})
    assert html =~ "zzz_no_such_player"
  end

  # The page header is not the Docs tab, and that is why it was missed: the
  # sweep that made every docs_panel.ex mention derive the count left this one
  # literal behind, one line above the tab bar, visible on every tab.
  test "the page header's sport count tracks the supervisor", %{conn: conn} do
    {:ok, _view, html} = live(conn, "/")
    n = length(BoardLive.ParlaySupervisor.sports())

    assert html =~ "BoardLive.ParlaySocket, #{n} sports"
    refute html =~ "BoardLive.ParlaySocket, 4 sports"
  end

  test "docs tab renders real status content, not a stub", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Docs") |> render_click()
    assert html =~ "Tab status"
    assert html =~ "The live socket is real now"
    assert html =~ "BoardLive.ParlayProtocol"
    assert html =~ "Matching: real join, real math, narrower coverage"
    assert html =~ "Control panel and the data lake"
    assert html =~ "Fixed, found from real use"
    assert html =~ "The History tab is"
    assert html =~ "read side"
    assert html =~ "How it fits together"
    assert html =~ "Pipeline diagram"
    # The diagram itself, not just the prose beside it -- regression guard
    # for the diagram going stale the way it did when BoardLive.Relay was
    # added without a matching diagram update.
    assert html =~ "pickem_bridge.py"
    assert html =~ "live, real traffic on :8788"
    assert html =~ "retired 2026-09-14"
    assert html =~ "db preferred when populated"
    assert html =~ "standard also live as goblin/demon: dropped"
    assert html =~ "NOT_TIER_CONFLICT_SQL"
    assert html =~ "deploy_stale"
    assert html =~ "Agents deploy it now:"
    assert html =~ "A ParlayAPI board row leaves at kickoff itself"
    assert html =~ "deploy/register_deploy_task.ps1"
    # The ParlayAPI poller (2026-10-14, DataDome IP block): the diagram box
    # and both prose passages -- and the refute guards the earlier, now-false
    # "jsonl only" version of the same paragraph from coming back.
    assert html =~ "ParlayAPI poll, every 10 min"
    assert html =~ "run/poll_board.py"
    assert html =~ "the main writer is a poller, not the"
    refute html =~ "board.db stops being a superset"
    # The pull window went from 30 minutes to 2 hours (2026-10-15): the feed
    # refreshes roughly hourly, so 30 logged fake pulls. Both numbers guarded.
    assert html =~ "unseen for 2 hours"
    # DFS apps were admitted as books until 2026-10-15 (websocket rows have no flag).
    assert html =~ "underdog was never a book at all"
    # Football role-pair lifts (2026-10-15) qualify the pooled same_team number.
    assert html =~ "a QB with his own running back ~0.93"
    assert html =~ "poller_stale"
    # pulse also watches the daily watchdog (2026-10-14 reboot skipped every daily task).
    assert html =~ "watchdog_missed"
    refute html =~ "unseen for 30 minutes"
    # THE SPORT COUNT, IN BOTH REPRESENTATIONS. The diagram label said
    # "x4 sports" and three prose paragraphs said "4 sports" for ten days
    # after basketball_wnba made it five -- the exact prose/diagram drift
    # CLAUDE.md's rule is about. Both now render
    # BoardLive.ParlaySupervisor.sports/0, so this asserts the rendered
    # number tracks the module rather than pinning a literal that would
    # itself go stale on the next sport.
    #
    # THE ASSERTION ITSELF WAS NEVER WRITTEN. This comment sat above the next
    # unrelated check, describing a guard that did not exist, and the page
    # header in dashboard_live.ex went on saying "4 sports" while six were
    # streaming -- found 2026-10-07 by reading the rendered page rather than
    # the code. A comment is not a test.
    n = length(BoardLive.ParlaySupervisor.sports())
    assert html =~ "x#{n} sports", "the SVG diagram label no longer tracks sports/0"
    assert html =~ "#{n} sports over a real websocket", "the Tab status prose is stale"
    # THE MOVED-ROW CHECK, IN BOTH REPRESENTATIONS. Added 2026-10-02 after the
    # app recommended demons and goblins on untakeable sides for three days
    # because Universe is a pool and a row's tier changes under it. The prose
    # lives in two separate paragraphs (the Universe one and the tier-filter
    # one) and the diagram carries its own label, which is three places to
    # drift -- the shape of every stale-docs incident this file guards.
    # THE THREE SETTLEMENT STATES, in the paragraph that explains the
    # arithmetic. It described `ungradeable` as the only non-verdict, and
    # paper.ex's own comment claimed ungradeable "means no answer will ever
    # come" -- which is what `unresolvable` means, added 2026-10-07. Two
    # separate texts describing one thing, the drift this file guards.
    assert html =~ "<strong>unresolvable</strong>",
           "the Docs paragraph still knows only one kind of ungraded entry"
    assert html =~ "retried on every settle pass",
           "the paragraph lost what makes ungradeable different from never"

    # THE MATURITY WINDOW, which is a THIRD thing the ROI excludes and the only
    # one that is not about coverage. A reader comparing this tab with
    # `python -m run.paper` and finding two different returns is the drift this
    # file exists to catch, so the shared constant is named in the prose.
    assert html =~ "slates newer than two days are left out",
           "the Docs paragraph does not say why the last two days are missing"
    assert html =~ "SETTLE_MATURITY_D",
           "the prose does not name the constant the two surfaces share"

    assert html =~ "reject_moved_rows/2", "the Universe paragraph lost the fix"
    assert html =~ "MOVED TO ANOTHER TIER", "what ages out is listed incompletely"
    assert html =~ "It is enforced TWICE", "the tier-filter paragraph is stale"
    assert html =~ "parlayapi_down",
           "the Docs tab does not say a ParlayAPI outage is folded into one alert"
    assert html =~ "standard same_team fell to 1.020",
           "the Docs tab still quotes the 09-21 same-team lift as current"
    assert html =~ "reject_moved_matches/2",
           "the Docs tab does not say the Recommendations tab re-checks moved rows"
    assert html =~ "tier filter (Control tab), re-checked by push and tab",
           "the SVG diagram still shows the tier filter applied only once"

    n = length(BoardLive.ParlaySupervisor.sports())
    assert html =~ "x#{n} sports, :gun, live", "the SVG diagram's sport count is stale"
    assert html =~ "#{n} sports over a real websocket", "the Tab status prose is stale"
    assert html =~ "sport, #{n} sports, built on :gun", "the ingestion table is stale"
    assert html =~ "#{n} streamed", "the MarketMap paragraph's sport count is stale"

    # Every streamed sport named in the prose, rendered from the list itself.
    for sport <- BoardLive.ParlaySupervisor.sports() do
      assert html =~ sport, "#{sport} is streamed but the Docs tab never names it"
    end

    # The market count is rendered too -- same reason as the sport count.
    assert html =~ "#{map_size(BoardLive.MarketMap.known_markets_map())} markets actually observed"

    # ADDING A SPORT IS THREE CHANGES, and the two that aren't the
    # subscription are the ones a reader of these docs would otherwise miss.
    assert html =~ "ADDING A SPORT IS THREE CHANGES"
    assert html =~ "NHL1P"
    assert html =~ "Headshots on Maps 1+2"
    assert html =~ "player_total_saves"
    # The 2026-10-10 football aliases, and the both-maps rule that kept the
    # attempts keys and raw player_pass_tds out.
    assert html =~ "player_kicking_points"
    assert html =~ "both <code>NFL_MAP</code> and <code>CFB_MAP</code>"
    assert html =~ "1Q Pass TDs"
    # The season-league half of the guard widening, including the fact that
    # NFLSZN was the already-live exposure rather than a hockey-only concern.
    assert html =~ "NFLSZN"
    assert html =~ "luck, not a guard"
    # The board/account write scope itself, not just that Relay exists --
    # regression guard for the same class of drift as the diagram: this
    # session's CLAUDE.md rule now requires checking BOTH.
    assert html =~ "identity.py"
    assert html =~ "COALESCE"
    # entry_legs vs. transactions -- found during a repo cleanup pass that
    # entry_legs is a real, permanent gap (shared/payoutaudit.py reads it,
    # nothing backfills it) while transactions is not (pp_account.py's own
    # daily ledger walk independently fills it). Regression guard so this
    # distinction can't collapse back into "neither is read" the way it was
    # first (incorrectly) written.
    assert html =~ "Not safe to skip, disclosed anyway"
    assert html =~ "shared/payoutaudit.py"
    # WHAT STARTS THIS APP. Until 2026-09-15 nothing did -- docs said to run
    # `mix phx.server` by hand -- and a reboot took the live feed out for ten
    # hours. Guarded here so "a service starts it at boot" cannot quietly
    # revert to being undocumented again, which is the exact state that made
    # the outage invisible.
    assert html =~ "board_live_board_live"
    assert html =~ "erlsrv"
    assert html =~ "at boot"
    assert html =~ "live_feed_stalled"
    # The OTP distinction the whole design rests on: supervision covers the
    # app's insides, never the VM's own absence. Losing this paragraph invites
    # "Elixir already handles restarts" and a second outage.
    assert html =~ "supervise its own absence"
    # A service does not inherit the user environment. Naively installed, this
    # runs green and never connects to ParlayAPI.
    assert html =~ "PARLAY_API_KEY"
    # The matched.jsonl / events.jsonl basename gap: the reason three separate
    # comments in this repo claimed the durable archive did not exist. Guarded
    # so the correction cannot be lost and the myth re-formed.
    assert html =~ "_FRESHNESS_STEMS"
    assert html =~ "matched.jsonl"
    # THE ARCHIVE IS ONLY ANSWERABLE IF IT CARRIES ITS KEYS. Without
    # projection_id a row records how a line moved but can never reach what
    # happened, which is the whole point of keeping it. Guarded because the
    # keys are invisible in the UI -- nothing would notice them going missing.
    assert html =~ "projection_id"
    assert html =~ "run.timing_edge"
    # The devig INPUTS, not just its output -- discarding them made every
    # later question about how a probability was derived unanswerable.
    assert html =~ "over_american"
    assert html =~ "board_source"
    # The SQLite half of the archive: line_moves / v_edge, written by
    # MoveRecorder. Guarded because it is invisible in the UI -- nothing
    # would notice the docs drifting back to describing only the JSONL.
    assert html =~ "MoveRecorder"
    assert html =~ "line_moves"
    assert html =~ "run.backfill_moves"
    # THE SELECTION RULE. max_by(line_edge) picked the book that disagreed
    # most, which is usually the wrong one; the docs must keep saying why,
    # or the next person "simplifies" it back.
    assert html =~ "BoardLive.Consensus"
    assert html =~ "_CONF_WEIGHT"
    # THE TWO SINGLE-QUOTE CHECKS. 55% of props have one book, so the
    # cross-book rule above cannot reach them; these can. Both numbers are
    # measurements, not preferences, and a reader who does not know that
    # will read "1.25" as an arbitrary dial and widen it.
    assert html =~ "1.00-1.25"
    assert html =~ "novig"
    assert html =~ "TO-RECORD-ONE"
    # Ordinary displacement must NOT be caught -- pricing a softer
    # PrizePicks line is the whole app, and a reader who conflates the two
    # would "fix" it by requiring an exact line match.
    assert html =~ "genuinely softer"
    # THE FILTERS. Both guarantees have to stay written down: a reader who
    # thinks the controls are cosmetic will widen `legs` past the measured
    # 2..3, and one who does not know the ordering rule will "simplify" the
    # correlation test to run after max_by and empty the push again.
    # THE TWO SCHEDULES. A reader who thinks an interval can land at a fixed
    # time will "simplify" the fixed times away, and the push drifts again.
    assert html =~ "BoardLive.Recommendations.Pusher"
    assert html =~ "&quot;Every&quot; answers how often"
    assert html =~ "at most\n        once a day" or html =~ "once a day"
    # Pause keeps the schedule; a reader who thinks it clears the times will
    # "simplify" it into set_times([]) and lose them.
    assert html =~ "master switch"
    assert html =~ "CONSUMED, not queued"
    assert html =~ "BoardLive.Recommendations.Filters"
    assert html =~ "narrow and never widen"
    assert html =~ "filter before the entries"
    # The docs claimed for months that nothing priced a correlated pair.
    # Correlations landed on 2026-09-21 and the paragraph outlived it.
    assert html =~ "split-half r = 0.027"
    refute html =~ "nothing here prices a\n          correlated pair CORRECTLY"
    assert html =~ "BoardLive.Lineups"
    assert html =~ "BoardLive.TierProb"
    assert html =~ "run/sync_lineups.py"
    # The pool the recommendations are chosen FROM. Without this the next
    # person sees a 25-row cap and assumes it is the whole story.
    assert html =~ "Universe"
    assert html =~ "keyed rather than"
    # The tier paragraph claimed flash lines were "not read yet" for four days
    # after BoardLive.Board started preferring them over `line`.
    assert html =~ "flash_line"
    refute html =~ "flash_sale_line_score"
    # THE FOUR LAYERS, each blind to the next. The whole design rests on this
    # being understood; losing the explanation invites "OTP already handles
    # restarts" and a repeat of 2026-09-15.
    assert html =~ "Four layers"
    assert html =~ "/api/health"
    # No apostrophe in the needle: HEEx escapes it to &#39; in the rendered
    # output, so matching "dead man's switch" fails against a page that
    # plainly contains it.
    assert html =~ "dead man"
    # Frames vs rows is WHY detection stopped taking two hours. If this
    # paragraph goes, the next person to touch the check will reasonably
    # reinstate a grace period that is no longer needed.
    assert html =~ "heartbeat-driven"
    assert html =~ "@silence_timeout_ms"
    assert html =~ "BoardLive.VmMonitor"
    # WHY correlated pairs never appear in possible parlays. Without this
    # paragraph the next person to read the two sections reasonably concludes
    # it is a bug and "fixes" it -- which would push same-game stacks priced
    # as if independent, overstating EV in the confident direction.
    assert html =~ "opposite shapes"
    assert html =~ "multi_team?/1"
    assert html =~ "Shortlist"
    # One judgement shared by the endpoint and the timer. Two copies drift,
    # and then the dashboard and the alert disagree about whether anything is
    # wrong -- worse than either being wrong alone.
    assert html =~ "BoardLive.Health.snapshot/0"
    # WHERE the deadman ping lives. In Python it would keep reporting "alive"
    # while this app was dead; the placement is the property, not a detail.
    assert html =~ "DEADMAN_URL"
    assert html =~ "deadman_configured"
    # The legend explaining every box/color -- added after the user asked
    # what the diagram's boxes were, since the diagram alone (even
    # accurate) doesn't explain itself to someone who didn't build it.
    assert html =~ "What every box and color is"
    assert html =~ "Every box, in reading order"
    assert html =~ "An external, third-party service"
    assert html =~ "Reads BoardLive.Archive&#39;s output back on demand"
    assert html =~ "Possible parlays: real payout math, not real correlation"
    assert html =~ "BoardLive.ParlayBuilder"

    assert html =~
             "Performance: deposits &amp; withdrawals in Elixir, collection in Python, and a live update"

    assert html =~ "BoardLive.Performance.money_rows/0"
    assert html =~ "live (deposits &amp; withdrawals only"
    # Daily reconciliation + Watcher (2026-09-16) -- prose AND diagram, the
    # two representations CLAUDE.md warns drift independently.
    assert html =~ "The daily check, and streaming from every writer"
    assert html =~ "accountstore.reconcile_transactions"
    assert html =~ "BoardLive.Performance.Reconcile"
    assert html =~ "+ Performance: board.db, Watcher polls 1s"
    assert html =~ "polled once a second by BoardLive.Performance.Watcher"
    # Deposits/withdrawals real-time port (2026-09-15) -- regression guard
    # for the same class of drift the earlier entry_legs/transactions
    # write-up got wrong twice before being corrected.
    assert html =~ "Live transaction capture (added 2026-09-15)"
    assert html =~ "BoardLive.Relay.Transactions"
    assert html =~ "BoardLive.Relay.Store.record_transactions/3"
    assert html =~ "no reload, no polling interval"
    # The "not ported"/"stays Python" lists must not still claim
    # transactions is unwritten by Elixir now that it is -- regression
    # guard against exactly the kind of drift this Docs tab has had
    # multiple times this session.
    assert html =~ "No longer on this list, as of 2026-09-15"
    refute html =~ "this one is NOT a real gap"
    assert html =~ "it&#39;s a real Elixir port now, not a"
    assert html =~ "Found live: the old event log going stale"
    assert html =~ "What stays Python, on purpose"
    # The pickem_bridge -> BoardLive.Relay cutover and the old event log
    # deletion (2026-09-14) -- regression guard so this Docs tab can't
    # drift back to describing the pre-cutover state.
    assert html =~ "Cut over 2026-09-14"
    assert html =~ "synthetic-only"
    refute html =~ "venue=parlayapi (old)"
    # BoardLive.Replay's removal (2026-09-15) -- regression guard so the
    # Docs tab can't drift back to describing Replay as still running, and
    # so the diagram box (removed) can't silently reappear.
    assert html =~ "BoardLive.Replay removed outright, 2026-09-15"
    assert html =~ "can&#39;t tell a"
    refute html =~ "BoardLive.Replay</text>"
  end

  # MOUNT MUST NOT SCAN THE ARCHIVE.
  #
  # assign_history/2 File.stream!s the day's matched.jsonl and JSON-decodes up
  # to 500,000 lines to return 200. Running that at mount cost 2.4-2.7 seconds
  # on EVERY page load, for a tab that is not even rendered until you click it
  # -- and it got worse as the archive grew, which is why the dashboard felt
  # slow exactly when streaming was working well.
  test "mount does not load history rows, and opening the tab does", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    assert :sys.get_state(view.pid).socket.assigns.history_rows == []
    refute :sys.get_state(view.pid).socket.assigns.history_loaded?

    # The date picker still needs its options, so the cheap directory listing
    # stays at mount -- only the row scan is deferred.
    assert is_list(:sys.get_state(view.pid).socket.assigns.history_dates)

    view |> element("button", "History") |> render_click()
    assert :sys.get_state(view.pid).socket.assigns.history_loaded?
  end

  # Switching away and back must not re-scan: the cost this test exists to
  # prevent is paid per scan, not per mount.
  test "re-opening the History tab does not re-scan", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "History") |> render_click()
    loaded = :sys.get_state(view.pid).socket.assigns.history_rows

    view |> element("button", "Live") |> render_click()
    view |> element("button", "History") |> render_click()

    assert :sys.get_state(view.pid).socket.assigns.history_rows == loaded
  end

  test "Docs describe the Python UI's retirement and tab URLs, with no Ops box left",
       %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Docs") |> render_click()

    assert html =~ "The only UI, and tab URLs"
    assert html =~ "/?tab=coverage"
    assert html =~ "retired 2026-09-16"
    # The Ops box is gone from the prose AND the diagram.
    refute html =~ "OPS_ALLOWED_LOGINS"
    refute html =~ "jobs table (board.db)"
    refute html =~ "Python: run/agent_daemon.py"
  end

  # THE BUTTON MUST NOT SEND A REAL PUSH FROM A TEST. config/test.exs sets
  # :push_notifications false precisely because :repo_root points at the real
  # repo here, so LocalConfig would read the real ntfy topic and notify a real
  # phone -- while the test still passed. This asserts the guard is in force.
  test "pushing the shortlist never sends a real notification from a test", %{conn: conn} do
    # config/test.exs sets this false precisely because :repo_root points at
    # the real repo here, so LocalConfig would read the real ntfy topic and
    # notify a real phone -- while the test still passed.
    refute Application.get_env(:board_live, :push_notifications, true)

    {:ok, view, _html} = live(conn, "/")

    Phoenix.PubSub.broadcast(
      BoardLive.PubSub,
      BoardLive.Matcher.topic(),
      {:matched,
       %{
         player: "Shortlist Tester",
         sport: "baseball_mlb",
         league: "MLB",
         player_team: "NYY",
         market: "Home Runs",
         book: "draftkings",
         book_line: 0.5,
         pp_line: 0.5,
         pp_tier: "standard",
         pp_is_discounted: false,
         line_match: true,
         fair_prob_over: 0.65,
         fair_prob_under: 0.35,
         at: DateTime.utc_now()
       }}
    )

    view |> element("button", "Recommendations") |> render_click()
    html = view |> element("button", "Push top 3 to phone") |> render_click()

    # RETURNS IMMEDIATELY. The push runs off this process now -- a LiveView
    # handle_event blocks the whole page while it runs, and a ~400ms round trip
    # (10s on a bad one) meant a frozen tab. The click acknowledges; the
    # outcome arrives as a message.
    assert html =~ "sending"
    refute html =~ "sent:"

    # ...and whatever arrives, NOTHING WAS ACTUALLY SENT. That is the property
    # this test exists for; which guard fired is not.
    #
    # It used to assert on two specific strings -- "disabled in this
    # environment" or "sending" -- and went red on CI while passing here, with a
    # message ("Expected truthy, got false") that said nothing about what the
    # page actually contained. There are at least five legitimate non-send
    # outcomes (the env guard, no ntfy topic, the 10s cooldown, nothing matched,
    # and the click's own immediate acknowledgement), they depend on whether
    # config.local.json and a board file exist, and the async result may or may
    # not have landed by now. Enumerating two of the five is a test that fails
    # for being run somewhere slightly different.
    #
    # So: assert the absence of a real send, and put the actual text in the
    # message so a future failure is diagnosable from the log alone.
    final = render(view)

    refute final =~ "sent: ",
           "a real notification was sent from a test. Page said: " <>
             inspect(push_status(final))

    assert final =~ "sending" or final =~ "disabled in this environment" or
             final =~ "no ntfy_topic" or final =~ "nothing matched" or
             final =~ "just sent",
           "no recognised push outcome on the page. It said: " <>
             inspect(push_status(final))
  end

  # The push status line, extracted for a failure message. Deliberately crude:
  # its only job is to make a red CI readable without a local reproduction.
  defp push_status(html) do
    case Regex.run(~r/push[^<]{0,120}/i, html) do
      [found] -> found
      _ -> String.slice(html, 0, 200)
    end
  end

  test "the push button is present on the Recommendations tab", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Recommendations") |> render_click()
    assert html =~ "Push top 3 to phone"
  end
end
