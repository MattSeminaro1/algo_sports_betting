defmodule BoardLiveWeb.DashboardPushButtonTest do
  @moduledoc """
  The push button must not be offered when there is nothing to send.

  IN ITS OWN async: false MODULE, and that is the whole reason this is not in
  dashboard_live_test.exs. The Recommendations tab now ranks
  BoardLive.Recommendations.Universe -- a process-wide ETS pool fed by the
  board:matched topic -- so "there is nothing to send" is a claim about
  GLOBAL state. Any concurrently running test that broadcasts a match makes it
  false, and dashboard_live_test.exs broadcasts constantly.

  ExUnit runs every async module to completion before any sync one, so by the
  time this starts nothing else is publishing and an empty pool stays empty.
  """
  use BoardLiveWeb.ConnCase, async: false
  import Phoenix.LiveViewTest

  alias BoardLive.Recommendations.Universe

  setup do
    Universe.reset()
    :ok
  end

  test "the push button is disabled until there is something to send", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    html = view |> element("button", "Recommendations") |> render_click()

    # Nothing matched yet: offering a button that can only report failure is
    # worse than not offering it.
    assert html =~ "Push top 3 to phone"
    assert has_element?(view, "button[phx-click='push_shortlist'][disabled]")
  end
end
