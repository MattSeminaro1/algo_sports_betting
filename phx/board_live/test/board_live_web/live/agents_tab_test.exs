defmodule BoardLiveWeb.AgentsTabTest do
  @moduledoc """
  The Agents tab, and the one assertion that is a security boundary.

  BoardLive.Agents keeps its OWN list of runnable agent names rather than
  asking Python for one, because that list decides what a button on a web page
  can execute and a boundary that depends on parsing the output of the thing it
  guards is not a boundary. The cost of that choice is drift, so the drift is
  what these tests watch: `@agents` here must stay in step with AGENTS in
  agents/registry.py, and a name appearing in one and not the other fails.
  """
  use BoardLiveWeb.ConnCase, async: true
  import Phoenix.LiveViewTest

  @registry Path.expand("../../../../../agents/registry.py", __DIR__)

  test "the runnable list matches agents/registry.py" do
    # The registry defines each agent as `name="x",`. coverage_audit is
    # deliberately absent from the Elixir side: it has its own entry point and
    # its own scheduled task, so `python -m agents run coverage_audit` refuses.
    python_names =
      case File.read(@registry) do
        {:ok, src} ->
          Regex.scan(~r/^\s+name="([a-z_]+)"/m, src)
          |> Enum.map(fn [_, n] -> n end)
          |> Enum.reject(&(&1 == "coverage_audit"))
          |> Enum.sort()

        _ ->
          # Checked out without the Python side (CI runs the two separately),
          # so there is nothing to compare against and skipping is honest.
          nil
      end

    if python_names do
      assert Enum.sort(BoardLive.Agents.known()) == python_names,
             "the Elixir runnable list has drifted from agents/registry.py"
    end
  end

  test "only known names are runnable" do
    assert BoardLive.Agents.known?("analyst")
    refute BoardLive.Agents.known?("coverage_audit")
    refute BoardLive.Agents.known?("../../../etc/passwd")
    refute BoardLive.Agents.known?("analyst; rm -rf /")
  end

  test "the tab renders every agent with its role", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Agents") |> render_click()

    for name <- BoardLive.Agents.known() do
      assert html =~ name
    end

    assert html =~ "Ranks what the team should do next"
  end

  # THE PAGE MUST SAY WHICH AGENTS CAN REWRITE THE REPOSITORY. A row of
  # identical buttons where one writes a docstring and the next commits to main
  # is the interface teaching you the wrong thing.
  test "write access is visible on the page, not implied", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Agents") |> render_click()

    assert html =~ "writes"
    assert html =~ "read-only"
    assert html =~ "reverted and parked"
  end

  test "asking is described as read-only whichever agent is asked", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Agents") |> render_click()

    assert html =~ "Ask</strong> is always read-only" or
             html =~ "always read-only"
  end

  test "an empty question does nothing", %{conn: conn} do
    # ASSERTED ON THE ANSWER BLOCK, not on the word "FAILED" anywhere in the page.
    #
    # It used to `refute html =~ "FAILED"`, which is not a property of this
    # behaviour at all: `state_label/1` renders "FAILED 9h ago" as a legitimate
    # status chip whenever an agent's last scheduled run failed. So the test
    # passed or failed according to this box's run log rather than according to
    # the code -- it went red on 2026-09-30 because the pm run had failed, with
    # nothing wrong in the thing under test.
    #
    # The fourth test this week to assert on local state: a real claude.exe, the
    # wall clock twice, the paper record, and now the run log. The shape never
    # changes -- a proxy that happens to correlate with the behaviour locally.
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Agents") |> render_click()

    html =
      view
      |> element("#ask-analyst")
      |> render_submit(%{"name" => "analyst", "question" => "   "})

    # Nothing was dispatched, so no agent is busy and no answer block exists.
    refute html =~ "running…", "an empty question started a run"
    refute html =~ ~s(<pre), "an empty question produced an answer block"
  end

  # THE SECURITY PROPERTY IS "DID NOT EXECUTE", not "showed a message". A name
  # arriving over the wire selects one of BoardLive.Agents.known/0 or nothing
  # at all -- the same rule run/agent_daemon.py applies to its TARGETS table.
  # Asserting on the flash text would test the layout; this tests the gate.
  @tag :capture_log
  test "an unknown agent name is refused rather than executed", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Agents") |> render_click()

    for bad <- ["definitely_not_an_agent", "analyst; rm -rf /", "../../etc/passwd"] do
      html = render_click(view, "agent_run", %{"name" => bad})

      # Nothing was spawned: no row entered the busy state, and the rejected
      # name is not echoed back into the page.
      refute html =~ "running…"
      refute html =~ bad
    end
  end

  test "a finished run puts the answer on the page", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Agents") |> render_click()

    send(view.pid, {:agent_answer, "analyst", {:ok, "113,747 graded legs"}})

    assert render(view) =~ "113,747 graded legs"
  end

  test "a failed run says so rather than showing nothing", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Agents") |> render_click()

    send(view.pid, {:agent_answer, "sre", {:error, "rate limited"}})
    html = render(view)

    assert html =~ "FAILED"
    assert html =~ "rate limited"
  end

  # NO Application.put_env HERE, and that is the point of this comment.
  #
  # The first version of this test set `:repo_root` to a temp dir to simulate a
  # fresh checkout, inside an `async: true` module. `:repo_root` is global and
  # shared with BoardLive.Performance, Lake.Archive and Lake.Compactor, so it
  # poisoned every test running concurrently: 45 failures, none of them in this
  # file, all reported as `IO.chardata_to_string(nil)` somewhere unrelated.
  # config.exs already points :repo_root at the real repo, and
  # BoardLive.Sqlite returns [] rather than raising for a missing file, so the
  # resilience this was reaching for is better tested directly.
  test "status never raises, whatever the database is doing" do
    rows = BoardLive.Agents.status()

    assert length(rows) == length(BoardLive.Agents.known())

    for r <- rows do
      assert r.state in [:ok, :failed, :running, :orphaned, :never, :declined]
    end
  end

  test "a declined run is not rendered as a success" do
    # `declined` -- the job ran and REFUSED, because a precondition it does not
    # own was unmet. build_row/3's cond had two terminal statuses and three
    # exist, so this fell through to :ok: a green chip and an age, for a run
    # that did nothing. That is the reading runlog.Run.decline calls the worse
    # of the two wrong answers, in the surface a human actually looks at.
    now = System.system_time(:second)

    row = %{status: "declined", started_ts: now - 7200, ended_ts: now - 7190}

    assert BoardLive.Agents.state_of(row, now) == :declined
    # The other two terminal statuses still land where they did, so this is
    # a new branch rather than a reshuffled cond.
    assert BoardLive.Agents.state_of(%{row | status: "ok"}, now) == :ok
    assert BoardLive.Agents.state_of(%{row | status: "failed"}, now) == :failed
  end

  test "a report that does not exist reads as nil rather than crashing" do
    assert BoardLive.Agents.latest_report("no_such_agent") == nil
    assert BoardLive.Agents.read_report(nil) == nil
  end
end
