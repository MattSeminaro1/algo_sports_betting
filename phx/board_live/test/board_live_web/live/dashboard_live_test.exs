defmodule BoardLiveWeb.DashboardLiveTest do
  @moduledoc """
  Proves the GenServer -> PubSub -> LiveView wire without needing a real
  browser: Phoenix.LiveViewTest runs an actual LiveView process in-memory and
  lets us push a PubSub broadcast at it directly, same as BoardLive.Replay does.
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
      market: "points",
      line: 25.5,
      over_american: -115,
      under_american: 105,
      book: "testbook",
      at: DateTime.utc_now()
    }

    Phoenix.PubSub.broadcast(BoardLive.PubSub, BoardLive.Replay.topic(), {:tick, fake_quote})

    html = render(view)
    # Not an exact "Live Board (1)": BoardLive.Replay ticks for real once a
    # second in every env, this test's own subscription included, so a
    # genuine tick can land in the gap between the broadcast above and this
    # render -- observed flaky exactly that way. The count going up at all
    # (not staying at the pre-broadcast 0) is what actually matters here;
    # the fake quote's own content proves THIS broadcast specifically made
    # it into the table, which no possible count race can fake.
    assert html =~ ~r/Live Board \([1-9]\d*\)/
    assert html =~ "Test Player"
    assert html =~ "testbook"
    # -115 / +105: the odds column, and the explicit + sign on plus money so
    # it can't be misread as another negative number.
    assert html =~ "-115"
    assert html =~ "+105"
  end

  test "switching tabs shows the matching stub panel", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Coverage") |> render_click()
    assert html =~ "coverage_audit stays a Python job"
  end

  test "a broadcast match updates Matched Props and Recommendations", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    matched = %{
      player: "Aaron Judge",
      league: "MLB",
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

  test "control tab shows a checkbox per real tier, all checked by default", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Control") |> render_click()

    assert html =~ "Tier filter"

    for tier <- ~w(standard demon goblin) do
      assert has_element?(view, "input[type='checkbox'][phx-value-tier='#{tier}'][checked]")
    end
  end

  test "unchecking a tier updates BoardLive.Matcher's real filter, and re-checking restores it",
       %{conn: conn} do
    # BoardLive.Matcher.tier_filter is a real, shared, running-in-every-env
    # singleton (async: true means other test files may be reading it
    # concurrently) -- restore the default regardless of how this test ends,
    # not just on its own happy path.
    on_exit(fn -> BoardLive.Matcher.set_tier_filter(BoardLive.Matcher.all_tiers()) end)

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
    assert html =~ "What stays Python, on purpose"
  end
end
