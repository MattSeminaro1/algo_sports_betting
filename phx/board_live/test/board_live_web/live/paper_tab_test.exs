defmodule BoardLiveWeb.PaperTabTest do
  @moduledoc """
  The Paper tab, and the three things it must never say.

  This tab reports whether the recommendations would have made money, which is a
  different question from the leg rates on the Performance tab -- goblin legs land
  about 66% of the time and a 3-pick containing one pays 3.5x, which loses. Every
  test here defends a distinction that has already produced a wrong number
  somewhere in this project:

    * an UNGRADEABLE entry is not a loss, and must not reach the ROI
    * a small sample must be labelled as one, in the same breath as the figure
    * a section that cannot be measured at all must be visible, not omitted --
      and those are the sections carrying the biggest claimed EVs
  """
  use BoardLiveWeb.ConnCase, async: true
  import Phoenix.LiveViewTest

  # ------------------------------------------------------------- arithmetic

  defp row(status, payout, opts \\ []) do
    %{
      entry_id: Keyword.get(opts, :id, 1),
      slate_date: Keyword.get(opts, :slate, "2026-09-30"),
      source: "batch",
      section: Keyword.get(opts, :section, "edge"),
      confidence: "MED",
      n_legs: 2,
      breakeven: 3.2,
      ev_claimed: 0.1,
      stake: 1.0,
      status: status,
      graded_legs: Keyword.get(opts, :graded, 2),
      pushed: Keyword.get(opts, :pushed, 0),
      payout: payout,
      trigger: Keyword.get(opts, :trigger, "push"),
      legs_json: ~s([{"player":"A","stat":"hits","line":1.5,"side":"Over"}])
    }
  end

  test "an ungradeable entry never reaches the ROI" do
    # One win, one loss, one unknown. The unknown is NOT a third of the
    # denominator -- counting unknowns as losses makes the record look worse the
    # less of the board the archive can grade.
    rows = [row("won", 3.0), row("lost", 0.0), row("ungradeable", nil, graded: 0)]

    s = BoardLive.Paper.summary(rows)

    assert s.settled == 2
    assert s.ungradeable == 1
    assert_in_delta s.roi, 0.5, 0.0001
  end

  # ---------------------------------------------------------------------
  # `unresolvable`, added 2026-10-07. THREE STATES, NOT TWO.
  #
  # `ungradeable` means "no outcome for some leg YET" and paperstore.pending
  # retries it on every settle pass. `unresolvable` means never: the leg was
  # recorded before game_date existed and the `board` row that could supply one
  # has been pruned, so no future pass can change the answer. 19 of 175 entries
  # were being retried forever.
  #
  # The comment in paper.ex that this replaces claimed `ungradeable` "means no
  # answer will ever come" -- the opposite of true, and contradicting
  # paperstore.pending's own docstring. That sentence is what `unresolvable`
  # actually means.
  # ---------------------------------------------------------------------
  test "an unresolvable entry is counted, and never as a result" do
    rows = [row("won", 3.0), row("lost", 0.0, id: 2),
            row("unresolvable", nil, id: 3, graded: 1)]

    s = BoardLive.Paper.summary(rows)

    assert s.unresolvable == 1
    assert s.recorded == 3, "it left the denominator grade% is built on"
    assert s.settled == 2, "an unresolvable entry was counted as settled"
    assert s.roi == 0.5, "it reached the ROI"
  end

  test "unresolvable is not folded into ungradeable" do
    rows = [row("ungradeable", nil, graded: 0),
            row("unresolvable", nil, id: 2, graded: 1)]

    s = BoardLive.Paper.summary(rows)

    assert s.ungradeable == 1, "the two states were merged"
    assert s.unresolvable == 1
  end

  test "the section breakdown carries it too" do
    rows = [row("unresolvable", nil, graded: 1), row("won", 3.0, id: 2)]

    [d] = BoardLive.Paper.by_section(rows)

    assert d.unresolvable == 1
    assert d.gradeable_pct == 50.0, "grade% stopped reporting the gap"
  end

  test "the known statuses include it" do
    assert "unresolvable" in BoardLive.Paper.statuses()
  end

  test "the tab labels it by its REASON, not as a loss", %{conn: conn} do
    {:ok, view, _} = live(conn, "/?tab=paper")
    html = render(view)

    # Whatever is really on disk -- this asserts the vocabulary exists, which is
    # what drifts, not that tonight's archive happens to contain one.
    assert html =~ "no outcome" or html =~ "no date" or html =~ "Nothing settled",
           "the panel lost the words that distinguish unknown from never"
  end

  # ---------------------------------------------------------------------
  # A FRESH SLATE'S ROI IS BIASED DOWN, NOT MERELY NOISY.
  #
  # An all-must-hit entry is LOST on the first leg known to have missed and WON
  # only once every leg has an outcome, so while coverage is still arriving the
  # settled set fills with losses and the winners wait in `ungradeable`.
  # Measured 2026-10-11 over 256 entries, win rate by slate age: 6.9% (0-1d),
  # 10.5% (2-3d), 11.9% (4-7d), 16.1% (8d+). Monotonic.
  #
  # Same window as shared/paperstore.SETTLE_MATURITY_D, because this tab and
  # `python -m run.paper` answer the same question about one archive.
  # ---------------------------------------------------------------------
  test "today's slate is left out of the ROI" do
    today = Date.utc_today() |> Date.to_iso8601()
    old = Date.utc_today() |> Date.add(-9) |> Date.to_iso8601()

    rows = [row("won", 3.0, slate: old), row("lost", 0.0, id: 2, slate: old),
            row("lost", 0.0, id: 3, slate: today)]

    s = BoardLive.Paper.summary(rows)

    assert s.settled == 2, "a slate too young to settle reached the ROI"
    assert s.recorded == 3, "it also vanished from what was recorded"
    assert s.roi == 0.5
  end

  test "the window matches the Python side so one archive has one ROI" do
    assert BoardLive.Paper.maturity_d() == 2
  end

  test "an unreadable slate_date counts as mature rather than being dropped" do
    rows = [row("won", 3.0, slate: "not-a-date")]

    assert BoardLive.Paper.summary(rows).settled == 1
  end

  test "a pending entry is not an ungradeable one" do
    """
    Pending means the answer is coming; ungradeable means it never will. A reader
    who conflates them keeps waiting for a number that cannot arrive.
    """

    rows = [row(nil, nil), row("ungradeable", nil, graded: 0)]

    s = BoardLive.Paper.summary(rows)

    assert s.pending == 1
    assert s.ungradeable == 1
    assert s.settled == 0
  end

  test "a void entry returns the stake rather than winning or losing" do
    s = BoardLive.Paper.summary([row("void", 1.0)])

    assert s.void == 1
    assert_in_delta s.roi, 0.0, 0.0001
  end

  test "no settled entries yields no ROI rather than zero" do
    """
    0.0 would read as "broke even", which is a claim. nil reads as "unknown".
    """

    assert BoardLive.Paper.summary([row(nil, nil)]).roi == nil
  end

  test "gradeable_pct exposes a section that can never settle" do
    rows = [
      row("won", 3.0, section: "edge"),
      row("ungradeable", nil, section: "promo", graded: 0),
      row("ungradeable", nil, section: "promo", graded: 0)
    ]

    by = BoardLive.Paper.by_section(rows)
    promo = Enum.find(by, &(&1.section == "promo"))
    edge = Enum.find(by, &(&1.section == "edge"))

    assert promo.gradeable_pct == 0.0
    assert promo.roi == nil, "a section with nothing settled has no return"
    assert edge.gradeable_pct == 100.0
  end

  test "every section appears, including unmeasurable ones" do
    """
    A section absent from the table reads as fine. The ones that cannot be
    measured are where the largest claimed EVs live.
    """

    rows = [row("ungradeable", nil, section: "promo", graded: 0)]

    assert Enum.map(BoardLive.Paper.by_section(rows), & &1.section) == ["promo"]
  end

  test "batch and elixir are compared as recommenders, not merged" do
    rows = [
      %{row("won", 3.0) | source: "batch"},
      %{row("lost", 0.0) | source: "elixir"},
      %{row("ungradeable", nil, graded: 0) | source: "elixir"}
    ]

    by = BoardLive.Paper.by_source(rows)
    batch = Enum.find(by, &(&1.source == "batch"))
    elixir = Enum.find(by, &(&1.source == "elixir"))

    assert_in_delta batch.roi, 2.0, 0.0001
    assert_in_delta elixir.roi, -1.0, 0.0001
    # The elixir ungradeable entry is visible but did not reach the return.
    assert elixir.recorded == 2 and elixir.settled == 1
    assert_in_delta elixir.gradeable_pct, 50.0, 0.001
  end

  test "a recommender with nothing settled has no return rather than zero" do
    rows = [%{row("ungradeable", nil, graded: 0) | source: "elixir"}]

    elixir = hd(BoardLive.Paper.by_source(rows))

    assert elixir.roi == nil
    assert elixir.gradeable_pct == 0.0
  end

  test "the push and the simulated bettor are never summed into one ROI" do
    # push shows everything a human was sent, including under-breakeven entries;
    # auto is a bot acting on every +EV call. Summing them would report the
    # maximum of many draws as one recommendation.
    rows = [
      %{row("won", 3.0, trigger: "push") | source: "batch"},
      %{row("lost", 0.0, trigger: "auto") | source: "elixir"}
    ]

    by = BoardLive.Paper.by_trigger(rows)
    push = Enum.find(by, &(&1.trigger == "push"))
    auto = Enum.find(by, &(&1.trigger == "auto"))

    assert_in_delta push.roi, 2.0, 0.0001
    assert_in_delta auto.roi, -1.0, 0.0001
    assert length(by) == 2, "the two triggers were merged"
  end

  test "an entry with no trigger recorded counts as a push" do
    # Rows written before the column existed have it NULL. They came from the
    # daily report, so push is the truthful default -- not a third bucket.
    rows = [%{row("won", 3.0) | trigger: nil}]

    assert hd(BoardLive.Paper.by_trigger(rows)).trigger == "push"
  end

  test "the equity curve accumulates settled entries in slate order" do
    rows = [
      row("won", 3.0, slate: "2026-09-02", id: 2),
      row("lost", 0.0, slate: "2026-09-01", id: 1)
    ]

    curve = BoardLive.Paper.equity_curve(rows)

    assert Enum.map(curve, & &1.slate) == ["2026-09-01", "2026-09-02"]
    assert_in_delta List.last(curve).cumulative, 1.0, 0.0001
  end

  test "legs decode, and unreadable json is empty rather than a crash" do
    assert BoardLive.Paper.legs(row("won", 3.0)) |> length() == 1
    assert BoardLive.Paper.legs(%{legs_json: "{not json"}) == []
    assert BoardLive.Paper.legs(%{}) == []
  end

  # ----------------------------------------------------------------- the tab

  test "the tab renders against the real database without crashing", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    assert html =~ "Paper record" or html =~ "Nothing settled yet"
    assert html =~ "By recommender"
    assert html =~ "By section"
  end

  test "the entries table names the recommender", %{conn: conn} do
    # Without it the table is a list of bets with no way to tell whose they were,
    # and batch and elixir routinely recommend different leagues entirely.
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    assert html =~ ">from<", "the entries table has no recommender column"
  end

  test "the tab keeps the push and the bot visibly separate", %{conn: conn} do
    # CONDITIONAL ON THERE BEING DATA, and that is the point rather than a
    # weakening. The block renders only when entries exist -- an empty
    # "Push vs simulated bettor" table on a fresh checkout would be noise, and
    # the "Nothing settled yet" box already covers that case.
    #
    # THIS IS THE THIRD TEST THIS SESSION THAT ASSERTED ON THIS BOX'S DATA and
    # went red on CI: tests/test_agent_service_env.py did it with a real
    # claude.exe, and two tests in tests/test_slate.py did it with the wall
    # clock. A test that passes here and fails on a runner is testing the
    # machine.
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    if BoardLive.Paper.entries(1) == [] do
      assert html =~ "Nothing settled yet"
    else
      assert html =~ "Push vs simulated bettor"
      assert html =~ "They are never summed"
    end
  end

  test "the two triggers are separated by the code, not only by the page" do
    # The property the tab renders, asserted without the tab -- so it holds on a
    # machine with no paper entries at all.
    rows = [
      %{row("won", 3.0, trigger: "push") | source: "batch"},
      %{row("lost", 0.0, trigger: "auto") | source: "elixir"}
    ]

    assert length(BoardLive.Paper.by_trigger(rows)) == 2
  end

  test "the tab says a leg rate is not a return", %{conn: conn} do
    """
    The one sentence on the page that prevents the most expensive misreading:
    Performance shows 66% goblin legs, this shows what a 3-pick of them pays.
    """

    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    assert html =~ "A leg rate is not this number"
    assert html =~ "3.5x"
  end

  test "the tab says these are units and not the real ledger", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    # Matched in halves: the sentence wraps in the heex source, so the rendered
    # HTML carries a newline between "units, not" and "dollars" -- asserting on
    # the joined phrase tests the source formatting rather than the page.
    assert html =~ "these are units, not"
    assert html =~ "The real ledger is the Performance tab"
  end

  test "the tab says the two recommenders are not two rankings of one board",
       %{conn: conn} do
    # They routinely recommend different LEAGUES -- Elixir prices off live quotes
    # for the sports it streams, batch off a daily match across all of them -- so
    # reading the two ROIs as a like-for-like contest would be wrong.
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    assert html =~ "not two rankings of one board"
    assert html =~ "6.0x against 5.5x"
  end

  test "the tab says suppression can only turn a section off", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Paper") |> render_click()

    assert html =~ "Nothing here can"
  end

  # CLAUDE.md: the Docs tab has prose AND a diagram that drift independently, so
  # new behaviour gets a regression guard on the text in the same commit.
  test "the Docs tab explains the paper record and its off-only feedback", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")

    html = view |> element("button", "Docs") |> render_click()

    assert html =~ "The Paper tab: a leg rate is not money"
    assert html =~ "shared/paperstore.py"
    assert html =~ "grade% column matters as much as the ROI"
    assert html =~ "feedback is off-only"
  end

  test "clicking legs toggles one entry open and closed", %{conn: conn} do
    {:ok, view, _html} = live(conn, "/")
    view |> element("button", "Paper") |> render_click()

    first = BoardLive.Paper.entries(1)

    if first != [] do
      id = hd(first).entry_id
      opened = render_click(view, "paper_legs", %{"id" => to_string(id)})
      assert opened =~ "hide"
      closed = render_click(view, "paper_legs", %{"id" => to_string(id)})
      refute closed =~ "hide"
    end
  end
end
