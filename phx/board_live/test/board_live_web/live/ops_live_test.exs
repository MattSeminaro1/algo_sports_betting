defmodule BoardLiveWeb.OpsLiveTest do
  @moduledoc """
  The Control tab's agent-instruction form and ?tab= URLs.

  async: false -- sets the global :ops_allowed_logins and :jobs_db_path app
  env. The scratch database is load-bearing: the real data/board.db jobs table
  is polled by an agent daemon that commits and pushes whatever it finds.
  """
  use BoardLiveWeb.ConnCase, async: false
  import Phoenix.LiveViewTest

  @login "owner@example.com"

  setup do
    tmp = Path.join(System.tmp_dir!(), "board_live_ops_#{System.unique_integer([:positive])}")
    File.mkdir_p!(tmp)
    db = BoardLive.JobsFixtures.create_jobs_db(Path.join(tmp, "board.db"))

    prev =
      for k <- [:jobs_db_path, :ops_allowed_logins],
          into: %{},
          do: {k, Application.get_env(:board_live, k)}

    Application.put_env(:board_live, :jobs_db_path, db)
    Application.put_env(:board_live, :ops_allowed_logins, [@login])

    on_exit(fn ->
      Enum.each(prev, fn {k, v} -> Application.put_env(:board_live, k, v) end)
      File.rm_rf(tmp)
    end)

    :ok
  end

  defp as(conn, login), do: put_req_header(conn, "tailscale-user-login", login)

  test "?tab= opens a tab directly, for links sent to the phone", %{conn: conn} do
    {:ok, _view, html} = live(conn, "/?tab=control")
    assert html =~ "Agent instructions"

    {:ok, _view, html} = live(conn, "/?tab=nonsense")
    assert html =~ "waiting for the first tick"
  end

  test "switching tabs updates the URL", %{conn: conn} do
    {:ok, view, _} = live(conn, "/")
    view |> element("button", "Coverage") |> render_click()
    assert_patch(view, "/?tab=coverage")
  end

  test "an allowed tailnet login queues an instruction", %{conn: conn} do
    {:ok, view, _} = live(as(conn, @login), "/?tab=control")

    html = view |> form("#ops-form", %{text: "add NHL shots"}) |> render_submit()
    assert html =~ "queued as #1"
    assert html =~ "add NHL shots"

    assert [%{kind: "instruct", status: "queued", source: "board_live:" <> @login}] =
             BoardLive.Ops.Jobs.recent()
  end

  test "restart queues a restart job", %{conn: conn} do
    {:ok, view, _} = live(as(conn, @login), "/?tab=control")
    view |> element("button", "Restart daemon") |> render_click()
    assert [%{kind: "restart"}] = BoardLive.Ops.Jobs.recent()
  end

  test "a login not on the list is refused server-side, even with a forged event", %{conn: conn} do
    {:ok, view, html} = live(as(conn, "someone-else@example.com"), "/?tab=control")
    assert html =~ "Read-only: someone-else@example.com is not in OPS_ALLOWED_LOGINS"

    # The textarea is disabled in the markup; push the event anyway.
    html = render_submit(view, "ops_send", %{"text" => "rm -rf"})
    assert html =~ "not authorized"
    assert BoardLive.Ops.Jobs.recent() == []
  end

  test "no Tailscale identity at all (direct loopback) cannot queue", %{conn: conn} do
    {:ok, view, html} = live(conn, "/?tab=control")
    assert html =~ "no Tailscale identity"
    render_click(view, "ops_restart", %{})
    assert BoardLive.Ops.Jobs.recent() == []
  end

  test "daemon warning thresholds match the Python Ops page" do
    import BoardLiveWeb.DashboardLive, only: [ops_daemon_warning: 2]
    assert ops_daemon_warning(nil, []) =~ "never run"
    assert ops_daemon_warning(5_000, [%{status: "done"}]) == nil
    assert ops_daemon_warning(5_000, [%{status: "queued"}]) =~ "not being picked up"
    assert ops_daemon_warning(60, [%{status: "queued"}]) == nil
  end
end
