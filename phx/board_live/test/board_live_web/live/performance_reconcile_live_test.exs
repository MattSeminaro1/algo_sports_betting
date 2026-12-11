defmodule BoardLiveWeb.PerformanceReconcileLiveTest do
  @moduledoc """
  The Performance tab's Run check now button. NOT async: each test installs a
  fake :reconcile_runner in the application env, which is global -- two async
  tests doing that would race and each see the other's runner.
  """
  use BoardLiveWeb.ConnCase, async: false
  import Phoenix.LiveViewTest

  test "Run check now starts the reconciliation task via the runner", %{conn: conn} do
    test_pid = self()

    Application.put_env(:board_live, :reconcile_runner, fn task ->
      send(test_pid, {:ran, task})
      {:ok, "SUCCESS"}
    end)

    on_exit(fn -> Application.delete_env(:board_live, :reconcile_runner) end)

    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Performance") |> render_click()

    # The real board.db may have a check genuinely running right now, in
    # which case the button is (correctly) disabled and does nothing.
    if BoardLive.Performance.Reconcile.in_progress?(BoardLive.Performance.last_reconcile()) do
      assert render(view) =~ "Check running"
    else
      html = view |> element("button", "Run check now") |> render_click()
      assert_received {:ran, "board_live test -- no such task"}
      assert html =~ "the result shows here when the run finishes"
    end
  end

  test "Run check now says so when the task could not be started", %{conn: conn} do
    Application.put_env(:board_live, :reconcile_runner, fn _ ->
      {:error, "schtasks exited 1: ERROR: The system cannot find the file specified."}
    end)

    on_exit(fn -> Application.delete_env(:board_live, :reconcile_runner) end)

    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Performance") |> render_click()

    unless BoardLive.Performance.Reconcile.in_progress?(BoardLive.Performance.last_reconcile()) do
      html = view |> element("button", "Run check now") |> render_click()
      assert html =~ "Could not start the check"
    end
  end
end
