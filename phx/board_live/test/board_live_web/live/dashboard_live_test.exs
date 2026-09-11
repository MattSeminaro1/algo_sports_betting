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
    assert has_element?(view, "button", "Matched Props")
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
    assert html =~ "Live Board (1)"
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

  test "recommendations tab is a stub pointing at what it depends on", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Recommendations") |> render_click()
    assert html =~ "_scan_recommendations"
    assert html =~ "Matched Props being real first"
  end

  test "docs tab renders real status content, not a stub", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Docs") |> render_click()
    assert html =~ "Tab status"
    assert html =~ "Decided without waiting: replay, not the live socket"
    assert html =~ "subscription per (API key, sport)"
    assert html =~ "What stays Python, on purpose"
  end
end
