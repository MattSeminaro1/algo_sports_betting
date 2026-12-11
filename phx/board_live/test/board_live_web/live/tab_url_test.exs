defmodule BoardLiveWeb.TabUrlTest do
  @moduledoc "?tab= URLs: phone notifications link straight to a tab."
  use BoardLiveWeb.ConnCase, async: true
  import Phoenix.LiveViewTest

  test "?tab= opens a tab directly, and an unknown one falls back to Live", %{conn: conn} do
    {:ok, _view, html} = live(conn, "/?tab=control")
    assert html =~ "PrizePicks extension relay"

    {:ok, _view, html} = live(conn, "/?tab=nonsense")
    assert html =~ "waiting for the first tick"
  end

  test "switching tabs updates the URL", %{conn: conn} do
    {:ok, view, _} = live(conn, "/")
    view |> element("button", "Coverage") |> render_click()
    assert_patch(view, "/?tab=coverage")
  end
end
