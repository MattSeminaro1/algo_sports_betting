defmodule BoardLiveWeb.DashboardLive do
  @moduledoc """
  The tabbed live dashboard from the design: Live Board / Matched Props /
  Recommendations / Performance / Coverage / Docs. See the Tab status table
  in the Docs tab for each tab's actual current status -- most have shipped
  real content since this line was first written and calling them all
  "stubs" stopped being true well before Coverage did.
  """
  use BoardLiveWeb, :live_view

  @max_rows 25

  @poll_interval_ms 1_000

  @tabs ~w(live matched recommendations performance coverage control history docs)

  # Control tab's agent-daemon section re-reads the jobs table every Nth
  # control poll -- the daemon is another process, so polling is the only
  # way to see it claim and finish work. 5s, same cadence the Python Ops
  # page used.
  @ops_poll_every 5

  @impl true
  def mount(_params, session, socket) do
    ops_login = session[BoardLiveWeb.TailscaleIdentity.session_key()]

    if connected?(socket) do
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.ParlaySocket.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Matcher.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Relay.Store.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Performance.topic())
      Process.send_after(self(), :poll_control, @poll_interval_ms)
    end

    {:ok,
     socket
     |> assign(:tab, "live")
     |> assign(:tick_count, 0)
     |> assign(:rows, [])
     |> assign(:match_count, 0)
     |> assign(:matches, [])
     |> assign(:tick_rate, 0.0)
     |> assign(:match_rate, 0.0)
     |> assign(:sport_stats, poll_sport_stats())
     |> assign(:tier_filter, BoardLive.Matcher.tier_filter())
     |> assign(:unmapped_markets, BoardLive.Matcher.stats().unmapped_markets)
     |> assign(:control_poll, %{at_ms: now_ms(), seen: 0, matched: 0})
     |> assign(:lake_stats, BoardLive.Lake.Monitor.stats())
     |> assign(:compactor_stats, BoardLive.Lake.Compactor.stats())
     |> assign(:purge_days, "60")
     |> assign(:purge_result, nil)
     |> assign(:relay_stats, BoardLive.Relay.Stats.stats())
     |> assign(:live_sport_filter, "all")
     |> assign(:matched_sport_filter, "all")
     |> assign(:recommendations_sport_filter, "all")
     |> assign(:reconcile_request, nil)
     |> assign(:ops_login, ops_login)
     |> assign(:ops_authorized, BoardLiveWeb.TailscaleIdentity.authorized?(ops_login))
     |> assign(:ops_text, "")
     |> assign(:ops_status, nil)
     |> assign(:ops_open, nil)
     |> assign(:ops_polls, 0)
     |> assign(:ops_jobs, [])
     |> assign(:ops_daemon_s, nil)
     |> assign(:ops_log, [])
     |> assign_performance()
     |> assign_history_placeholder()}
  end

  # ?tab=<name> selects a tab, so a link can open one directly -- the phone
  # notifications (run/coverage_audit.py -> /?tab=coverage) depend on it.
  @impl true
  def handle_params(params, _uri, socket) do
    case params["tab"] do
      tab when tab in @tabs -> {:noreply, select_tab(socket, tab)}
      _ -> {:noreply, socket}
    end
  end

  @impl true
  def handle_event("switch_tab", %{"tab" => tab}, socket) when tab in @tabs do
    {:noreply, socket |> select_tab(tab) |> push_patch(to: "/?tab=#{tab}")}
  end

  def handle_event("switch_tab", _params, socket), do: {:noreply, socket}

  # -- Control tab: agent daemon instructions (was the Python UI's Ops page) --

  def handle_event("ops_change", %{"text" => text}, socket) do
    {:noreply, assign(socket, :ops_text, text)}
  end

  def handle_event("ops_send", %{"text" => text}, socket) do
    ops_enqueue(socket, fn source -> BoardLive.Ops.Jobs.enqueue(text, source: source) end,
      clear_text?: true
    )
  end

  def handle_event("ops_restart", _params, socket) do
    ops_enqueue(socket, fn source -> BoardLive.Ops.Jobs.enqueue_restart(source: source) end,
      clear_text?: false
    )
  end

  def handle_event("ops_toggle_job", %{"id" => id}, socket) do
    id = String.to_integer(id)
    {:noreply, assign(socket, :ops_open, if(socket.assigns.ops_open == id, do: nil, else: id))}
  end

  def handle_event("filter_live_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :live_sport_filter, sport)}
  end

  def handle_event("filter_matched_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :matched_sport_filter, sport)}
  end

  def handle_event("filter_recommendations_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :recommendations_sport_filter, sport)}
  end

  def handle_event("toggle_sport", %{"sport" => sport}, socket) do
    if BoardLive.ParlaySupervisor.running?(sport) do
      BoardLive.ParlaySupervisor.stop_sport(sport)
    else
      BoardLive.ParlaySupervisor.start_sport(sport)
    end

    # Refresh immediately rather than waiting up to @poll_interval_ms for the
    # button's own effect to show up -- a control that visibly lags what it
    # just did reads as broken even when it isn't.
    {:noreply, assign(socket, :sport_stats, poll_sport_stats())}
  end

  def handle_event("toggle_tier", %{"tier" => tier}, socket) do
    new_filter =
      if tier in socket.assigns.tier_filter,
        do: List.delete(socket.assigns.tier_filter, tier),
        else: [tier | socket.assigns.tier_filter]

    BoardLive.Matcher.set_tier_filter(new_filter)
    {:noreply, assign(socket, :tier_filter, BoardLive.Matcher.tier_filter())}
  end

  def handle_event("history_query", params, socket) do
    # Marks it loaded too, so leaving the tab and coming back does not throw
    # away the query the user just ran and re-scan the archive behind them.
    {:noreply, socket |> assign_history(params) |> assign(:history_loaded?, true)}
  end

  def handle_event("compact_lake_now", _params, socket) do
    # Fire-and-forget: BoardLive.Lake.Compactor runs the actual pass off
    # its own GenServer process (see its moduledoc for why -- a
    # multi-minute real pass must never block this handler or, worse,
    # every future mount/3's own stats/0 call). :poll_control's 1s cycle
    # picks up the finished result once it lands; the reads right below
    # just mean the click reflects reality immediately rather than
    # waiting a full second for the next poll.
    BoardLive.Lake.Compactor.run_now_async()

    {:noreply,
     socket
     |> assign(:compactor_stats, BoardLive.Lake.Compactor.stats())
     |> assign(:lake_stats, BoardLive.Lake.Monitor.scan(repo_root()))}
  end

  # Starts the daily reconciliation now, via its scheduled task -- see
  # BoardLive.Performance.Reconcile for why it can't run from this process.
  # The result is only "request accepted"; the check's own outcome arrives
  # through the runs table and BoardLive.Performance.Watcher, the same way
  # the 09:00 run's does.
  def handle_event("run_reconcile", _params, socket) do
    if BoardLive.Performance.Reconcile.in_progress?(socket.assigns.last_reconcile) do
      {:noreply, socket}
    else
      result = BoardLive.Performance.Reconcile.run_now()

      {:noreply,
       assign(socket, :reconcile_request, %{at: System.os_time(:second), result: result})}
    end
  end

  def handle_event("set_purge_days", %{"days" => days}, socket) do
    {:noreply, assign(socket, :purge_days, days)}
  end

  def handle_event("purge_lake", %{"days" => days}, socket) do
    case Integer.parse(days) do
      {n, _} when n >= 0 ->
        result = BoardLive.Lake.Purge.purge!(repo_root(), n)

        {:noreply,
         socket
         |> assign(:purge_result, result)
         |> assign(:lake_stats, BoardLive.Lake.Monitor.scan(repo_root()))}

      _ ->
        {:noreply, socket}
    end
  end

  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")

  # Every Performance-tab read, in one place, as assigns. The balance
  # snapshots and recent entries used to be queried inline in the template,
  # which only re-ran when something else happened to re-render -- so a new
  # snapshot could sit unseen. As assigns, the live updates below refresh
  # the whole tab, not just the month table.
  defp assign_performance(socket) do
    rows = BoardLive.Performance.entry_rows()
    deposit_months = BoardLive.Performance.deposits_by_month()

    socket
    |> assign(:perf_summary, BoardLive.Performance.profit_summary(rows))
    |> assign(:perf_months, BoardLive.Performance.profit_by_month(rows, deposit_months))
    |> assign(:perf_legs, BoardLive.Performance.profit_by_legs(rows))
    |> assign(:perf_curve, BoardLive.Performance.profit_curve(rows))
    |> assign(:perf_snapshots, BoardLive.Performance.recent_snapshots(10))
    |> assign(:perf_entries, BoardLive.Performance.recent_entries(15))
    |> assign(:last_reconcile, BoardLive.Performance.last_reconcile())
  end

  # Re-reads available_dates/0 every query (not just at mount): the archive
  # gains a new date= partition at UTC midnight while a viewer could easily
  # still be connected from the day before, and a query tab that can never
  # see today without a page reload defeats the point of it being live.
  # THE ARCHIVE IS NOT SCANNED AT MOUNT ANY MORE.
  #
  # assign_history/2 calls BoardLive.History.query/2, which File.stream!s the
  # day's matched.jsonl and JSON-decodes up to @max_lines_scanned (500,000)
  # lines to return @default_limit (200). Measured 2026-09-16: that was
  # 2.4-2.7 SECONDS on every single page load -- paid by everyone opening the
  # dashboard, while mount assigns tab "live" and the History tab is not even
  # rendered.
  #
  # It got worse precisely BECAUSE the streaming started working. The archive
  # went from a trickle to ~900MB a day once BoardLive.Archive was actually
  # running, so the file this scans grew by orders of magnitude and the mount
  # cost grew with it. "The app is slow when everything is streaming" was a
  # literal description of the mechanism, not a coincidence.
  #
  # The dates list is cheap (a directory listing) and the History tab needs it
  # to render its picker, so that stays. Only the row scan is deferred.
  defp assign_history_placeholder(socket) do
    socket
    |> assign(:history_dates, BoardLive.History.available_dates())
    |> assign(:history_date, nil)
    |> assign(:history_player, "")
    |> assign(:history_market, "")
    |> assign(:history_tier, "")
    |> assign(:history_sport, "")
    |> assign(:history_rows, [])
    |> assign(:history_loaded?, false)
  end

  # Idempotent: switching to the tab repeatedly must not re-scan the archive
  # each time. history_query re-runs it deliberately, which is the user asking.
  defp assign_history_lazily(socket) do
    if socket.assigns[:history_loaded?] do
      socket
    else
      socket |> assign_history(%{}) |> assign(:history_loaded?, true)
    end
  end

  defp assign_history(socket, params) do
    dates = BoardLive.History.available_dates()
    prior_date = socket.assigns[:history_date]
    date = blank_to_nil(params["date"]) || prior_date || List.first(dates)
    player = Map.get(params, "player", socket.assigns[:history_player] || "")
    market = Map.get(params, "market", socket.assigns[:history_market] || "")
    tier = Map.get(params, "tier", socket.assigns[:history_tier] || "")
    sport = Map.get(params, "sport", socket.assigns[:history_sport] || "")

    rows =
      if date do
        BoardLive.History.query(date,
          player: player,
          market: blank_to_nil(market),
          tier: blank_to_nil(tier),
          sport: blank_to_nil(sport)
        )
      else
        []
      end

    socket
    |> assign(:history_dates, dates)
    |> assign(:history_date, date)
    |> assign(:history_player, player)
    |> assign(:history_market, market)
    |> assign(:history_tier, tier)
    |> assign(:history_sport, sport)
    |> assign(:history_rows, rows)
  end

  defp blank_to_nil(nil), do: nil
  defp blank_to_nil(""), do: nil
  defp blank_to_nil(s), do: s

  @impl true
  def handle_info({:tick, quote_}, socket) do
    rows = [quote_ | socket.assigns.rows] |> Enum.take(@max_rows)
    {:noreply, socket |> assign(:rows, rows) |> update(:tick_count, &(&1 + 1))}
  end

  def handle_info({:matched, matched}, socket) do
    matches = [matched | socket.assigns.matches] |> Enum.take(@max_rows)
    {:noreply, socket |> assign(:matches, matches) |> update(:match_count, &(&1 + 1))}
  end

  # BoardLive.Relay.Store broadcasts this the moment a real deposit or
  # withdrawal is captured -- the Performance tab updates immediately, not
  # on a poll interval, same as Live Board and Matched Props already do for
  # their own topics above.
  def handle_info(:transactions_updated, socket) do
    {:noreply, assign_performance(socket)}
  end

  # BoardLive.Performance.Watcher broadcasts this when board.db's account
  # tables change for ANY writer -- chiefly the daily reconciliation, a
  # separate Python process no in-VM broadcast could announce. Reloads
  # every section of the tab, including the last check's result.
  def handle_info(:performance_updated, socket) do
    {:noreply, assign_performance(socket)}
  end

  def handle_info(:poll_control, socket) do
    Process.send_after(self(), :poll_control, @poll_interval_ms)

    prev = socket.assigns.control_poll
    now = now_ms()
    matcher_stats = BoardLive.Matcher.stats()
    elapsed = now - prev.at_ms

    socket =
      socket
      |> assign(:tick_rate, rate(matcher_stats.seen - prev.seen, elapsed))
      |> assign(:match_rate, rate(matcher_stats.matched - prev.matched, elapsed))
      |> assign(:sport_stats, poll_sport_stats())
      |> assign(:unmapped_markets, matcher_stats.unmapped_markets)
      |> assign(:lake_stats, BoardLive.Lake.Monitor.stats())
      |> assign(:compactor_stats, BoardLive.Lake.Compactor.stats())
      |> assign(:relay_stats, BoardLive.Relay.Stats.stats())
      |> assign(:control_poll, %{
        at_ms: now,
        seen: matcher_stats.seen,
        matched: matcher_stats.matched
      })
      |> update(:ops_polls, &(&1 + 1))

    socket =
      if socket.assigns.tab == "control" and rem(socket.assigns.ops_polls, @ops_poll_every) == 0,
        do: assign_ops(socket),
        else: socket

    {:noreply, socket}
  end

  defp poll_sport_stats do
    for sport <- BoardLive.ParlaySupervisor.sports() do
      %{
        sport: sport,
        running?: BoardLive.ParlaySupervisor.running?(sport),
        stats: BoardLive.ParlaySocket.stats(sport)
      }
    end
  end

  defp now_ms, do: System.monotonic_time(:millisecond)

  defp select_tab(socket, tab) do
    socket = assign(socket, :tab, tab)

    case tab do
      # History is loaded HERE, on first open, not at mount -- see
      # assign_history_lazily/1 for the 2.5 seconds that bought back.
      "history" -> assign_history_lazily(socket)
      "control" -> assign_ops(socket)
      _ -> socket
    end
  end

  defp assign_ops(socket) do
    socket
    |> assign(:ops_jobs, BoardLive.Ops.Jobs.recent(15))
    |> assign(:ops_daemon_s, BoardLive.Ops.Jobs.daemon_seen_s())
    |> assign(:ops_log, BoardLive.Ops.Jobs.log_tail(30))
  end

  # The authorization check lives HERE, server-side, on every queueing event
  # -- not just in the markup hiding the form. A crafted phx-submit from a
  # page whose session carries no allowed Tailscale login is refused.
  defp ops_enqueue(socket, fun, clear_text?: clear_text?) do
    if socket.assigns.ops_authorized do
      case fun.("board_live:#{socket.assigns.ops_login}") do
        {:ok, id} ->
          {:noreply,
           socket
           |> assign(:ops_status, {:ok, "queued as ##{id}"})
           |> assign(:ops_text, if(clear_text?, do: "", else: socket.assigns.ops_text))
           |> assign_ops()}

        {:error, reason} ->
          {:noreply, assign(socket, :ops_status, {:error, reason})}
      end
    else
      {:noreply,
       assign(socket, :ops_status, {:error, "not authorized: #{ops_who(socket.assigns.ops_login)}"})}
    end
  end

  defp ops_who(nil), do: "no Tailscale identity on this request (not reached via tailscale serve)"
  defp ops_who(login), do: "#{login} is not in OPS_ALLOWED_LOGINS"

  @doc false
  # Public and pure for testing. The Python Ops page's thresholds: nil means
  # the daemon never ran; over 15 minutes with work waiting means it isn't
  # picking that work up.
  def ops_daemon_warning(nil, _jobs), do: "The agent daemon has never run on this machine."

  def ops_daemon_warning(age_s, jobs) do
    waiting? = Enum.any?(jobs, &(&1.status in ["queued", "running"]))

    if age_s > 900 and waiting?,
      do: "Agent daemon last seen #{format_age(age_s)} ago -- queued work is not being picked up.",
      else: nil
  end

  defp format_age(s) when s < 90, do: "#{s}s"
  defp format_age(s) when s < 5400, do: "#{div(s, 60)}m"
  defp format_age(s) when s < 172_800, do: "#{div(s, 3600)}h"
  defp format_age(s), do: "#{div(s, 86_400)}d"

  defp job_age(%{created_ts: ts}) when is_number(ts),
    do: format_age(max(System.os_time(:second) - trunc(ts), 0)) <> " ago"

  defp job_age(_), do: ""

  defp job_status_class("done"), do: "text-green-600"
  defp job_status_class("failed"), do: "text-red-600"
  defp job_status_class("running"), do: "text-amber-600"
  defp job_status_class(_), do: "text-gray-500"

  defp job_summary(%{status: "done", result: %{"sha" => sha} = r}) when is_binary(sha) do
    Enum.join(
      [
        String.slice(sha, 0, 7),
        if(r["pushed"], do: "pushed", else: "not pushed"),
        if(r["restart_needed"], do: "restart needed")
      ]
      |> Enum.reject(&is_nil/1),
      " · "
    )
  end

  defp job_summary(%{status: "done", result: %{"note" => note}}), do: note
  defp job_summary(%{status: "failed", result: %{"why" => why}}), do: why
  defp job_summary(_), do: ""

  @doc false
  # Coverage tab: which PrizePicks league(s) each KNOWN market_key/stat_type
  # is actually observed under RIGHT NOW, live off BoardLive.Board.all_rows/0
  # -- not a hardcoded guess. Verified against the real board before writing
  # this: "Pass Yards" et al. are carried under BOTH league="NFL" and
  # league="CFB" (BoardLive.MarketMap covers both americanfootball_nfl and
  # americanfootball_ncaaf with the identical 7 market keys), so a market_key
  # can legitimately appear under more than one league group below --
  # grouping by league, not assuming one league per market_key, is why this
  # reads live data instead of a static table.
  #
  # Returns leagues sorted so the biggest/most relevant show first: the 4
  # streamed sports' real board leagues (MLB, NFL, CFB, NBA) before anything
  # else, then alphabetically -- a known stat_type currently absent from the
  # board entirely (no rows at all, briefly, between matches) still shows
  # under "not currently on the board" rather than silently disappearing.
  defp known_markets_by_league do
    stat_to_leagues =
      BoardLive.Board.all_rows()
      |> Enum.reduce(%{}, fn row, acc ->
        Map.update(acc, row.stat_type, MapSet.new([row.league]), &MapSet.put(&1, row.league))
      end)

    by_league =
      for {market_key, stat_type} <- BoardLive.MarketMap.known_markets_map(),
          league <- leagues_for(stat_to_leagues, stat_type),
          reduce: %{} do
        acc -> Map.update(acc, league, [{market_key, stat_type}], &[{market_key, stat_type} | &1])
      end

    priority = ~w(MLB NFL CFB NBA)

    by_league
    |> Enum.sort_by(fn {league, _rows} ->
      case Enum.find_index(priority, &(&1 == league)) do
        nil -> {1, league}
        idx -> {0, idx}
      end
    end)
    |> Enum.map(fn {league, rows} -> {league, Enum.sort(rows)} end)
  end

  defp leagues_for(stat_to_leagues, stat_type) do
    case Map.get(stat_to_leagues, stat_type) do
      nil -> ["not currently on the board"]
      leagues -> MapSet.to_list(leagues)
    end
  end

  @doc false
  # Public and pure so the rate math is testable without a live poll cycle.
  # A per-second rate from a raw count delta over an elapsed window; 0.0
  # rather than a division blow-up when elapsed is 0 (the very first poll,
  # or two polls landing in the same millisecond under test).
  def rate(_delta, elapsed_ms) when elapsed_ms <= 0, do: 0.0
  def rate(delta, elapsed_ms), do: Float.round(delta * 1000 / elapsed_ms, 1)

  @impl true
  def render(assigns) do
    ~H"""
    <div class="mx-auto max-w-4xl p-6">
      <h1 class="text-2xl font-bold mb-1">Board Live</h1>
      <p class="text-sm text-gray-500 mb-4">
        Rows below are live ParlayAPI quotes over a real websocket
        (BoardLive.ParlaySocket, 4 sports). See the Docs tab for details.
      </p>

      <div class="flex gap-1 border-b mb-4 flex-wrap">
        <.tab_button tab="live" current={@tab} label={"Live Board (#{@tick_count})"} />
        <.tab_button tab="matched" current={@tab} label={"Matched Props (#{@match_count})"} />
        <.tab_button tab="recommendations" current={@tab} label="Recommendations" />
        <.tab_button tab="performance" current={@tab} label="Performance" />
        <.tab_button tab="coverage" current={@tab} label="Coverage" />
        <.tab_button tab="control" current={@tab} label="Control" />
        <.tab_button tab="history" current={@tab} label="History" />
        <.tab_button tab="docs" current={@tab} label="Docs" />
      </div>

      <div :if={@tab == "live"}>
        <.stream_filter selected={@live_sport_filter} event="filter_live_sport" />
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Sport</th>
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">Line</th>
              <th class="py-1 pr-3">Odds (O/U)</th>
              <th class="py-1 pr-3">Book</th>
              <th class="py-1 pr-3">At</th>
            </tr>
          </thead>
          <tbody>
            <tr
              :for={r <- filter_by_sport(@rows, @live_sport_filter)}
              class="border-b border-gray-100"
            >
              <td class="py-1 pr-3 font-mono text-xs">{r.sport}</td>
              <td class="py-1 pr-3">{r.player}</td>
              <td class="py-1 pr-3">{r.market}</td>
              <td class="py-1 pr-3">{r.line}</td>
              <td class="py-1 pr-3 font-mono">
                {format_odds(r.over_american)} / {format_odds(r.under_american)}
              </td>
              <td class="py-1 pr-3">{r.book}</td>
              <td class="py-1 pr-3 text-gray-400">{Calendar.strftime(r.at, "%H:%M:%S")}</td>
            </tr>
          </tbody>
        </table>
        <p :if={@rows == []} class="text-gray-400 italic">waiting for the first tick...</p>
      </div>

      <div :if={@tab == "matched"}>
        <p class="text-xs text-gray-500 mb-2">
          A live quote joined to a real PrizePicks board row by player + mapped
          market (BoardLive.MarketMap -- a subset of markets, see Docs), devigged
          with BoardLive.Devig. <code>line_match</code> is false when PrizePicks' line
          differs from the book's -- itself a signal, not an error.
        </p>
        <.stream_filter selected={@matched_sport_filter} event="filter_matched_sport" />
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Sport</th>
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">PP Line</th>
              <th class="py-1 pr-3">Book Line</th>
              <th class="py-1 pr-3">Fair P(Over)</th>
              <th class="py-1 pr-3">Tier</th>
              <th class="py-1 pr-3">Book</th>
            </tr>
          </thead>
          <tbody>
            <tr
              :for={m <- filter_by_sport(@matches, @matched_sport_filter)}
              class="border-b border-gray-100"
            >
              <td class="py-1 pr-3 font-mono text-xs">{m.sport}</td>
              <td class="py-1 pr-3">{m.player}</td>
              <td class="py-1 pr-3">{m.market}</td>
              <td class="py-1 pr-3">{m.pp_line}</td>
              <td class="py-1 pr-3">
                {m.book_line}
                <span :if={!m.line_match} class="text-amber-600" title="line differs from PrizePicks">
                  *
                </span>
              </td>
              <td class="py-1 pr-3 font-mono">{m.fair_prob_over}</td>
              <td class="py-1 pr-3">{m.pp_tier}</td>
              <td class="py-1 pr-3">{m.book}</td>
            </tr>
          </tbody>
        </table>
        <p :if={@matches == []} class="text-gray-400 italic">
          waiting for a live quote to match against the board...
        </p>
      </div>
      <div :if={@tab == "recommendations"}>
        <p class="text-xs text-gray-500 mb-2">
          Ranked by edge = |fair probability - 0.50| -- how far the devigged
          book price is from a coinflip. This is NOT PrizePicks-specific EV:
          it doesn't account for payout-tier multipliers (batch_pickem's
          price_tiers.py models those with a playing-time-adjusted
          probability curve, not ported here). A real edge signal, a
          simplified one -- see Docs.
        </p>

        <.stream_filter selected={@recommendations_sport_filter} event="filter_recommendations_sport" /> <% rec_matches =
          filter_by_sport(@matches, @recommendations_sport_filter) %>
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Sport</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">Tier</th>
              <th class="py-1 pr-3">Side</th>
              <th class="py-1 pr-3">PP Line</th>
              <th class="py-1 pr-3">Book Line</th>
              <th class="py-1 pr-3">Book(s)</th>
              <th class="py-1 pr-3">Fair Prob</th>
              <th class="py-1 pr-3">Edge</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={r <- top_recommendations(rec_matches)} class="border-b border-gray-100">
              <td class="py-1 pr-3">{r.player}</td>
              <td class="py-1 pr-3 font-mono text-xs">{r.sport}</td>
              <td class="py-1 pr-3">{r.market}</td>
              <td class="py-1 pr-3 capitalize">{r.tier}</td>
              <td class="py-1 pr-3 font-medium">{r.side}</td>
              <td class="py-1 pr-3">{r.pp_line}</td>
              <td class="py-1 pr-3">{r.book_line}</td>
              <td class="py-1 pr-3 text-xs">{Enum.join(r.books, ", ")}</td>
              <td class="py-1 pr-3 font-mono">{r.prob}</td>
              <td class="py-1 pr-3 font-mono text-green-600">+{r.edge}</td>
            </tr>
          </tbody>
        </table>
        <p :if={rec_matches == []} class="text-gray-400 italic">
          no matches yet -- Recommendations ranks Matched Props, nothing to rank
          until that tab has rows.
        </p>

        <h3 class="text-sm font-semibold mt-6 mb-1">Possible parlays (same-team pairs)</h3>
        <p class="text-xs text-gray-500 mb-2">
          NOT a measured correlation study -- same team is a CANDIDATE signal
          (what batch_pickem/correlation.py exists to verify empirically
          against a season of game logs this app doesn't have), and Joint
          Prob below assumes INDEPENDENCE (p1 x p2), not a measured joint
          rate. Multiplier and Breakeven are the real PrizePicks 2-pick Power
          numbers (BoardLive.Payouts, measured off real placed entries). See
          Docs for why this is directionally conservative, not optimistic,
          if teammates really are positively correlated.
        </p>
        <% pairs = BoardLive.Correlation.candidate_pairs(rec_matches) %>
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Team</th>
              <th class="py-1 pr-3">Leg 1</th>
              <th class="py-1 pr-3">Leg 2</th>
              <th class="py-1 pr-3">Joint Prob</th>
              <th class="py-1 pr-3">Multiplier</th>
              <th class="py-1 pr-3">Breakeven</th>
              <th class="py-1 pr-3">EV</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={p <- pairs} class="border-b border-gray-100">
              <td class="py-1 pr-3 font-mono text-xs">{p.team}</td>
              <td class="py-1 pr-3">
                {p.leg_a.side} {p.leg_a.player} {p.leg_a.market} {p.leg_a.pp_line}
              </td>
              <td class="py-1 pr-3">
                {p.leg_b.side} {p.leg_b.player} {p.leg_b.market} {p.leg_b.pp_line}
              </td>
              <td class="py-1 pr-3 font-mono">{p.joint_prob_independent}</td>
              <td class="py-1 pr-3 font-mono">{p.multiplier}x</td>
              <td class="py-1 pr-3 font-mono">{p.breakeven_prob}</td>
              <td class={[
                "py-1 pr-3 font-mono",
                if(p.ev > 0, do: "text-green-600", else: "text-gray-400")
              ]}>
                {if p.ev > 0, do: "+"}{p.ev}
              </td>
            </tr>
          </tbody>
        </table>
        <p :if={pairs == []} class="text-gray-400 italic">
          no same-team pairs among current matches yet
        </p>

        <h3 class="text-sm font-semibold mt-6 mb-1">Possible legs (2-6 leg parlays)</h3>
        <p class="text-xs text-gray-500 mb-2">
          General parlay construction, not a correlation candidate list --
          the opposite requirement from the table above: every parlay here
          needs AT LEAST 2 DIFFERENT TEAMS, so a suggestion is never quietly
          a same-game stack. Each player contributes only their single
          best-edge leg, drawn from the top 12 legs by edge (combinations
          grow fast: capping the pool is what keeps this instant rather than
          exhaustive). Joint Prob is still INDEPENDENCE-assumed per leg --
          same caveat as every other EV number on this page, worse the more
          legs you add, since each extra independence-assumed leg compounds
          the same unverified assumption. Multiplier/Breakeven are the real
          PrizePicks Power numbers for that many legs.
        </p>
        <% parlays = BoardLive.ParlayBuilder.possible_parlays(rec_matches) %>
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Legs</th>
              <th class="py-1 pr-3">Teams</th>
              <th class="py-1 pr-3">Picks</th>
              <th class="py-1 pr-3">Joint Prob</th>
              <th class="py-1 pr-3">Multiplier</th>
              <th class="py-1 pr-3">Breakeven</th>
              <th class="py-1 pr-3">EV</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={p <- parlays} class="border-b border-gray-100">
              <td class="py-1 pr-3">{p.size}</td>
              <td class="py-1 pr-3 font-mono text-xs">{Enum.join(p.teams, ", ")}</td>
              <td class="py-1 pr-3 text-xs">
                <div :for={leg <- p.legs}>{leg.side} {leg.player} {leg.market} {leg.pp_line}</div>
              </td>
              <td class="py-1 pr-3 font-mono">{p.joint_prob_independent}</td>
              <td class="py-1 pr-3 font-mono">{p.multiplier}x</td>
              <td class="py-1 pr-3 font-mono">{p.breakeven_prob}</td>
              <td class={[
                "py-1 pr-3 font-mono",
                if(p.ev > 0, do: "text-green-600", else: "text-gray-400")
              ]}>
                {if p.ev > 0, do: "+"}{p.ev}
              </td>
            </tr>
          </tbody>
        </table>
        <p :if={parlays == []} class="text-gray-400 italic">
          need at least 2 different teams among current matches to build a parlay
        </p>
      </div>
      <div :if={@tab == "performance"}>
        <% s = @perf_summary %> <% balance = List.first(@perf_snapshots) %>
        <div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
          <.stat_tile label="Balance" value={format_cents(balance && balance.credit_cents)}>
            {if balance, do: "as of #{format_epoch(balance.ts)}", else: "no snapshot yet"}
          </.stat_tile>
          <.stat_tile label="Profit" value={format_signed_cents(s.net_cents)} tone={s.net_cents}>
            ROI {format_pct(s.roi)} on {format_cents(s.staked_cents)} staked
          </.stat_tile>
          <.stat_tile label="Record" value={"#{s.wins}–#{s.losses}"}>
            {format_pct(s.hit_rate, false)} of {s.n} settled entries returned more than their stake
          </.stat_tile>
          <.stat_tile label="Open" value={"#{s.open_n}"}>
            {format_cents(s.open_stake_cents)} still riding
          </.stat_tile>
          <.stat_tile label="Voided" value={"#{s.void_n}"}>
            {format_cents(s.void_cents)} refunded; not counted as losses
          </.stat_tile>
        </div>

        <div class="border rounded p-3 mb-4">
          <div class="flex flex-wrap items-baseline justify-between gap-2 mb-1">
            <h3 class="text-sm font-semibold">Cumulative profit</h3>
            <span class="text-xs text-gray-500">
              every settled entry in the order it was placed; hover a point for that entry
            </span>
          </div>
          <.profit_chart points={@perf_curve} />
        </div>

        <.reconcile_panel run={@last_reconcile} request={@reconcile_request} />

        <h3 class="text-sm font-semibold mb-1">By month: profit, deposits &amp; withdrawals</h3>
        <p class="text-xs text-gray-500 mb-2">
          Profit is on settled, non-void entries. Deposits and withdrawals
          come from PrizePicks' ledger, which only reaches back so far --
          a "-" means no ledger data for that month, not $0.
        </p>
        <div class="overflow-x-auto mb-4">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">Month</th>
                <th class="py-1 pr-3 text-right">Entries</th>
                <th class="py-1 pr-3 text-right">Record</th>
                <th class="py-1 pr-3 text-right">Staked</th>
                <th class="py-1 pr-3 text-right">Profit</th>
                <th class="py-1 pr-3 text-right">ROI</th>
                <th class="py-1 pr-3 text-right">Deposited</th>
                <th class="py-1 pr-3 text-right">Withdrawn</th>
              </tr>
            </thead>
            <tbody>
              <tr :for={m <- @perf_months} class="border-b border-gray-100">
                <td class="py-1 pr-3 whitespace-nowrap">{m.label}</td>
                <td class="py-1 pr-3 text-right">{m.n}</td>
                <td class="py-1 pr-3 text-right font-mono">{m.wins}–{m.losses}</td>
                <td class="py-1 pr-3 text-right font-mono">{format_cents(m.staked_cents)}</td>
                <td class={["py-1 pr-3 text-right font-mono", tone_class(m.net_cents)]}>
                  {if m.n > 0, do: format_signed_cents(m.net_cents), else: "-"}
                </td>
                <td class={["py-1 pr-3 text-right font-mono", tone_class(m.net_cents)]}>
                  {format_pct(m.roi)}
                </td>
                <td class="py-1 pr-3 text-right font-mono">
                  {if m.ledger, do: format_cents(m.ledger.deposited_cents), else: "-"}
                </td>
                <td class="py-1 pr-3 text-right font-mono">
                  {if m.ledger, do: format_cents(m.ledger.withdrawn_cents), else: "-"}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p :if={@perf_months == []} class="text-gray-400 italic mb-4">
          no entries or transactions rows yet
        </p>

        <h3 class="text-sm font-semibold mb-1">By entry type</h3>
        <p class="text-xs text-gray-500 mb-2">
          Which kinds of entry actually make money -- game mode and number of legs, most played first.
        </p>
        <div class="overflow-x-auto mb-4">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">Mode</th>
                <th class="py-1 pr-3 text-right">Legs</th>
                <th class="py-1 pr-3 text-right">Entries</th>
                <th class="py-1 pr-3 text-right">Hit rate</th>
                <th class="py-1 pr-3 text-right">Staked</th>
                <th class="py-1 pr-3 text-right">Profit</th>
                <th class="py-1 pr-3 text-right">ROI</th>
              </tr>
            </thead>
            <tbody>
              <tr :for={t <- @perf_legs} class="border-b border-gray-100">
                <td class="py-1 pr-3">{t.game_mode || "-"}</td>
                <td class="py-1 pr-3 text-right">{t.legs}</td>
                <td class="py-1 pr-3 text-right">
                  {t.n}<span :if={t.n < 10} class="text-xs text-gray-400" title="too few to judge">*</span>
                </td>
                <td class="py-1 pr-3 text-right font-mono">{format_pct(t.hit_rate, false)}</td>
                <td class="py-1 pr-3 text-right font-mono">{format_cents(t.staked_cents)}</td>
                <td class={["py-1 pr-3 text-right font-mono", tone_class(t.net_cents)]}>
                  {format_signed_cents(t.net_cents)}
                </td>
                <td class={["py-1 pr-3 text-right font-mono", tone_class(t.net_cents)]}>
                  {format_pct(t.roi)}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p :if={Enum.any?(@perf_legs, &(&1.n < 10))} class="text-xs text-gray-400 mb-4">
          * fewer than 10 entries -- too few for the ROI to mean much
        </p>

        <h3 class="text-sm font-semibold mb-1">Recent entries</h3>
        <div class="overflow-x-auto mb-4">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">Placed</th>
                <th class="py-1 pr-3">Mode</th>
                <th class="py-1 pr-3">Sport</th>
                <th class="py-1 pr-3 text-right">Legs</th>
                <th class="py-1 pr-3 text-right">Bet</th>
                <th class="py-1 pr-3 text-right">Won</th>
                <th class="py-1 pr-3 text-right">Profit</th>
                <th class="py-1 pr-3">Result</th>
              </tr>
            </thead>
            <tbody>
              <tr :for={e <- @perf_entries} class="border-b border-gray-100">
                <td class="py-1 pr-3 text-gray-500 whitespace-nowrap">{format_iso(e.created_at)}</td>
                <td class="py-1 pr-3 text-xs">{e.game_mode}</td>
                <td class="py-1 pr-3 font-mono text-xs">{e.sport}</td>
                <td class="py-1 pr-3 text-right">{e.parlay_count}</td>
                <td class="py-1 pr-3 text-right font-mono">{format_cents(e.amount_bet_cents)}</td>
                <td class="py-1 pr-3 text-right font-mono">{format_cents(e.amount_won_cents)}</td>
                <td class={["py-1 pr-3 text-right font-mono", tone_class(entry_profit(e))]}>
                  {if entry_profit(e), do: format_signed_cents(entry_profit(e)), else: "-"}
                </td>
                <td class="py-1 pr-3"><.result_badge result={e.result} /></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p :if={@perf_entries == []} class="text-gray-400 italic">no entries rows yet</p>

        <details class="mb-3">
          <summary class="text-sm font-semibold cursor-pointer">Balance snapshots</summary>
          <div class="overflow-x-auto">
            <table class="w-full text-sm mt-2">
              <thead>
                <tr class="text-left border-b">
                  <th class="py-1 pr-3">At</th>
                  <th class="py-1 pr-3 text-right">Credit</th>
                  <th class="py-1 pr-3 text-right">Withdrawable</th>
                  <th class="py-1 pr-3 text-right">Deposited (lifetime)</th>
                  <th class="py-1 pr-3 text-right">Won (lifetime)</th>
                </tr>
              </thead>
              <tbody>
                <tr :for={snap <- @perf_snapshots} class="border-b border-gray-100">
                  <td class="py-1 pr-3 text-gray-500">{format_epoch(snap.ts)}</td>
                  <td class="py-1 pr-3 text-right font-mono">{format_cents(snap.credit_cents)}</td>
                  <td class="py-1 pr-3 text-right font-mono">
                    {format_cents(snap.withdrawable_cents)}
                  </td>
                  <td class="py-1 pr-3 text-right font-mono">{format_cents(snap.deposited_cents)}</td>
                  <td class="py-1 pr-3 text-right font-mono">{format_cents(snap.won_cents)}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p :if={@perf_snapshots == []} class="text-gray-400 italic">
            no account_snapshots rows yet -- run `python -m prediction.pp_account`
          </p>
        </details>

        <details>
          <summary class="text-sm font-semibold cursor-pointer">
            How these numbers are computed
          </summary>
          <div class="text-xs text-gray-600 space-y-2 mt-2">
            <p>
              Everything here is read straight from <code>data/board.db</code>
              by <code>BoardLive.Performance</code>
              (read-only). Profit, ROI and
              record follow the same rules as <code>accountstore.pnl()</code>:
              only settled entries count, and refunded/cancelled/void entries
              are left out entirely -- their stake came back, so they are
              neither wins nor losses. A "win" in the record is an entry that
              returned more than its stake, so a partial win or cash-out above
              stake counts and one below does not.
            </p>
            <p>
              <strong>Live:</strong>
              a deposit or withdrawal captured by the browser extension shows up
              the moment <code>BoardLive.Relay.Store.record_transactions/3</code>
              writes it, and anything written by another process (the daily
              check, a manual <code>pp_account</code>
              poll) shows up within a second, via <code>BoardLive.Performance.Watcher</code>.
              Months use <code>strftime('%Y-%m', created_at)</code>, the same
              boundary as <code>accountstore.months/0</code>.
            </p>
            <p>
              Not ported: accountstore's per-entry payout ladders,
              pick_protection and promo_tag handling -- see Docs for why that
              stays Python.
            </p>
          </div>
        </details>
      </div>
      <div :if={@tab == "coverage"}>
        <p class="text-xs text-gray-500 mb-3">
          <code>run/coverage_audit.py</code> is a DIFFERENT thing and stays Python
          -- it patches <code>batch_pickem/league_markets.py</code>'s
          own hand-curated table and commits, which needs the judgment calls
          its own docstring describes ("Player Touchdowns" scored a perfect
          token-overlap match against the wrong market). This tab doesn't
          show its results. What follows is the OTHER coverage question:
          given the in-memory board BoardLive.Board already holds, how does
          a live quote actually get matched against it, and how much of the
          real board is even reachable that way.
        </p>

        <h3 class="text-sm font-semibold mt-4 mb-1">How a quote gets matched, in order</h3>
        <p class="text-xs text-gray-500 mb-2">
          <code>BoardLive.Matcher.match/3</code>, one <code>with</code> chain --
          every step below has to succeed, in this order, or the quote is
          simply not matched (never matched wrong; see BoardLive.MarketMap's
          own moduledoc for why a guess is worse than a miss).
        </p>
        <ol class="list-decimal pl-5 text-sm space-y-1 mb-3">
          <li>
            <strong>Name join.</strong>
            <code>BoardLive.Names.name_key(quote.player)</code>
            looks up <code>BoardLive.Board</code>'s
            in-memory index -- the same normalization <code>shared/names.py</code>
            uses, so "A. Judge" and "Aaron Judge"
            key identically. No board rows for this name at all -> no match.
          </li>
          <li>
            <strong>Market join.</strong>
            <code>BoardLive.MarketMap.to_stat_type/1</code> converts the quote's ParlayAPI
            market key (e.g. <code>player_home_runs</code>) to a PrizePicks
            stat_type string (e.g. <code>"Home Runs"</code>) -- the table
            below. A market key not in that table (see "Unmapped markets" on
            the Control tab for what's actually being missed live) fails
            here, before any board row is even filtered.
          </li>
          <li>
            <strong>Stat + tier filter.</strong>
            Of the board rows for that player, keep only the ones whose <code>stat_type</code>
            matches AND whose <code>tier</code>
            is currently
            enabled (Control tab's tier checkboxes -- standard/demon/goblin).
            Unchecking a tier here means a quote can satisfy every other
            step and still not match.
          </li>
          <li>
            <strong>Devig.</strong>
            <code>BoardLive.Devig.devig_two_way/2</code> needs real American
            odds on both sides of the quote. A quote with a missing or
            malformed price fails here regardless of how well everything
            else lines up -- it isn't a real two-way price.
          </li>
          <li>
            <strong>Line selection.</strong>
            Among whatever board rows survive every step above, the CLOSEST
            line to the quote's own line wins
            (<code>Enum.min_by(&abs(row.line - quote.line))</code>) -- not
            necessarily an exact match. The result carries
            <code>line_match: row.line_score == quote.line</code>
            as an
            honest flag rather than silently picking only exact lines,
            since PrizePicks and a given book often disagree by half a
            point on the same real leg.
          </li>
        </ol>

        <h3 class="text-sm font-semibold mt-4 mb-1">
          The {map_size(BoardLive.MarketMap.known_markets_map())} markets step 2 actually knows,
          by league
        </h3>
        <p class="text-xs text-gray-500 mb-2">
          A deliberate subset of <code>batch_pickem/league_markets.py</code>'s
          full,
          hand-curated table -- just the markets observed live across the 4
          streamed sports (baseball_mlb, americanfootball_nfl,
          americanfootball_ncaaf, basketball_nba), verified against real
          stat_type strings pulled from the board. Anything not listed here
          is real, narrower coverage, not a bug -- see the Docs tab's
          BoardLive.MarketMap section for the full reasoning and its one
          known ambiguity (<code>player_strikeouts</code>).
        </p>
        <p class="text-xs text-gray-500 mb-2">
          Grouped by <code>board.league</code> (the board row's own field --
          PrizePicks' spelling, e.g. "CFB" for college football, not
          ParlayAPI's <code>americanfootball_ncaaf</code>), computed live
          off <code>BoardLive.Board.all_rows/0</code> right now -- not a
          hardcoded guess. A market key can legitimately appear under more
          than one league: every football stat_type below is genuinely
          carried under BOTH "NFL" and "CFB" on the real board, since
          BoardLive.MarketMap makes no distinction between them (nothing in
          BoardLive.Matcher.match/3 checks league/sport at all -- name +
          stat_type + tier is the entire join, see step 1 above).
        </p>
        <div :for={{league, rows} <- known_markets_by_league()} class="mb-4">
          <h4 class="text-xs font-semibold text-gray-600 mb-1">
            {league} ({length(rows)})
          </h4>
          <table class="w-full text-sm mb-1">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">ParlayAPI market key</th>
                <th class="py-1 pr-3">PrizePicks stat_type</th>
              </tr>
            </thead>
            <tbody>
              <tr :for={{market_key, stat_type} <- rows} class="border-b border-gray-100">
                <td class="py-1 pr-3 font-mono text-xs">{market_key}</td>
                <td class="py-1 pr-3">{stat_type}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="text-xs text-gray-500">
          The real-time gap in step 2 -- market keys actually seen live that
          aren't in this table yet -- is the Control tab's "Unmapped
          markets" section, not repeated here: it's live, per-run counter
          state, and belongs where the tier filter and stream on/off
          controls already are.
        </p>
      </div>
      <div :if={@tab == "control"}>
        <p class="text-xs text-gray-500 mb-3">
          Rates are computed over a 1s poll window, not a running average --
          expect them to jitter tick to tick. Stopping a sport calls
          Supervisor.terminate_child/2 on its BoardLive.ParlaySocket; starting
          it back up calls Supervisor.restart_child/2 -- the connection
          reopens fresh (session_frames and delay_ms both reset), not resumed.
        </p>

        <div class="flex gap-6 mb-4">
          <div>
            <div class="text-2xl font-mono">{@tick_rate}/s</div>
            <div class="text-xs text-gray-500">quotes reaching the matcher</div>
          </div>
          <div>
            <div class="text-2xl font-mono">{@match_rate}/s</div>
            <div class="text-xs text-gray-500">matched against the board</div>
          </div>
        </div>

        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Sport</th>
              <th class="py-1 pr-3">On</th>
              <th class="py-1 pr-3">Connected</th>
              <th class="py-1 pr-3">Published</th>
              <th class="py-1 pr-3">Backoff</th>
              <th class="py-1 pr-3"></th>
            </tr>
          </thead>
          <tbody>
            <tr :for={s <- @sport_stats} class="border-b border-gray-100">
              <td class="py-1 pr-3 font-mono">{s.sport}</td>
              <td class="py-1 pr-3">
                <span :if={s.running?} class="text-green-600">on</span>
                <span :if={!s.running?} class="text-gray-400">off</span>
              </td>
              <td class="py-1 pr-3">
                {if is_map(s.stats) and s.stats.connected?, do: "yes", else: "no"}
              </td>
              <td class="py-1 pr-3">{if is_map(s.stats), do: s.stats.published_count, else: "-"}</td>
              <td class="py-1 pr-3">{if is_map(s.stats), do: "#{s.stats.delay_ms}ms", else: "-"}</td>
              <td class="py-1 pr-3">
                <button
                  phx-click="toggle_sport"
                  phx-value-sport={s.sport}
                  class="px-2 py-1 text-xs rounded border border-gray-300 hover:bg-gray-50"
                >
                  {if s.running?, do: "Stop", else: "Start"}
                </button>
              </td>
            </tr>
          </tbody>
        </table>

        <h3 class="text-sm font-semibold mt-5 mb-1">Tier filter (matching, not the stream)</h3>
        <p class="text-xs text-gray-500 mb-2">
          Restricts which PrizePicks tiers BoardLive.Matcher will match
          against -- a book quote for a tier you've unchecked here is simply
          never matched (and so never reaches Matched Props, Recommendations,
          or the archive), even while every sport above stays streaming.
          This doesn't touch BoardLive.ParlaySocket at
          all: the quotes still flow, only the join to the board is filtered.
          Unchecking every tier stops matching (and therefore match-driven
          streaming output) entirely without stopping a single connection.
        </p>
        <div class="flex gap-4">
          <label
            :for={tier <- BoardLive.Matcher.all_tiers()}
            class="flex items-center gap-1 text-sm capitalize"
          >
            <input
              type="checkbox"
              checked={tier in @tier_filter}
              phx-click="toggle_tier"
              phx-value-tier={tier}
            /> {tier}
          </label>
        </div>

        <h3 class="text-sm font-semibold mt-6 mb-1">Unmapped markets</h3>
        <p class="text-xs text-gray-500 mb-2">
          ParlayAPI market keys seen live that BoardLive.MarketMap has no
          stat_type for -- the same gap run/coverage_audit.py surfaces for
          the Python side, now visible here too. Deliberately just a
          count, not a guess: MarketMap's own moduledoc explains why a
          wrong guess is worse than the current "simply doesn't match"
          failure mode, so this is for a human to check against the real
          board and decide, not something this page fills in on its own.
        </p>
        <p :if={@unmapped_markets == %{}} class="text-gray-400 italic">
          none seen this run
        </p>
        <table :if={@unmapped_markets != %{}} class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Market key</th>
              <th class="py-1 pr-3">Times seen</th>
            </tr>
          </thead>
          <tbody>
            <tr
              :for={{market, count} <- Enum.sort_by(@unmapped_markets, fn {_k, v} -> -v end)}
              class="border-b border-gray-100"
            >
              <td class="py-1 pr-3 font-mono">{market}</td>
              <td class="py-1 pr-3">{count}</td>
            </tr>
          </tbody>
        </table>

        <h3 class="text-sm font-semibold mt-6 mb-1">Data lake</h3>

        <p class="text-xs text-gray-500 mb-2">
          BoardLive.Lake.Monitor scans data/events every 5 minutes;
          BoardLive.Lake.Compactor gzips finished (non-today) partitions
          hourly (plus shortly after boot, and immediately if a scan finds
          the lake over its warn threshold below), verifying byte-for-byte
          before deleting the original -- see the Docs tab for the full
          safety story. Numbers below are from those cached scans, not
          recomputed on every click.
        </p>

        <div :if={@lake_stats} class="flex flex-wrap gap-6 mb-3">
          <div>
            <div class={[
              "text-2xl font-mono",
              @lake_stats.over_warn? && "text-red-600"
            ]}>
              {format_bytes(@lake_stats.total_bytes)}
            </div>

            <div class="text-xs text-gray-500">
              total on disk (warn at {format_bytes(@lake_stats.warn_bytes)})
            </div>
          </div>

          <div>
            <div class="text-2xl font-mono">{@lake_stats.raw_files}</div>
            <div class="text-xs text-gray-500">raw .jsonl partitions</div>
          </div>

          <div>
            <div class="text-2xl font-mono">{@lake_stats.compressed_files}</div>
            <div class="text-xs text-gray-500">compressed .jsonl.gz partitions</div>
          </div>

          <div>
            <div class="text-2xl font-mono">{@lake_stats.days}</div>
            <div class="text-xs text-gray-500">
              days on disk ({@lake_stats.oldest_date || "-"} to {@lake_stats.newest_date || "-"})
            </div>
          </div>
        </div>

        <p :if={@lake_stats && @lake_stats.over_warn?} class="text-sm text-red-600 mb-3">
          Over the configured warn threshold -- consider purging old partitions below.
        </p>

        <p :if={!@lake_stats} class="text-gray-400 italic mb-3">
          BoardLive.Lake.Monitor isn't running (normal with :start_archive
          false, e.g. under `mix test`).
        </p>

        <div class="flex items-center gap-3 mb-4">
          <button
            phx-click="compact_lake_now"
            class="px-3 py-1 text-xs rounded border border-gray-300 hover:bg-gray-50"
          >
            Compact now
          </button>

          <span :if={@compactor_stats} class="text-xs text-gray-500">
            last run {format_epoch_dt(@compactor_stats.at)}: compacted {@compactor_stats.partitions},
            failed {@compactor_stats.failed}, saved {format_bytes(@compactor_stats.saved)}
          </span>

          <span :if={!@compactor_stats} class="text-xs text-gray-400 italic">
            no compaction run yet this boot
          </span>
        </div>

        <form
          id="purge-lake-form"
          phx-change="set_purge_days"
          phx-submit="purge_lake"
          class="flex items-end gap-3"
        >
          <div>
            <label class="block text-xs text-gray-500">Purge partitions older than (days)</label>
            <input
              type="number"
              name="days"
              min="0"
              value={@purge_days}
              class="border rounded px-2 py-1 w-24"
            />
          </div>

          <button
            type="submit"
            data-confirm={"Permanently delete every data/events partition older than #{@purge_days} day(s)? This cannot be undone."}
            class="px-3 py-1 text-xs rounded border border-red-300 text-red-700 hover:bg-red-50"
          >
            Purge
          </button>
        </form>

        <p :if={@purge_result} class="text-xs text-gray-500 mt-2">
          Last purge: deleted {@purge_result.deleted_dirs} partition(s), freed {format_bytes(
            @purge_result.freed_bytes
          )}.
        </p>

        <h3 class="text-sm font-semibold mt-6 mb-1">PrizePicks extension relay</h3>
        <p class="text-xs text-gray-500 mb-2">
          BoardLive.Relay listens on 127.0.0.1:{Application.get_env(
            :board_live,
            :relay_port,
            8788
          )} -- the real bridge port. Cut over 2026-09-14: <code>prediction/pickem_bridge.py</code>
          is stopped (its scheduled
          task disabled) and <code>prediction/pickem_extension/relay.js</code>'s
          real traffic now lands here, writing board/account rows into the
          same data/board.db tables Python's bridge used -- a labeled
          subset, see Docs for exactly what's still nil going forward.
        </p>
        <div :if={@relay_stats} class="flex flex-wrap gap-6 mb-3">
          <div>
            <div class="text-2xl font-mono">{@relay_stats.clients}</div>
            <div class="text-xs text-gray-500">extension tab(s) connected</div>
          </div>
          <div>
            <div class="text-2xl font-mono">{@relay_stats.frames}</div>
            <div class="text-xs text-gray-500">frames received this run</div>
          </div>
          <div>
            <div class="text-2xl font-mono">{@relay_stats.slips}</div>
            <div class="text-xs text-gray-500">slip snapshots</div>
          </div>
          <div>
            <div class="text-2xl font-mono">{@relay_stats.api_frames}</div>
            <div class="text-xs text-gray-500">PrizePicks API frames seen (board/account parsed)</div>
          </div>
          <div>
            <div class="text-2xl font-mono">{format_bytes(@relay_stats.capture_bytes)}</div>
            <div class="text-xs text-gray-500">raw capture written this run</div>
          </div>
        </div>
        <p :if={!@relay_stats} class="text-gray-400 italic mb-3">
          BoardLive.Relay isn't running (normal with :start_archive false,
          e.g. under `mix test`).
        </p>

        <h3 id="ops" class="text-sm font-semibold mt-6 mb-1">Agent instructions</h3>
        <p class="text-xs text-gray-500 mb-2">
          Queues work for <code>run/agent_daemon.py</code>
          via the <code>jobs</code>
          table in data/board.db. <strong>It runs unattended on this machine, then commits to main and pushes. Nobody reviews it first.</strong>
          Replaces the retired Python UI's Ops page. Only tailnet logins in
          <code>OPS_ALLOWED_LOGINS</code>
          can queue.
        </p>
        <p :if={ops_daemon_warning(@ops_daemon_s, @ops_jobs)} class="text-xs text-red-600 mb-2">
          {ops_daemon_warning(@ops_daemon_s, @ops_jobs)}
        </p>
        <p :if={!@ops_authorized} class="text-xs text-amber-700 mb-2">
          Read-only: {ops_who(@ops_login)}.
        </p>
        <form id="ops-form" phx-change="ops_change" phx-submit="ops_send" class="mb-2">
          <textarea
            name="text"
            rows="3"
            maxlength={BoardLive.Ops.Jobs.max_text()}
            disabled={!@ops_authorized}
            placeholder="e.g. add NHL shots on goal to the market map"
            class="w-full border rounded p-2 text-sm font-mono"
          >{@ops_text}</textarea>
          <div class="flex flex-wrap items-center gap-3 mt-1">
            <button
              type="submit"
              disabled={!@ops_authorized}
              data-confirm="Run this unattended? It will commit to main and push."
              class="px-3 py-1 text-sm rounded bg-blue-600 text-white disabled:opacity-40"
            >
              Run it
            </button>
            <button
              type="button"
              phx-click="ops_restart"
              disabled={!@ops_authorized}
              data-confirm="Restart the agent daemon?"
              class="px-3 py-1 text-sm rounded border disabled:opacity-40"
            >
              Restart daemon
            </button>
            <span
              :if={@ops_status}
              class={["text-xs", if(elem(@ops_status, 0) == :ok, do: "text-green-600", else: "text-red-600")]}
            >
              {elem(@ops_status, 1)}
            </span>
          </div>
        </form>
        <table :if={@ops_jobs != []} class="w-full text-xs mb-2">
          <tbody>
            <%= for job <- @ops_jobs do %>
              <tr
                class="border-b border-gray-100 cursor-pointer align-top"
                phx-click="ops_toggle_job"
                phx-value-id={job.id}
              >
                <td class="py-1 pr-2 font-mono">#{job.id}</td>
                <td class={["py-1 pr-2", job_status_class(job.status)]}>{job.status}</td>
                <td class="py-1 pr-2 text-gray-500 whitespace-nowrap">{job_age(job)}</td>
                <td class="py-1 pr-2">
                  {if job.kind == "restart", do: "restart the daemon", else: job.text}
                  <div class="text-gray-500">{job_summary(job)}</div>
                </td>
              </tr>
              <tr :if={@ops_open == job.id and is_map(job.result)}>
                <td colspan="4" class="pb-2">
                  <pre :if={job.result["said"]} class="whitespace-pre-wrap text-xs bg-gray-50 p-2">{job.result["said"]}</pre>
                  <pre :if={job.result["stat"]} class="whitespace-pre-wrap text-xs bg-gray-50 p-2">{job.result["stat"]}</pre>
                  <pre :if={job.result["patch"]} class="overflow-x-auto text-xs bg-gray-50 p-2">{job.result["patch"]}{if job.result["patch_truncated"], do: "\n… (truncated)"}</pre>
                </td>
              </tr>
            <% end %>
          </tbody>
        </table>
        <p :if={@ops_jobs == []} class="text-gray-400 italic text-xs mb-2">No jobs yet.</p>
        <details :if={@ops_log != []} class="mb-3">
          <summary class="text-xs text-gray-500 cursor-pointer">
            agent_daemon.log (last {length(@ops_log)} lines)
          </summary>
          <pre class="overflow-x-auto text-xs bg-gray-50 p-2">{Enum.join(@ops_log, "\n")}</pre>
        </details>
      </div>
      <div :if={@tab == "history"}>
        <p class="text-xs text-gray-500 mb-2">
          Queries BoardLive.Archive's own output directly --
          data/events/date=.../venue=board_live/matched.jsonl -- not a
          separate copy of it. Player is a substring match; market and tier
          are exact. Capped at 200 rows, most recent first.
        </p>
        <form
          id="history-form"
          phx-change="history_query"
          class="flex flex-wrap gap-3 items-end mb-3 text-sm"
        >
          <div>
            <label class="block text-xs text-gray-500">Date</label>
            <select name="date" class="border rounded px-2 py-1">
              <option :for={d <- @history_dates} value={d} selected={d == @history_date}>{d}</option>
            </select>
          </div>
          <div>
            <label class="block text-xs text-gray-500">Player</label>
            <input
              type="text"
              name="player"
              value={@history_player}
              placeholder="e.g. Judge"
              class="border rounded px-2 py-1"
            />
          </div>
          <div>
            <label class="block text-xs text-gray-500">Market</label>
            <input
              type="text"
              name="market"
              value={@history_market}
              placeholder="e.g. Home Runs"
              class="border rounded px-2 py-1"
            />
          </div>
          <div>
            <label class="block text-xs text-gray-500">Tier</label>
            <select name="tier" class="border rounded px-2 py-1">
              <option value="" selected={@history_tier == ""}>any</option>
              <option
                :for={t <- BoardLive.Matcher.all_tiers()}
                value={t}
                selected={t == @history_tier}
              >
                {t}
              </option>
            </select>
          </div>
          <div>
            <label class="block text-xs text-gray-500">Sport</label>
            <select name="sport" class="border rounded px-2 py-1">
              <option value="" selected={@history_sport == ""}>any</option>
              <option
                :for={s <- BoardLive.ParlaySupervisor.sports()}
                value={s}
                selected={s == @history_sport}
              >
                {s}
              </option>
            </select>
          </div>
        </form>

        <p :if={@history_dates == []} class="text-gray-400 italic">
          no archive yet -- BoardLive.Archive writes the first row the moment
          a real match happens.
        </p>
        <table :if={@history_dates != []} class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">At</th>
              <th class="py-1 pr-3">Sport</th>
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">Tier</th>
              <th class="py-1 pr-3">PP Line</th>
              <th class="py-1 pr-3">Book Line</th>
              <th class="py-1 pr-3">Book</th>
              <th class="py-1 pr-3">Fair P(Over)</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={r <- @history_rows} class="border-b border-gray-100">
              <td class="py-1 pr-3 text-gray-400">{r["at"]}</td>
              <td class="py-1 pr-3 font-mono text-xs">{r["sport"]}</td>
              <td class="py-1 pr-3">{r["player"]}</td>
              <td class="py-1 pr-3">{r["market"]}</td>
              <td class="py-1 pr-3 capitalize">{r["pp_tier"]}</td>
              <td class="py-1 pr-3">{r["pp_line"]}</td>
              <td class="py-1 pr-3">{r["book_line"]}</td>
              <td class="py-1 pr-3">{r["book"]}</td>
              <td class="py-1 pr-3 font-mono">{r["fair_prob_over"]}</td>
            </tr>
          </tbody>
        </table>
        <p :if={@history_dates != [] and @history_rows == []} class="text-gray-400 italic">
          no rows for that date and filter combination
        </p>
      </div>
      <.docs_panel :if={@tab == "docs"} />
    </div>
    """
  end

  defp docs_panel(assigns) do
    ~H"""
    <div class="prose prose-sm max-w-none">
      <h2 class="text-lg font-semibold mt-0">What this is</h2>
      <p>
        Phase 1 of moving the streaming + in-memory matching + live board off
        Python asyncio and onto Phoenix/LiveView, per the agreed design: two
        websocket sources (ParlayAPI, the PrizePicks extension relay) feed an
        in-memory matcher, which pushes to this LiveView and archives to a
        data lake Python still does ML/backtesting against. This doc tab is
        the running status of that migration, not a finished feature list --
        update it as each phase below actually lands.
      </p>
      <p>
        <strong>What starts this app:</strong>
        the Windows service <code>board_live_board_live</code>, installed by
        <code>deploy/board_live_service.ps1</code>
        from a <code>MIX_ENV=prod</code>
        release. The wrapper is <strong>erlsrv</strong>, which ships inside
        erts -- Erlang's own answer to "run the BEAM as a Windows service" --
        so the VM is supervised by the Service Control Manager the way it would
        be by systemd on Linux: started at boot with nobody logged in, and
        restarted on failure by SCM policy rather than by a person. It is NOT
        in <code>install_tasks.ps1</code>; everything there drives a browser
        and genuinely needs a desktop session, while this needs a port and a
        disk.
      </p>
      <p>
        That is a fix, not a default. Until 2026-09-15 nothing started this app
        at all -- <code>docs/live_ui.md</code>
        said to run <code>mix phx.server</code>
        by hand -- so when the box rebooted at 09:31 that morning and nobody
        logged in until 19:14, the live feed was simply gone for ten hours on a
        machine that was powered on the entire time. Every check reported
        healthy throughout, because a process that never starts logs no
        failure. Ticks missed are missed for good: the book's quote on a game
        that has since started cannot be fetched back. The 18:30 watchdog now
        raises <code>live_feed_stalled</code>
        off <code>shared.eventlog</code>
        venue freshness, so the next one is loud.
      </p>
      <p>
        <strong>OTP was never the missing piece, which is worth being precise
        about.</strong>
        <code>BoardLive.Supervisor</code>
        is a real <code>:one_for_one</code>
        tree over Board, Matcher, ParlaySupervisor, Archive, the lake
        maintenance workers, Relay and the Endpoint. ParlaySocket dropping its
        connection or Archive crashing on a bad write is handled exactly as you
        would hope, invisibly. None of that failed on the 15th. What no runtime
        can do is supervise its own absence: once the OS has killed the VM
        there is no supervisor left to run, and supervision trees bottom out at
        "something outside must start this." That something is the service
        above -- the layer underneath Elixir, not inside it.
      </p>
      <p>
        Two consequences of being a service rather than a scheduled task, both
        deliberate. It does NOT inherit your user environment: a Windows
        service gets the system block, so <code>PARLAY_API_KEY</code>
        and <code>SECRET_KEY_BASE</code>
        are baked into the service definition at install time. Installed the
        obvious way instead, it would start cleanly, serve both ports, and
        never connect to ParlayAPI -- green everywhere, feed dead. And
        controlling it needs elevation, where a scheduled task did not; the
        trade is accepted because SCM restarts a crash on its own, so the
        manual path is only for a wedged VM.
      </p>
      <p>
        <strong>Four layers, because each one is blind to the next.</strong>
        <code>BoardLive.Supervisor</code>
        restarts a crashed child but cannot survive its own VM dying. The
        Windows service restarts a dead VM but cannot see one that is alive and
        producing nothing. The feed check below catches that, but runs on this
        machine and so dies with it. Only the last one survives the box itself.
      </p>
      <p>
        <strong>How "stalled" is decided, and why it stopped taking two
        hours.</strong>
        <code>BoardLive.Health.snapshot/0</code>
        is the single place that decides, and it has two callers: <code>/api/health</code>
        serves it (503 when every sport is silent) and the GenServer beside it
        reads it on a 60s timer. One function on purpose -- two copies of "what
        counts as healthy" drift, and then the dashboard and the alert disagree
        about whether anything is wrong.
      </p>
      <p>
        The reason that is worth a new endpoint: the old check read the
        ARCHIVE's file mtime, and matched rows are slate-driven -- a thin
        Tuesday legitimately produces none for hours, so it had to allow a
        two-hour grace before daring to call anything wrong. Frames are
        heartbeat-driven. The upstream sends one every 30 seconds whether or
        not a game exists, which is why <code>@silence_timeout_ms</code>
        is 75 seconds. Judging on frames instead of rows turns a two-hour maybe
        into a sub-minute certainty, and the archive check stays as the slower,
        independent second opinion.
      </p>
      <p>
        <strong>The app reports; it never decides.</strong>
        Nothing in here pushes an alert, because a process cannot report its
        own absence -- if this app is down so is <code>/api/health</code>, and the ABSENCE of a reply is the signal.
        <code>run/pulse.py</code>
        looks for exactly that absence every five minutes, because noticing it
        is the one thing this app structurally cannot do for itself.
      </p>
      <p>
        <strong>The dead man's switch is pinged from HERE, not from Python,
        and that placement is the whole point.</strong>
        <code>BoardLive.Health</code>
        pings <code>DEADMAN_URL</code>
        every 60 seconds while healthy and hits <code>/fail</code>
        when it knows it is not, so an external service alerts the moment the
        pings stop. Put that pinger in a Python script instead and it would
        cheerfully keep reporting "alive" while this app was dead -- monitoring
        that lies in the reassuring direction. Because the arbiter is off-box,
        it is also the only signal here that survives the machine losing power,
        which is the one failure every other check on this list shares fate
        with. Unset by default, and <code>/api/health</code>
        reports <code>deadman_configured</code>
        so an unarmed switch cannot be mistaken for a quiet one.
      </p>
      <p>
        <strong>BoardLive.VmMonitor</strong>
        covers the failure none of the above sees: not a crash, but slow
        degradation. It registers <code>:erlang.system_monitor</code>
        for long GC pauses, oversized heaps and busy ports, and only LOGS them.
        Deliberately not alerts -- a long GC while indexing the board is normal,
        and paging on normal behaviour is how a signal gets muted. Its value is
        being in <code>data/logs/board_live.log</code>
        next to whatever went wrong an hour later.
      </p>

      <h2 class="text-lg font-semibold">How it fits together</h2>
      <p class="text-xs text-gray-500">
        Solid arrows are live and running. Dashed arrows are either
        read-only history (BoardLive.History reading the archive back) or
        not built (Python ML/backtesting against the data lake, as
        originally planned -- see research/ at the repo root).
      </p>
      <svg
        viewBox="0 0 820 760"
        class="w-full h-auto"
        role="img"
        aria-label="Pipeline diagram: ParlayAPI and PrizePicks feed BoardLive.Matcher via board:ticks, which emits board:matched to the LiveView UI and BoardLive.Archive. The PrizePicks browser extension feeds BoardLive.Relay (live, real traffic, cut over 2026-09-14), which writes board.db and the account tables, minus identity resolution and a few entries columns; pickem_bridge.py is retired. The Performance tab also reads board.db's account tables, polled once a second by BoardLive.Performance.Watcher so writes from the daily Python reconciliation stream in too. The Control tab's agent instructions insert rows into board.db's jobs table, which the Python run/agent_daemon.py polls, runs, commits and pushes."
      >
        <defs>
          <marker
            id="arrow"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            orient="auto-start-reverse"
          >
            <path d="M0,0 L10,5 L0,10 z" fill="#6b7280" />
          </marker>
        </defs>

        <g font-family="ui-monospace, SFMono-Regular, Menlo, monospace" font-size="12" fill="#374151">
          <%!-- external services --%>
          <rect x="30" y="20" width="170" height="46" rx="6" fill="#eff6ff" stroke="#93c5fd" />
          <text x="115" y="48" text-anchor="middle">ParlayAPI</text>
          <rect x="600" y="20" width="170" height="46" rx="6" fill="#eff6ff" stroke="#93c5fd" />
          <text x="685" y="48" text-anchor="middle">PrizePicks.com</text>
          <%!-- ingestion --%>
          <rect x="20" y="106" width="190" height="52" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="115" y="127" text-anchor="middle">BoardLive.ParlaySocket</text>
          <text x="115" y="143" text-anchor="middle" font-size="10" fill="#6b7280">
            x4 sports, :gun, live
          </text>
          <rect x="590" y="106" width="190" height="52" rx="6" fill="#fefce8" stroke="#fde047" />
          <text x="685" y="127" text-anchor="middle">Python: scheduled</text>
          <text x="685" y="143" text-anchor="middle">headed-Chrome scrape</text>

          <%!-- board file + replay/board --%>
          <rect x="590" y="190" width="190" height="56" rx="6" fill="#fefce8" stroke="#fde047" />
          <text x="685" y="210" text-anchor="middle">data/board.db, or</text>
          <text x="685" y="224" text-anchor="middle">board_latest.jsonl</text>
          <text x="685" y="238" text-anchor="middle" font-size="9" fill="#6b7280">
            db preferred when populated
          </text>
          <rect x="590" y="270" width="190" height="44" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="685" y="297" text-anchor="middle">BoardLive.Board</text>
          <%!-- board:ticks topic --%>
          <rect x="60" y="290" width="330" height="40" rx="20" fill="#f3f4f6" stroke="#9ca3af" />
          <text x="225" y="315" text-anchor="middle" font-weight="bold">"board:ticks" (PubSub)</text>
          <%!-- matcher --%>
          <rect x="270" y="380" width="260" height="66" rx="6" fill="#eef2ff" stroke="#a5b4fc" />
          <text x="400" y="402" text-anchor="middle" font-weight="bold">BoardLive.Matcher</text>
          <text x="400" y="418" text-anchor="middle" font-size="10" fill="#6b7280">
            name_key + market map + devig
          </text>
          <text x="400" y="432" text-anchor="middle" font-size="10" fill="#6b7280">
            tier filter (Control tab)
          </text>
          <%!-- board:matched topic --%>
          <rect x="285" y="480" width="230" height="40" rx="20" fill="#f3f4f6" stroke="#9ca3af" />
          <text x="400" y="505" text-anchor="middle" font-weight="bold">
            "board:matched" (PubSub)
          </text>
          <%!-- UI + archive --%>
          <rect x="60" y="570" width="330" height="80" rx="6" fill="#eef2ff" stroke="#a5b4fc" />
          <text x="225" y="592" text-anchor="middle" font-weight="bold">
            BoardLiveWeb.DashboardLive
          </text>
          <text x="225" y="608" text-anchor="middle" font-size="10" fill="#6b7280">
            Live/Matched/Recommendations
          </text>
          <text x="225" y="622" text-anchor="middle" font-size="10" fill="#6b7280">
            + Parlays/Control/History
          </text>
          <text x="225" y="638" text-anchor="middle" font-size="10" fill="#6b7280">
            + Performance: board.db, Watcher polls 1s
          </text>
          <rect x="450" y="570" width="300" height="52" rx="6" fill="#fdf2f8" stroke="#f9a8d4" />
          <text x="600" y="592" text-anchor="middle" font-weight="bold">BoardLive.Archive</text>
          <text x="600" y="608" text-anchor="middle" font-size="10" fill="#6b7280">
            data lake: data/events/venue=board_live
          </text>
          <rect x="450" y="655" width="140" height="36" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="520" y="678" text-anchor="middle" font-size="10">BoardLive.History</text>

          <rect
            x="610"
            y="655"
            width="140"
            height="36"
            rx="6"
            stroke-dasharray="4 3"
            fill="#f9fafb"
            stroke="#9ca3af"
          />
          <text x="680" y="673" text-anchor="middle" font-size="9">Python ML /</text>
          <text x="680" y="684" text-anchor="middle" font-size="9">backtesting (future)</text>

          <%!-- agent instructions: the Control tab INSERTs into board.db's
          jobs table (BoardLive.Ops.Jobs); the Python daemon claims, runs,
          commits and pushes. Replaced the Python UI's Ops page 2026-09-16. --%>
          <rect x="60" y="708" width="330" height="44" rx="6" fill="#fefce8" stroke="#fde047" />
          <text x="225" y="726" text-anchor="middle">Python: run/agent_daemon.py</text>
          <text x="225" y="742" text-anchor="middle" font-size="10" fill="#6b7280">
            polls board.db jobs, commits + pushes
          </text>
          <text x="147" y="683" font-size="9" fill="#6b7280">jobs table (board.db)</text>

          <%!-- extension relay: the browser extension (unchanged JS) dials
          into BoardLive.Relay on :8788 -- pickem_bridge.py's own scheduled
          task is disabled and no longer binds anything. --%>
          <rect
            x="590"
            y="380"
            width="190"
            height="44"
            rx="6"
            stroke-dasharray="4 3"
            fill="#f9fafb"
            stroke="#9ca3af"
          />
          <text x="685" y="398" text-anchor="middle">pickem_bridge.py</text>
          <text x="685" y="413" text-anchor="middle" font-size="10" fill="#6b7280">
            retired 2026-09-14
          </text>
          <rect x="590" y="440" width="190" height="60" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="685" y="459" text-anchor="middle">BoardLive.Relay</text>
          <text x="685" y="474" text-anchor="middle" font-size="10" fill="#6b7280">
            live, real traffic on :8788
          </text>
          <text x="685" y="488" text-anchor="middle" font-size="9" fill="#6b7280">
            board+account writes, subset
          </text>
        </g>

        <g stroke="#6b7280" stroke-width="1.5" fill="none" marker-end="url(#arrow)">
          <path d="M115,66 L115,106" /> <path d="M685,66 L685,106" /> <path d="M685,158 L685,190" />
          <path d="M115,158 L150,290" />
          <path d="M685,314 L685,270" /> <path d="M225,330 L340,380" />
          <path d="M685,270 L685,330 L470,405" /> <path d="M400,446 L400,480" />
          <path d="M340,520 L280,570" /> <path d="M480,520 L580,570" />
          <%!-- PrizePicks.com, via the browser extension (unchanged JS,
          not drawn separately): real traffic lands on BoardLive.Relay --
          cut over 2026-09-14, pickem_bridge.py stopped. --%>
          <path d="M770,43 L800,43 L800,470 L780,470" />
          <%!-- BoardLive.Relay also upserts into the same board.db the
          scheduled scrape writes -- board.db's own `source` column tells
          a live row from a scraped one, live naturally winning since
          it's written later. --%>
          <path d="M780,460 L810,460 L810,218 L780,218" />
          <%!-- Control tab agent instructions -> jobs table -> agent daemon --%>
          <path d="M140,650 L140,708" />
        </g>
        <g
          stroke="#9ca3af"
          stroke-width="1.5"
          stroke-dasharray="4 3"
          fill="none"
          marker-end="url(#arrow)"
        >
          <path d="M600,622 L520,655" /> <path d="M600,622 L680,655" /> <path d="M520,655 L225,650" />
        </g>
      </svg>

      <h3 class="text-sm font-semibold mt-4 mb-1">What every box and color is</h3>
      <p class="text-xs text-gray-500 mb-2">
        Color is what a box IS, not what it does -- an external service,
        a running Elixir process, a Python process, a plain data file, or
        a PubSub topic (not a process at all) all get their own color so
        the KIND of thing is visible before reading a single label.
      </p>
      <table class="w-full text-sm mb-4">
        <thead>
          <tr class="text-left border-b">
            <th class="py-1 pr-3">Color</th>
            <th class="py-1 pr-3">Means</th>
          </tr>
        </thead>
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#eff6ff;border-color:#93c5fd"
              ></span>
              blue
            </td>
            <td class="py-1 pr-3">
              An external, third-party service -- not part of this app at
              all (ParlayAPI, PrizePicks.com).
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#fefce8;border-color:#fde047"
              ></span>
              yellow
            </td>
            <td class="py-1 pr-3">
              Python, currently running -- either a live process
              (pickem_bridge.py) or a file Python writes on a schedule
              (the scrape, board.db/board_latest.jsonl).
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f0fdf4;border-color:#86efac"
              ></span>
              green
            </td>
            <td class="py-1 pr-3">
              Elixir. Solid border: live and running. Dashed border
              (BoardLive.Relay only): built and tested, but not currently
              receiving real traffic -- see its own section below for why.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#eef2ff;border-color:#a5b4fc"
              ></span>
              indigo
            </td>
            <td class="py-1 pr-3">
              The two Elixir "hub" pieces everything else routes through:
              the matcher that joins a quote to the board, and the
              LiveView that renders every tab.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#fdf2f8;border-color:#f9a8d4"
              ></span>
              pink
            </td>
            <td class="py-1 pr-3">BoardLive.Archive -- the data lake's write side, specifically.</td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f3f4f6;border-color:#9ca3af"
              ></span>
              gray pill
            </td>
            <td class="py-1 pr-3">
              A Phoenix.PubSub topic -- a named broadcast channel, not a
              process with state of its own.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f9fafb;border-color:#9ca3af;border-style:dashed"
              ></span>
              gray, dashed
            </td>
            <td class="py-1 pr-3">
              Not built, or no longer live -- old history kept for what
              it's worth, or a planned piece that doesn't exist yet.
            </td>
          </tr>
        </tbody>
      </table>

      <p class="text-xs text-gray-500 mb-1">
        Every box, in reading order (top to bottom, left to right):
      </p>
      <table class="w-full text-sm mb-4">
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">ParlayAPI</td>
            <td class="py-1 pr-3">
              The real sportsbook odds feed BoardLive.ParlaySocket connects to.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">PrizePicks.com</td>
            <td class="py-1 pr-3">
              The site itself -- reached two ways below, never scraped or
              driven directly by this app.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.ParlaySocket</td>
            <td class="py-1 pr-3">
              The real, live ParlayAPI websocket client -- one process per
              sport, 4 sports, built on :gun.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">Python: scheduled scrape</td>
            <td class="py-1 pr-3">
              batch_pickem/scrape.py's once-daily headed-Chrome scrape of
              the PrizePicks board.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">
              data/board.db, or board_latest.jsonl
            </td>
            <td class="py-1 pr-3">
              The PrizePicks board data BoardLive.Board actually reads --
              board.db preferred whenever it has rows (it includes live
              extension updates), the plain scrape file as a fallback.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Board</td>
            <td class="py-1 pr-3">
              Holds the current PrizePicks board in memory, indexed for
              BoardLive.Matcher to look up against.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">"board:ticks" (PubSub)</td>
            <td class="py-1 pr-3">
              Every live or replayed quote broadcasts here -- ParlaySocket's and Replay's shared output topic.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Matcher</td>
            <td class="py-1 pr-3">
              Joins a quote to a board row (name + market + tier) and
              devigs it into a fair probability.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">"board:matched" (PubSub)</td>
            <td class="py-1 pr-3">
              Every successful match broadcasts here -- the UI and the archive both subscribe.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLiveWeb.DashboardLive</td>
            <td class="py-1 pr-3">
              This page -- every tab (Live Board, Matched Props,
              Recommendations, Performance, Control, History, Docs).
              Performance reads board.db's account tables, refreshed by
              BoardLive.Performance.Watcher -- not drawn as its own box.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Archive</td>
            <td class="py-1 pr-3">
              Appends every match to data/events/venue=board_live -- the
              data lake's write side.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.History</td>
            <td class="py-1 pr-3">
              Reads BoardLive.Archive's output back on demand -- the
              History tab's data source, no separate copy.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">
              Python ML / backtesting (future)
            </td>
            <td class="py-1 pr-3">
              Not built -- the placeholder is research/ at the repo root,
              which explains why.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">pickem_bridge.py</td>
            <td class="py-1 pr-3">
              Retired 2026-09-14 -- its scheduled task is disabled, port
              8788 is free, and BoardLive.Relay has taken its place.
              Left in the repo, not running.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Relay</td>
            <td class="py-1 pr-3">
              The live receiver for the browser extension's captured
              traffic, port 8788 -- pickem_bridge.py's Elixir replacement.
              Its own section below covers exactly what it does and
              doesn't do (a disclosed, accepted subset).
            </td>
          </tr>
        </tbody>
      </table>

      <h2 class="text-lg font-semibold">Tab status</h2>
      <table class="w-full text-sm">
        <thead>
          <tr class="text-left border-b">
            <th class="py-1 pr-3">Tab</th>
            <th class="py-1 pr-3">Status</th>
            <th class="py-1 pr-3">Depends on</th>
          </tr>
        </thead>
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Live Board</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.ParlaySocket streams 4 sports over a real websocket,
              reconnecting on its own backoff schedule when a connection
              drops. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Matched Props</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.Matcher joins live quotes to BoardLive.Board by
              BoardLive.Names.name_key + BoardLive.MarketMap (a subset of
              markets, not all of batch_pickem/league_markets.py). See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Recommendations</td>
            <td class="py-1 pr-3 text-green-600">live (simplified metric)</td>
            <td class="py-1 pr-3">
              Ranks Matched Props by distance from a coinflip -- not real
              PrizePicks EV (no payout-tier modeling). See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Performance</td>
            <td class="py-1 pr-3 text-green-600">
              live (profit/ROI/record, chart, by-month and by-entry-type
              breakdowns, real-time deposits/withdrawals)
            </td>
            <td class="py-1 pr-3">
              BoardLive.Performance reads data/board.db directly. Profit,
              ROI and record are an Elixir port of accountstore.py's pnl()
              rules (settled entries only, voids excluded) and match it to
              the cent; deposits/withdrawals by month port performance/1.
              Updates live off BoardLive.Relay's capture and, via
              BoardLive.Performance.Watcher, off any other writer. A daily
              check (pp_account.py --daily, 09:00, or the tab's "Run check
              now" button) reconciles the ledger against PrizePicks.
              pp_account.py's collection (DataDome-bound) and the per-entry
              payout ladder / pick_protection / promo_tag math stay Python.
              See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Coverage</td>
            <td class="py-1 pr-3 text-green-600">live (matching coverage, not coverage_audit)</td>
            <td class="py-1 pr-3">
              Explains BoardLive.Matcher's real join order and shows
              BoardLive.MarketMap's live table -- NOT a view of
              run/coverage_audit.py's output, which stays Python and isn't
              wired in. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Control</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              Tick/match rate (1s poll window) and per-sport on/off, backed by
              BoardLive.ParlaySupervisor's stop_sport/1 and start_sport/1.
              Plus agent instructions: BoardLive.Ops.Jobs queues work into
              board.db's jobs table for the Python run/agent_daemon.py,
              limited to OPS_ALLOWED_LOGINS. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">History</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.History queries BoardLive.Archive's own output on
              demand -- no new store, the data lake itself. See below.
            </td>
          </tr>
        </tbody>
      </table>

      <h2 class="text-lg font-semibold">The live socket is real now</h2>
      <p>
        <code>BoardLive.ParlaySocket</code>
        (one process per sport, built on <code>:gun</code>) connects to ParlayAPI for real: <code>baseball_mlb</code>, <code>americanfootball_nfl</code>, <code>americanfootball_ncaaf</code>,
        <code>basketball_nba</code>
        --
        the same default set run/stream.py's own author already chose,
        not an arbitrary pick. Not all ~40 sports the key could hold at
        once: this is the first time this app has opened a live connection
        on a freshly dedicated key, and proving 4 sports behave correctly
        came before dialing anywhere near the cap. Verified directly, not
        assumed: 685 real rows in 15 seconds across 4 sports on first
        connect, zero refusals.
      </p>
      <p>
        <code>BoardLive.ParlayProtocol</code> is what makes the reconnect
        behavior trustworthy: close code 1013 means two OPPOSITE things
        (resync if the session carried a frame, refusal if it never did),
        and getting that backwards cost the Python collector 120s of a sport
        every time it happened -- 182 times in 28 minutes, measured. Ported
        and tested before the socket ever opened, not discovered by watching
        it misbehave live.
      </p>
      <p>
        <code>algo - stream</code>
        is stopped and its scheduled task
        disabled, so it can't pick up the same <code>PARLAY_API_KEY</code>
        env var and fight this connection for it -- Python is no longer the
        live ParlayAPI collector. <strong>BoardLive.Replay -- the synthetic-fallback GenServer that
        used to fill reconnect gaps -- was removed outright 2026-09-15</strong>
        (see "Found live" below for why). A brief reconnect now means a
        brief gap in ticks, not a fabricated one indistinguishable from a
        real quote.
      </p>

      <h2 class="text-lg font-semibold">Matching: real join, real math, narrower coverage</h2>
      <p>
        <strong>Third revision of this paragraph -- previous two were
        each wrong in a different way, both caught by the same question
        asked twice: "what actually feeds this."</strong>
        BoardLive.Board now
        prefers <code>data/board.db</code>'s <code>board</code>
        table
        (BoardLive.Board.prefer/2, whenever it has any rows at all),
        falling back to <code>data/board_latest.jsonl</code>
        only when it
        doesn't. board.db is a strict superset of the jsonl file by
        construction: <code>batch_pickem/scrape.py</code>
        upserts into <em>both</em>
        on every scheduled run, and (as of the 2026-09-14 cutover below) <code>BoardLive.Relay</code>'s
        live extension capture ALSO upserts into board.db
        (never the jsonl file) whenever the extension tab is open --
        board.db's own <code>source</code>
        column tells a live row from a
        scraped one, live naturally winning since it's written later.
        Verified on this box, not assumed: switching to board.db took the
        indexed player count from ~1,846 (jsonl only) to 2,487 the moment
        it was preferred.
      </p>
      <p>
        Before the cutover, this needed zero Python changes either --
        <code>prediction/pickem_bridge.py</code>
        was already writing board.db, for its OWN reasons
        (<code>pp_account.py</code>'s
        settlement math and <code>pickem_ui.py</code>'s
        overlay (the Python UI, retired 2026-09-16), both file-based and untouched by which process writes the
        row). Reading it read-only from a second process is exactly
        the same WAL-mode-enabled pattern BoardLive.Performance already
        used for the account tables -- the two now share one
        connection-lifecycle helper, <code>BoardLive.Sqlite</code>,
        after a leaked-connection bug found in Performance would
        otherwise have needed fixing twice.
      </p>
      <p>
        <strong>Cut over 2026-09-14:</strong>
        <code>BoardLive.Relay</code> (its own section below) is now the ONLY
        receiver of the extension's traffic -- pickem_bridge.py is stopped,
        its scheduled task disabled, port 8788 free and reassigned to
        Relay. It writes into the same <code>board</code> table this
        paragraph is about, with the same COALESCE-preserving upsert
        semantics, so nothing already written by Python regresses. See its
        section for exactly what's a faithful subset vs. what's disclosed
        as permanently nil going forward.
      </p>
      <p>
        BoardLive.Names (name matching) and BoardLive.Devig (vig removal)
        are faithful ports of shared/names.py and shared/devig.py -- same
        algorithms, tested against the originals' own hand-computed values.
        BoardLive.MarketMap is NOT a port of <code>batch_pickem/league_markets.py</code>: that table is large,
        hand-curated per league, and per <code>run/coverage_audit.py</code>'s
        own docstring requires judgment an LLM makes ("Player Touchdowns"
        scored a perfect token-overlap match against the wrong market, and
        catching that needed reading comprehension, not a formula). This
        covers the 17 markets actually observed live across the 4 streamed
        sports, verified against real stat_type strings pulled from the
        board -- real coverage, deliberately narrower than the full system.
      </p>
      <p>
        Recommendations ranks by |fair probability - 0.50|, not real
        PrizePicks EV. <code>batch_pickem/price_tiers.py</code>
        prices legs with a playing-time-adjusted probability model
        (confirmed lineups, PA-adjusted for hitters, season-based for
        pitchers) and PrizePicks' own tiered payout multipliers, neither of
        which is ported here. The edge signal is real; the EV framing is
        not attempted.
      </p>

      <h2 class="text-lg font-semibold">The only UI: agent instructions and tab URLs</h2>
      <p>
        As of 2026-09-16 this app is the only UI. The Python pick'em UI
        (<code>prediction/pickem_ui.py</code>, port 8789) is retired, and
        <code>tailscale serve</code> sends the main hostname's <code>/</code>
        here. Its Ops page moved into the Control tab as
        <strong>Agent instructions</strong>: <code>BoardLive.Ops.Jobs</code>
        inserts a <code>queued</code> row into <code>data/board.db</code>'s
        <code>jobs</code> table (shared/jobs.py's schema), and the Python
        <code>run/agent_daemon.py</code> polls that table every 3 seconds,
        runs the instruction unattended, commits to main and pushes. The
        tab re-reads the table every 5 seconds and tails
        <code>data/logs/agent_daemon.log</code>.
      </p>
      <p>
        Viewing needs only the tailnet. Queueing does not: the Python UI kept
        it behind a paired-device token, and this keeps it behind a tailnet
        identity. <code>BoardLiveWeb.TailscaleIdentity</code> copies the
        <code>Tailscale-User-Login</code> header that <code>tailscale serve</code>
        sets into the session, and every queueing event is refused unless that
        login is in <code>OPS_ALLOWED_LOGINS</code> (unset means nobody). A
        request straight to 127.0.0.1:4000 carries no identity, so the form is
        read-only there. Tests point the queue at a database path that does
        not exist, so no test can queue real work.
      </p>
      <p>
        Tabs are addressable: <code>/?tab=coverage</code> opens Coverage, and
        switching tabs updates the URL. The coverage audit's phone
        notification links there. Not carried over from the Python UI: the
        Slip Monitor (live slip pricing, credit-spending refresh), device
        pairing, watchdog findings on the Ops page, live pricing of open
        lineups, and the Grafana link.
      </p>

      <h2 class="text-lg font-semibold">Control panel and the data lake</h2>
      <p>
        The Control tab polls BoardLive.Matcher.stats/0 and
        BoardLive.ParlaySocket.stats/1 every second and computes a rate from
        the delta -- not a running average, so watch for jitter tick to
        tick. Stop/Start call Supervisor.terminate_child/2 and
        restart_child/2 on BoardLive.ParlaySupervisor directly; a plain
        Supervisor supports this for a child registered at init even
        without being a DynamicSupervisor. Stopping and restarting reopens
        the connection fresh -- session_frames and the backoff delay both
        reset, nothing is resumed.
      </p>
      <p>
        <strong>Fixed, found from real use (now moot, kept for the record):</strong>
        stopping a sport used to only stop its ParlaySocket -- BoardLive.Replay
        (the captured-data baseline that existed at the time) kept cycling
        that sport's cached quotes through regardless, unaware the control
        panel had turned it off. Reported live: every sport stopped, NBA
        and MLB kept appearing anyway. Fixed at the time by tagging every
        quote with its sport and having Replay defer to <code>BoardLive.ParlaySupervisor</code>'s
        per-sport on/off state before broadcasting a replayed row. Moot as
        of 2026-09-15: BoardLive.Replay was removed outright (see "Found
        live" below), so stopping a sport now means its ParlaySocket
        process is the only source for it, full stop -- there's no second
        broadcaster left to keep in sync.
      </p>
      <p>
        The tier filter (Standard/Demon/Goblin -- the three tiers actually
        observed on the board; "flash" isn't a <code>tier</code> value in the data, it's
        a separate flash_sale_line_score field this doesn't read yet) narrows
        BoardLive.Matcher, not the stream: unchecking a tier means a quote for
        that tier is simply never matched (and so never reaches Matched Props,
        Recommendations, or the archive), while every sport keeps streaming
        untouched. Two independent controls on purpose -- sport on/off is
        about the connection, tier filter is about which board rows count as
        a valid join target.
      </p>
      <p>
        BoardLive.Archive is the "archived data lake" step from the
        original design, previously entirely missing -- every match
        existed only as a PubSub broadcast and a bounded in-memory list,
        gone on restart. It now appends every match to <code>data/events/date=YYYY-MM-DD/venue=board_live/matched.jsonl</code>,
        the same directory convention run/stream.py's own event log uses,
        so Python's existing tooling has a real place to find this data
        rather than a new format to learn. A plain File.write per match,
        still, rather than a buffered handle -- extend that when a real
        consumer needs the extra throughput, not speculatively.
      </p>
      <p>
        <strong>The directory convention was not enough, and the gap cost
        four days.</strong>
        Matching <code>date=/venue=</code>
        got this into the right tree, but every Python reader in <code>shared/eventlog.py</code>
        looked for the literal basename <code>events.jsonl</code>, and this
        app writes <code>matched.jsonl</code>. So from Python the busiest
        venue on the disk read as an EMPTY directory: <code>venue_freshness</code>
        reported it infinitely old and <code>run/doctor.py</code>
        rendered that as "unreadable". Three separate comments -- in <code>install_tasks.ps1</code>,
        <code>run/doctor.py</code>
        and <code>shared/eventlog.py</code>
        -- then concluded from the tooling's own silence that the durable
        log had no replacement at all, while it was quietly writing 284MB
        in a single day. Fixed 2026-09-15: freshness reads either basename
        (<code>_FRESHNESS_STEMS</code>).
      </p>
      <p>
        That fix is scoped to FRESHNESS on purpose. <code>partitions()</code>/<code>replay()</code>
        and <code>run/compact_events.py</code>
        still read <code>events.jsonl</code>
        alone, because these rows carry a different schema (an ISO-8601 <code>at</code>, no <code>ingest_ts</code>, which is what replay
        orders by) and because this app's own Compactor already owns these
        files -- pointing the Python job at them too would put two
        compactors on one file. Reading "has anything arrived lately" needs
        neither: with no <code>ingest_ts</code>
        to parse, the reading falls back to mtime, which for a file being
        appended to right now is the honest answer.
      </p>

      <p>
        <strong>Compaction, size monitoring, and purge (BoardLive.Lake.*)</strong>
        -- the three things a data lake that grows forever eventually
        needs, all now covered without leaving Elixir: <code>BoardLive.Lake.Compactor</code>
        gzips finished (non-today, UTC) partitions across <em>both</em>
        venues -- the direct Elixir equivalent of run/compact_events.py,
        actually broader than it (that job only ever globbed <code>events.jsonl</code>, so it never touched this app's own <code>matched.jsonl</code>). Same safety order as the Python
        original: write the .gz, verify it byte-for-byte against the
        source, and only then delete the original -- a kill mid-job just
        leaves a verified .gz next to its still-there source, and the next
        run's "resumed" path finishes cleanly rather than redoing the
        work. <code>BoardLive.History</code>
        reads either transparently (Erlang's <code>:compressed</code>
        file
        mode is the same gzip format), so a query never has to know or
        care whether a given day has been compacted yet.
      </p>

      <p>
        <strong>Found live: a mismatched .gz used to be a permanent dead
        end.</strong>
        A real ~476MB partition logged "1 failed" on every single hourly
        pass, identically, forever -- something (most likely this app's
        own Compactor racing a one-off manual diagnostic script against
        the same file before the async rewrite below existed) had left a <code>.gz</code>
        that didn't match its source, and the code's only
        response to that was "leave both in place" -- permanently, with no
        path back except deleting the <code>.gz</code>
        by hand. Fixed: the
        source is never touched until AFTER a fresh <code>.gz</code>
        verifies, so a mismatched one is always safe to just regenerate
        rather than give up on. The same bug had a second symptom worth
        naming -- the failing pass's log line read "saved 476878923
        bytes," because a failed result's full source size was being
        summed into the run's totals as if it succeeded. Fixed
        alongside it: only files that actually compressed count toward <code>saved</code>
        now.
      </p>

      <p>
        <strong>Three separate triggers, not just a bare hourly timer:</strong>
        an hourly schedule is the steady baseline, but a server that just
        restarted shouldn't sit for most of an hour before its first pass
        -- init schedules that first tick 60 seconds after boot instead.
        The third is size-driven: <code>BoardLive.Lake.Monitor</code>
        casts <code>Compactor.run_now_async/0</code>
        the moment one of its own scans finds the lake over its warn
        threshold (below), so crossing that line doesn't sit there for up
        to an hour before anything reacts. All three (plus the manual
        "Compact now" button) funnel through the same <code>start_async_run/1</code>, so nothing about the safety story above
        changes based on who asked for the pass.
      </p>

      <p>
        <code>BoardLive.Lake.Monitor</code>
        scans data/events every 5 minutes -- total bytes, raw vs.
        compressed file counts, oldest/newest day on disk -- and flags <code>over_warn?</code>
        against a configurable byte threshold
        (<code>:board_live, :lake_warn_bytes</code>, default 5 GB), shown
        in red on the Control tab so "does not get too big" is something
        observable rather than hoped for -- and, as of the trigger above,
        acted on automatically rather than only ever surfaced. <code>BoardLive.Lake.Purge</code>
        is the manual, explicit release valve: deletes whole <code>date=...</code>
        partitions older than a given day count, real and
        permanent, which is why it only ever runs from a button click
        behind a native confirm prompt (<code>data-confirm</code>) --
        never automatic, unlike compaction, because unlike gzip this one
        genuinely loses history.
      </p>

      <p>
        The History tab is BoardLive.Archive's read side -- a plain module,
        no GenServer, no cache: it opens the day's matched.jsonl on demand,
        filters (player substring, market/tier exact), and returns up to 200
        rows newest-first. Bounded the same way BoardLive.Board is
        (@max_lines_scanned) -- one day's archive already
        reached 18k lines / 4.5MB within about an hour of running, so a full
        day, let alone every day this has ever run, is a real multi-hundred-
        thousand-line file eventually. Recommendations also gained
        Sport/Book Line/Book(s) in the same pass -- Book(s) lists every
        distinct book that priced a leg across the recent match window, not
        just whichever quote happened to match most recently (that quote
        still supplies the displayed line/probability -- this doesn't
        average multiple books into one consensus fair value the way
        batch_pickem/match.py's _consensus_at_line does).
      </p>

      <h2 class="text-lg font-semibold">Possible parlays: real payout math, not real correlation</h2>
      <p>
        <code>BoardLive.Payouts</code>
        ports batch_pickem/payouts.py's Power multiplier table --
        <strong>measured off real placed entries</strong>
        (2-pick $20 -> $60, i.e. 3.0x; 3-pick $20 -> $120, i.e. 6.0x), not a
        published rate card. Only Power is ported; Flex isn't, because
        payouts.py's own comment says its Flex table was "REACHED BY NOTHING
        LIVE, and NEVER OBSERVED" -- porting unverified numbers into a
        second codebase wouldn't make them any more real.
      </p>
      <p>
        <code>BoardLive.Correlation</code>
        is honestly NOT batch_pickem/correlation.py, and doesn't claim to
        be. That module measures actual joint-hit rates from a FULL MLB
        SEASON of per-game logs (MLBStats().dated_stat_series, aligned by
        date, Pearson correlation, requiring 25+ shared games per pair) --
        genuine empirical work that needs a season of history and an MLB
        Stats API client this app has neither of. Porting that whole
        pipeline blind wasn't a reasonable scope tonight. What IS built:
        same team is flagged as a correlation CANDIDATE -- exactly the
        structural signal correlation.py exists to verify -- and each
        pair's joint probability is computed assuming INDEPENDENCE
        (p1 x p2), explicitly not a measured joint rate.
      </p>
      <p>
        This matters in a specific, sayable direction: correlation.py's own
        thesis is that positively-correlated teammates hit their overs
        TOGETHER more often than independence predicts (a "lift" > 1). If
        that's true, the real joint probability is HIGHER than p1 x p2, so
        assuming independence UNDERSTATES true EV rather than overstating
        it -- conservative, not optimistic. Still a labeled simplification:
        the Possible Parlays table's Joint Prob column is independence-
        assumed on every row, and nothing here has verified whether any
        specific pair is actually correlated at all.
      </p>
      <p>
        Each player contributes only their single best (highest-edge)
        currently matched leg to a pair -- pairing every market against
        every other market for the same two players would multiply
        combinations for no real gain, so "this team's two best current
        edges" is the actual claim being made, not "every possible
        same-team combination."
      </p>
      <p>
        <code>BoardLive.ParlayBuilder</code>
        is the deliberate OPPOSITE of the same-team table: general 2-to-6-leg
        parlays that REQUIRE at least 2 different teams, so a suggestion is
        never quietly a same-game stack. Every leg is still priced
        independently (same caveat, compounding with each extra leg --
        a 6-leg parlay's joint probability rests on 6 unverified
        independence assumptions multiplied together, not 1). Combinations
        are drawn from only the top 12 legs by edge, capped, not exhaustive
        -- C(20, 6) is 38,760, and ranking by edge first means the legs
        worth combining are the ones actually combined.
      </p>
      <p>
        All three Recommendations sections (single-leg, same-team pairs,
        cross-team parlays) share one sport filter now, the same
        filter_by_sport/2 + stream_filter component Live Board and Matched
        Props use -- "by stream" applies uniformly across the app, not just
        where it was first built.
      </p>

      <h2 class="text-lg font-semibold">
        Performance: profit in Elixir, collection in Python, and a live update
      </h2>
      <p>
        <strong>Profit, ROI, record, the cumulative-profit chart and the
        by-entry-type table (added 2026-09-16)</strong>
        are computed in Elixir by <code>BoardLive.Performance.profit_summary/1</code>, <code>profit_by_month/2</code>,
        <code>profit_by_legs/1</code>
        and <code>profit_curve/1</code>, all over one read
        (<code>entry_rows/0</code>) so the tiles, chart and tables never
        disagree. They follow <code>accountstore.pnl()</code>'s
        rules exactly -- settled entries only, refunded/cancelled/void left
        out because the stake came back (via <code>BoardLive.Relay.Results.void?/1</code>,
        the Elixir port of <code>shared/results.py</code>) -- and on the real
        board.db they matched it to the cent (net -$96.08, ROI -2.63%, 383
        entries). The chart is server-rendered SVG with no JS dependency.
      </p>
      <p>
        <code>BoardLive.Performance</code>
        reads <code>data/board.db</code>
        directly and read-only, via <code>exqlite</code>
        -- the same SQLite database <code>shared/accountstore.py</code>
        already writes (WAL mode, which is what makes a second process
        reading concurrently with Python's writer a supported thing to do,
        not a workaround). Collection stays Python for the same reason the
        board scrape does: <code>pp_account.py</code>
        reads <code>/users/current</code>
        and <code>/v1/entries</code>
        through a headed, DataDome-fingerprinted Chrome
        profile, which the Elixir ecosystem has no equivalent for -- that's
        a constraint on the MECHANISM (browser automation defeating a TLS-
        fingerprint-bound bot check), not on the language, and it doesn't go
        away by asking whether the poll runs "in Python" versus "as a
        background process": it already IS a background process
        (a scheduled poll, decoupled from any interactive session) and
        still needs that browser regardless. Balance snapshots and recent
        entries are the raw stored rows. accountstore.py's per-entry
        settlement math (payout ladders, pick_protection/promo_tag
        handling) is not ported and stays Python.
      </p>
      <p>
        <strong>Deposits &amp; withdrawals, by month (added 2026-09-15) is
        a real, if narrower, port,</strong>
        not raw rows: <code>BoardLive.Performance.deposits_by_month/0</code>
        computes
        deposited/withdrawn/net per calendar month straight off the <code>transactions</code>
        table, grouped exactly the way <code>accountstore.months/0</code>
        already groups
        (<code>strftime('%Y-%m', created_at)</code>), so the two can never
        disagree about a month's boundary. What made this possible: <code>BoardLive.Relay</code>
        gained real transaction capture the same day
        (<code>BoardLive.Relay.Transactions</code>'s
        detection heuristic --
        the endpoint has no fixed name, discovered the same way <code>pp_account.py</code>'s own
        <code>discover_transactions()</code>
        found it, by watching what
        the transaction-log page fetches rather than guessing a URL -- and <code>BoardLive.Relay.Store.record_transactions/3</code>,
        a full port
        of <code>accountstore.record_transactions/2</code>'s
        upsert, not a
        labeled subset like the board/entries writes). Every write
        broadcasts on <code>BoardLive.Relay.Store.topic/0</code>,
        and this
        page is subscribed -- a real deposit or withdrawal updates the
        table the moment it's captured, no reload, no polling interval.
      </p>
      <p>
        <strong>The daily check, and streaming from every writer (added
        2026-09-16).</strong>
        The live capture only sees ledger pages the browser happens to
        fetch, and can store a withdrawal while it is still pending. So
        <code>pp_account.py --daily</code>
        (the <code>algo - account batch</code>
        task, 09:00) no longer just re-writes this and last month's ledger:
        <code>accountstore.reconcile_transactions</code>
        compares each month PrizePicks returns against what's stored --
        missing rows added, changed rows (kind/amount/status/created_at)
        updated, rows stored but no longer listed reported and never
        deleted -- then checks lifetime deposits from <code>/users/current</code>
        against the ledger's sum and walks further back when the ledger
        is short. The result lands in the <code>runs</code>
        table (job <code>account_batch</code>, metrics key <code>reconcile</code>), which
        <code>BoardLive.Performance.last_reconcile/0</code>
        reads back into the tab's "Daily check" panel.
        Its "Run check now" button calls <code>BoardLive.Performance.Reconcile</code>,
        which runs <code>schtasks /run</code>
        on that same task rather than
        launching Python itself: this app is a LocalSystem service with no
        desktop, and the check needs the headed, signed-in Chrome (so it
        also needs the Windows user logged in). Because that Python
        process writes board.db from outside this VM, no in-VM broadcast
        can announce its corrections -- <code>BoardLive.Performance.Watcher</code>
        polls <code>BoardLive.Performance.fingerprint/0</code>
        (counts plus newest <code>ingest_ts</code>
        per account table, and the newest run's status) once a
        second and broadcasts <code>:performance_updated</code>
        when it changes, so every section of the tab -- months, balance
        snapshots, entries, the check's result -- refreshes on its own.
      </p>

      <h2 class="text-lg font-semibold">Found live: the old event log going stale</h2>
      <p>
        <code>data/events/date=*/venue=parlayapi/</code>
        was the file <code>run/stream.py</code>'s <code>algo - stream</code>
        used to write, before it was retired in favor of <code>BoardLive.ParlaySocket</code>. BoardLive.Replay was built to read it
        as a "real captured data" baseline assuming something kept it
        growing forever. Once <code>algo - stream</code>
        stopped, that file
        froze -- and nothing noticed for hours, because a frozen file still
        parses and still yields 400 rows that look exactly like real
        captured quotes, just growing more stale by the hour while
        Replay kept stamping them <code>at: DateTime.utc_now()</code>
        as if
        fresh. Same failure shape as the nonsensical-line and NBA/MLB-still-
        streaming-after-Stop bugs fixed earlier: something that looks live
        and quietly isn't. Fixed by checking the file's own mtime before
        trusting it -- older than 10 minutes (comfortably longer than any
        gap a genuinely running collector leaves) is now treated the same
        as "no file at all," falling back to BoardLive.Ticker's honestly-
        synthetic data instead of confidently-wrong old real data.
      </p>
      <p>
        <strong>Deleted 2026-09-14</strong>
        (~276MB across three date= partitions): with the freshness check
        above, this file had not been usable as a live-ish source since
        algo - stream retired, and nothing on either side of the stack
        (Python or Elixir) reads it for anything else -- it was purely
        retired history taking up disk space. Removed with a plain,
        targeted <code>rm -rf</code>
        of the <code>venue=parlayapi</code>
        subdirectories only, leaving each date='s <code>venue=board_live</code>
        partition (BoardLive.Archive's live output) untouched. Not run
        through <code>BoardLive.Lake.Purge</code>: that module deletes a
        whole <code>date=</code>
        directory, both venues together, which would
        have taken the live board_live history down with it for any date
        the two venues shared.
      </p>
      <p>
        <strong>BoardLive.Replay removed outright, 2026-09-15.</strong>
        Deleting the file above left it permanently on its synthetic-only
        path -- and asking "do we even need this anymore" out loud surfaced
        something worse than unused: BoardLive.Matcher can't tell a
        synthetic tick from a real one. Both broadcast to the same <code>"board:ticks"</code>
        topic in the identical shape, so a fabricated
        quote (Ticker's five hardcoded players) could get joined against
        the REAL PrizePicks board and broadcast on <code>"board:matched"</code>
        indistinguishable from a genuine signal -- feeding Matched Props and
        Recommendations. That was a defensible tradeoff back when it covered
        for a live socket that hadn't been built yet; with
        BoardLive.ParlaySocket now the real, reliable, reconnecting source
        across all 4 sports, it was just risk with no remaining upside.
        Removed: the GenServer, the file-scan/staleness-gate machinery
        (moot once there's no file to scan), and BoardLive.Ticker (its only
        remaining caller). Its two pure, load-bearing functions --
        <code>real_two_sided_player_prop?/1</code>
        and <code>to_quote/1</code>
        -- are NOT vestigial fallback logic, though: BoardLive.ParlaySocket
        calls them on every real row to decide what counts as a price and
        to shape it into a quote, so they moved to <code>BoardLive.ParlayProtocol</code>
        (the module that already held the rest of the live socket's pure
        logic) rather than disappearing with the rest of the file.
      </p>

      <h2 class="text-lg font-semibold">
        BoardLive.Relay: the extension's receiver, now live on 8788
      </h2>
      <p>
        <code>prediction/pickem_extension</code> (hook.js/relay.js) is already
        JavaScript -- there was never anything to port there. What WAS
        Python is <code>prediction/pickem_bridge.py</code>, the local
        WebSocket server the extension used to dial into
        (<code>ws://127.0.0.1:8788</code>, raw JSON text frames, no auth) --
        now retired, replaced by BoardLive.Relay on that same port and
        address. That receiver never had a DataDome constraint: it doesn't
        drive a browser, it just accepts a connection FROM one, so it was
        a clean candidate to move -- unlike the board scrape and
        pp_account.py below, which do and stay Python.
      </p>
      <p>
        <code>BoardLive.Relay.Handler</code>
        (a raw <code>WebSock</code>
        connection, upgraded by <code>BoardLive.Relay.Plug</code>
        on its own
        Bandit listener) receives the exact same frame shapes relay.js
        already sends and now replicates all three of pickem_bridge.py's
        stated jobs: raw capture (bounded per-body and per-run, same
        256KB/64MB limits), slip capture (the fixed <code>slip_latest.json</code>
        path <code>prediction/price_slip.py</code>
        reads), and -- as of the second
        pass -- board upserts into <code>data/board.db</code>'s <code>board</code>
        table plus <code>account_snapshots</code>/<code>entries</code>
        writes. <code>BoardLive.Relay.Stats</code>
        gives the Control tab live counters
        the same way every other GenServer here does.
      </p>
      <p>
        <strong>The board/account writes are a labeled SUBSET, not a full
        port -- here's exactly what's missing and why each part is safe
        to skip:</strong>
      </p>
      <ul class="list-disc pl-5">
        <li>
          <code>shared/identity.py</code>'s
          player/game resolution (825 lines,
          two-pass crosswalk that explicitly REFUSES to guess an ambiguous
          identity) is NOT run -- board rows are written with <code>player_id</code>/<code>game_id</code>
          left nil. This isn't a shortfall: <code>boardstore.upsert/3</code>'s
          own comment calls that resolution "an
          enrichment, not a gate" (a resolver fault there never costs a
          board row in Python either), and BoardLive.Board never reads
          those two columns at all -- it matches purely on
          BoardLive.Names.name_key, independent of identity.py entirely.
          COALESCE semantics on every upsert mean a row Python's own
          bridge already resolved in full is never regressed to nil by a
          later Elixir write of the same projection_id.
        </li>
        <li>
          Several <code>entries</code>
          columns -- <code>payout_ladder</code>, <code>pick_protection</code>, <code>is_perfect_lineup</code>, <code>promo_tag</code>, <code>first_settled_at</code>, <code>cashed_out_at</code>, <code>leg_ids</code>, <code>raw</code>,
          <code>code</code>
          -- real business logic <code>shared/accountstore.py</code>'s
          own read side (<code>performance/1</code>, <code>pnl/1</code>
          --
          neither ported) depends on getting right, and <code>BoardLive.Performance</code>'s
          own <code>recent_entries/1</code>
          doesn't read any of them. Left nil, COALESCE-preserved on every
          UPDATE the same way.
        </li>
        <li>
          <strong>Not safe to skip, disclosed anyway:</strong>
          the <code>entry_legs</code>
          table (needs the same JSON:API <code>included</code>
          resolution <code>accountstore.record_legs/2</code>
          does) goes permanently empty for any entry captured from
          2026-09-15 on -- and unlike the columns above, nothing backfills
          this one. <code>pp_account.py</code>'s
          own daily batch explicitly can't (<code>_entries_pages</code>
          returns only <code>data</code>, not <code>included</code>
          --
          the bridge was the only path that ever saw legs), and <code>shared/payoutaudit.py</code>
          reads <code>entry_legs</code>
          for its
          same-team-aware payout audit, so that audit's coverage quietly
          stops growing past this date. Found while investigating a
          cleanup, not before the cutover -- worth knowing if you rely on
          that audit going forward.
        </li>
        <li>
          <strong>No longer on this list, as of 2026-09-15:</strong>
          the whole <code>transactions</code>
          table used to sit here as "not written, but not a real gap
          either" (<code>pp_account.py</code>'s
          own daily ledger walk backfilled
          it regardless). It's a real, full port now --
          <code>BoardLive.Relay.Store.record_transactions/3</code>
          writes it live, the same column list and upsert semantics as
          <code>accountstore.record_transactions/2</code>
          -- see the
          Performance section below for why (the month-by-month
          deposits/withdrawals view needed it) and exactly what changed.
        </li>
      </ul>
      <p>
        Every INSERT that IS written uses the exact same column list and <code>ON CONFLICT</code>
        semantics as its Python counterpart
        (<code>boardstore.upsert/3</code>, <code>accountstore.record_account/1</code>, <code>accountstore.record_entries/2</code>) -- not a simplified SQL
        shape, only a subset of the VALUES supplied -- so a row this
        writes is bit-for-bit compatible with one Python would have
        written, and safe to interleave with Python's own writes to the
        same tables. Verified against a real write-then-read-back, not
        just asserted: <code>BoardLive.Relay.Store</code>'s
        own tests include writing a Python-shaped row with real <code>player_id</code>/<code>payout_ladder</code>
        values, then upserting
        over it from Elixir, then confirming those values survived.
      </p>
      <p>
        <strong>Cut over 2026-09-14: BoardLive.Relay now listens on the
        real port, 8788.</strong>
        This was a deliberate, explicitly-confirmed decision, not a
        default this Docs tab made for you -- the subset above means
        every entry captured from here on settles with <code>payout_ladder</code>/<code>pick_protection</code>/<code>promo_tag</code>
        permanently nil (Python's bridge no longer running to fill them
        in), and every board row's <code>player_id</code>/<code>game_id</code>
        stays nil forever rather than the gap closing once identity.py
        exists. Those are real, accepted regressions against the
        full-fidelity Python writes this replaces. The mechanics were one
        config change, exactly as planned: <code>:board_live, :relay_port</code>
        default flipped from 8791 to 8788, <code>prediction/pickem_bridge.py</code>'s
        <code>algo - bridge</code>
        scheduled task ended and disabled so it can't relaunch and fight
        Bandit for the port, and relay.js/hook.js needed zero changes --
        they always dialed <code>ws://127.0.0.1:8788</code>, they just
        now reach a different process on the other end. <code>prediction/pickem_ui.py</code>
        (since retired, 2026-09-16)
        and <code>pp_account.py</code>
        were unaffected: both are file-based
        against paths (<code>data/pickem_slips/slip_latest.json</code>, <code>data/board.db</code>) BoardLive.Relay writes at the identical
        location, not a direct dependency on pickem_bridge.py's process.
      </p>

      <h2 class="text-lg font-semibold">What stays Python, on purpose</h2>
      <ul class="list-disc pl-5">
        <li>
          The scheduled PrizePicks board scrape and <code>pp_account.py</code>
          --
          both go through a headed, DataDome-fingerprinted Chrome profile, which
          the Elixir ecosystem has no equivalent for <em>as currently built</em>
          -- the DataDome bypass itself (a real
          headed Chrome, specific launch flags, a trusted persistent
          profile) is a BROWSER-level trick, not a Python-level one, so it
          is not flatly impossible in Elixir (Wallaby, or driving Chrome
          DevTools Protocol directly). Not attempted here: <code>.browser_profile/</code>
          took real usage to earn trust with DataDome,
          and a subtly different port could poison it with no quick way
          back -- a live, working, hard-to-rebuild asset not worth risking
          on an unverified first attempt.
        </li>
        <li>
          <code>shared/identity.py</code>, the <code>entries</code>/<code>entry_legs</code>
          columns accountstore.py's real settlement math depends on -- see
          BoardLive.Relay above. (The <code>transactions</code>
          table used
          to be listed here too; it's a real Elixir port now, not a
          Python-only one -- same section.)
        </li>
        <li>
          <code>run/agent_daemon.py</code>: it runs Claude against this repo,
          gates on the Python test suite, commits and pushes. This app only
          queues its work (Control tab, agent instructions).
        </li>
        <li>
          <code>coverage_audit.py</code> isn't a data pipeline stage at all -- it
          patches this repo's own Python mapping config, gates the change on
          the Python test suite, commits, and pushes. There's nothing to move.
        </li>

        <li>
          Historical backtesting and ML, as originally planned -- <code>research/</code>
          at the repo root is a placeholder for it
          (see its README for why that's a new folder and not <code>batch_pickem/</code>
          or this Elixir app): needs a full
          season of game logs, ML tooling, and iteration speed a compiled
          BEAM app isn't the right tool for. Nothing lives there yet.
        </li>
      </ul>

      <h2 class="text-lg font-semibold">Repo organization</h2>

      <p>
        <code>lib/board_live/</code>
        is grouped by concern rather than one flat 16-module directory: <code>streaming/</code>
        (Ticker, Replay, ParlayProtocol, ParlaySocket, ParlaySupervisor --
        getting quotes in), <code>matching/</code>
        (Board, Matcher, Devig, MarketMap, Names -- joining a quote to the
        PrizePicks board), <code>recommendations/</code>
        (Correlation, ParlayBuilder, Payouts -- what to do with a match), <code>lake/</code>
        (Archive, History, Compactor, Monitor, Purge -- the data lake, both
        writing and reading it), and <code>analytics/</code>
        (Performance -- reading Python's board.db). Module names are
        unchanged (still <code>BoardLive.Matcher</code>, not <code>BoardLive.Matching.Matcher</code>) -- this is a file-layout
        change for readability, not a renaming that would have touched
        every call site and test for no functional gain. <code>test/board_live/</code>
        mirrors the same grouping.
      </p>

      <p>
        At the repo root: <code>batch_pickem/</code>
        is untouched and still the working daily-pick pipeline, kept
        exactly as a fallback; <code>research/</code>
        is new and empty on purpose (see above); everything else
        (<code>run/</code>, <code>shared/</code>, <code>prediction/</code>)
        is unchanged Python that this migration was never going to reach --
        DataDome-bound scraping, account/bet execution, and <code>coverage_audit.py</code>'s
        self-patching job, all covered above under "what stays Python."
      </p>
    </div>
    """
  end

  @doc false
  # Public so it's directly testable without mounting the LiveView. Groups
  # by {player, market} rather than a straight dedup: a player can tick many
  # times, often from more than one book, and collapsing to only the single
  # newest match would silently drop every OTHER book that priced the same
  # leg -- exactly the "book(s)" a recommendation should be able to show.
  # The newest match in each group is still what supplies the displayed
  # line/probability/edge (matches don't average multiple books' prices
  # into one fair value -- BoardLive.Matcher matches one quote at a time,
  # not a book consensus like batch_pickem/match.py's _consensus_at_line),
  # but every distinct book seen for that leg across the whole @matches
  # window is listed.
  def top_recommendations(matches, n \\ 10) do
    matches
    |> Enum.group_by(&{&1.player, &1.market})
    |> Enum.map(fn {_key, group} ->
      # group is already newest-first: callers (DashboardLive) prepend each
      # new match, and Enum.group_by preserves relative order within a group.
      newest = hd(group)

      {side, prob} =
        if newest.fair_prob_over >= newest.fair_prob_under,
          do: {"Over", newest.fair_prob_over},
          else: {"Under", newest.fair_prob_under}

      %{
        player: newest.player,
        # Map.get, not dot access: fixtures/messages built before `sport`
        # existed on a quote/match (BoardLive.Matcher defends the same way)
        # must not KeyError a render just because they predate the field.
        sport: Map.get(newest, :sport),
        market: newest.market,
        tier: newest.pp_tier,
        pp_line: newest.pp_line,
        book_line: Map.get(newest, :book_line),
        books:
          group
          |> Enum.map(&Map.get(&1, :book))
          |> Enum.reject(&is_nil/1)
          |> Enum.uniq()
          |> Enum.sort(),
        side: side,
        prob: prob,
        edge: Float.round(prob - 0.5, 4)
      }
    end)
    |> Enum.sort_by(& &1.edge, :desc)
    |> Enum.take(n)
  end

  # American odds are conventionally shown with an explicit sign on the
  # positive side ("+120", never bare "120") so O/U can't be misread as two
  # negative numbers when one side is plus money.
  defp format_odds(n) when n > 0, do: "+#{n}"
  defp format_odds(n), do: "#{n}"

  # accountstore.py keeps money as integer cents specifically so it never
  # accumulates float representation error over a summed column -- display
  # divides back to dollars only at the very last step, for a human.
  defp format_cents(nil), do: "-"
  defp format_cents(cents) when cents < 0, do: "−" <> format_cents(-cents)

  # Thousands-separated: $3,646.75, not $3646.75. Integer math, so a
  # cents value never picks up float rounding on its way to the page.
  defp format_cents(cents) do
    cents = round(cents)
    dollars = div(cents, 100) |> Integer.to_string() |> group_thousands()
    "$#{dollars}.#{cents |> rem(100) |> Integer.to_string() |> String.pad_leading(2, "0")}"
  end

  defp group_thousands(digits) do
    digits
    |> String.reverse()
    |> String.graphemes()
    |> Enum.chunk_every(3)
    |> Enum.map_join(",", &Enum.join/1)
    |> String.reverse()
  end

  defp format_epoch(nil), do: "-"

  defp format_epoch(ts) when is_number(ts) do
    ts |> round() |> DateTime.from_unix!() |> Calendar.strftime("%Y-%m-%d %H:%M")
  end

  # Same %H:%M grain as format_epoch/1, just from a DateTime (what
  # BoardLive.Lake.Compactor's :at field is) rather than a unix epoch
  # (what Performance's board.db rows carry).
  defp format_epoch_dt(nil), do: "-"
  defp format_epoch_dt(%DateTime{} = dt), do: Calendar.strftime(dt, "%Y-%m-%d %H:%M")

  @doc false
  # Public and pure so the Control tab's data lake summary is testable
  # without a real multi-gigabyte directory tree.
  def format_bytes(n) when n >= 1_000_000_000, do: "#{Float.round(n / 1_000_000_000, 2)} GB"
  def format_bytes(n) when n >= 1_000_000, do: "#{Float.round(n / 1_000_000, 1)} MB"
  def format_bytes(n) when n >= 1_000, do: "#{Float.round(n / 1_000, 1)} KB"
  def format_bytes(n), do: "#{n} B"

  # -- Performance tab pieces --

  attr :label, :string, required: true
  attr :value, :string, required: true
  # Signed cents when the value is money that can go either way; colors the
  # number green/red. nil keeps it neutral.
  attr :tone, :any, default: nil
  slot :inner_block

  defp stat_tile(assigns) do
    ~H"""
    <div class="border rounded p-3">
      <div class="text-xs text-gray-500">{@label}</div>
      <div class={["text-2xl font-semibold font-mono", tone_class(@tone) || "text-gray-900"]}>
        {@value}
      </div>
      <div class="text-xs text-gray-500 mt-1">{render_slot(@inner_block)}</div>
    </div>
    """
  end

  attr :result, :string, default: nil

  defp result_badge(assigns) do
    ~H"""
    <span class={[
      "px-1.5 py-0.5 rounded text-xs",
      case BoardLive.Relay.Results.canonical(@result) do
        r when r in ["won", "partial_win", "cashed_out"] -> "bg-green-50 text-green-700"
        "lost" -> "bg-red-50 text-red-700"
        r when r in ["refunded", "cancelled", "void"] -> "bg-gray-100 text-gray-600"
        _ -> "bg-blue-50 text-blue-700"
      end
    ]}>
      {String.replace(@result || "pending", "_", " ")}
    </span>
    """
  end

  attr :points, :list, required: true

  # Cumulative profit, one point per settled entry. Server-rendered SVG --
  # no JS dependency -- with a zero line, a few round-dollar gridlines, the
  # final value labeled at the line's end, and a per-entry hover target
  # (a transparent column carrying a <title>, wider than the 2px line).
  defp profit_chart(assigns) do
    assigns = assign(assigns, :geo, profit_chart_geometry(assigns.points))

    ~H"""
    <p :if={@points == []} class="text-gray-400 italic text-sm">no settled entries yet</p>
    <div :if={@points != []} class="overflow-x-auto">
      <svg
        viewBox={"0 0 #{@geo.w} #{@geo.h}"}
        class="w-full h-auto min-w-[560px]"
        role="img"
        aria-label={"Cumulative profit over #{length(@points)} settled entries, ending at #{format_signed_cents(List.last(@points).cum_cents)}"}
      >
        <g font-size="11" fill="#52514e">
          <g :for={t <- @geo.ticks}>
            <line
              x1={@geo.left}
              x2={@geo.w - @geo.right}
              y1={t.y}
              y2={t.y}
              stroke={if t.cents == 0, do: "#9ca3af", else: "#eceae4"}
              stroke-width="1"
            />
            <text x={@geo.left - 6} y={t.y + 4} text-anchor="end">{format_dollars(t.cents)}</text>
          </g>
          <text
            :for={x <- @geo.x_labels}
            x={x.x}
            y={@geo.h - 6}
            text-anchor={x.anchor}
          >
            {x.label}
          </text>
        </g>
        <polyline
          points={@geo.polyline}
          fill="none"
          stroke="#2a78d6"
          stroke-width="2"
          stroke-linejoin="round"
          stroke-linecap="round"
        />
        <circle
          cx={@geo.last.x}
          cy={@geo.last.y}
          r="4"
          fill="#2a78d6"
          stroke="#ffffff"
          stroke-width="2"
        />
        <text
          x={@geo.last.x - 8}
          y={@geo.label_y}
          text-anchor="end"
          font-size="12"
          font-weight="600"
          fill="#0b0b0b"
          stroke="#ffffff"
          stroke-width="4"
          paint-order="stroke"
        >
          {format_signed_cents(@geo.last.cum_cents)}
        </text>
        <g fill="transparent">
          <rect
            :for={p <- @geo.hits}
            x={p.x}
            y={@geo.top}
            width={p.width}
            height={@geo.h - @geo.top - @geo.bottom}
          >
            <title>
              #{p.i} {format_iso(p.created_at)}: {format_signed_cents(p.net_cents)} (total {format_signed_cents(
                p.cum_cents
              )})
            </title>
          </rect>
        </g>
      </svg>
    </div>
    """
  end

  @doc false
  # Public and pure so the chart's scaling is testable without rendering.
  def profit_chart_geometry(points) do
    {w, h, left, right, top, bottom} = {720, 220, 64, 16, 16, 24}
    n = max(length(points), 1)
    values = [0 | Enum.map(points, & &1.cum_cents)]
    step = nice_step(Enum.max(values) - Enum.min(values))
    lo = floor_to(Enum.min(values), step)
    hi = ceil_to(Enum.max(values), step)
    hi = if hi == lo, do: lo + step, else: hi
    plot_w = w - left - right
    plot_h = h - top - bottom
    x_of = fn i -> left + if(n == 1, do: plot_w / 2, else: (i - 1) * plot_w / (n - 1)) end
    y_of = fn c -> top + (hi - c) * plot_h / (hi - lo) end
    col = plot_w / n

    placed = Enum.map(points, &Map.merge(&1, %{x: x_of.(&1.i), y: y_of.(&1.cum_cents)}))
    last = List.last(placed) || %{x: left, y: y_of.(0), cum_cents: 0}

    %{
      w: w,
      h: h,
      left: left,
      right: right,
      top: top,
      bottom: bottom,
      ticks: for(c <- lo..hi//step, do: %{cents: c, y: y_of.(c)}),
      polyline:
        Enum.map_join(placed, " ", &"#{Float.round(&1.x * 1.0, 1)},#{Float.round(&1.y * 1.0, 1)}"),
      last: last,
      # The end label sits on whichever side of the line has room: below
      # the point when it is in the top half of the plot, above otherwise.
      label_y: if(last.y < top + plot_h / 2, do: last.y + 20, else: last.y - 10),
      hits: Enum.map(placed, &Map.merge(&1, %{x: &1.x - col / 2, width: col})),
      x_labels:
        case placed do
          [] ->
            []

          [first | _] ->
            last = List.last(placed)

            [
              %{x: left, label: format_date(first.created_at), anchor: "start"},
              %{x: w - right, label: format_date(last.created_at), anchor: "end"}
            ]
        end
    }
  end

  # A round gridline step giving roughly four bands: 1, 2 or 5 x 10^k
  # dollars, in cents.
  defp nice_step(range_cents) when range_cents <= 0, do: 100

  defp nice_step(range_cents) do
    raw = range_cents / 4
    mag = :math.pow(10, :math.floor(:math.log10(raw)))

    step =
      Enum.find([1, 2, 5, 10], fn m -> m * mag >= raw end)
      |> Kernel.*(mag)

    max(round(step), 100)
  end

  defp floor_to(v, step), do: Integer.floor_div(v, step) * step
  defp ceil_to(v, step), do: -Integer.floor_div(-v, step) * step

  defp tone_class(nil), do: nil
  defp tone_class(c) when c > 0, do: "text-green-700"
  defp tone_class(c) when c < 0, do: "text-red-700"
  defp tone_class(_), do: "text-gray-500"

  @doc false
  def format_signed_cents(nil), do: "-"
  def format_signed_cents(0), do: "$0.00"
  def format_signed_cents(c) when c > 0, do: "+" <> format_cents(c)
  def format_signed_cents(c), do: "−" <> format_cents(-c)

  # ROI and hit rate. signed? puts a + on positive ROI; a hit rate has no sign.
  @doc false
  def format_pct(v, signed? \\ true)
  def format_pct(nil, _), do: "-"

  def format_pct(v, signed?) do
    pct = :erlang.float_to_binary(abs(v) * 100.0, decimals: 1) <> "%"

    cond do
      not signed? -> pct
      v > 0 -> "+" <> pct
      v < 0 -> "−" <> pct
      true -> pct
    end
  end

  defp format_dollars(cents) when cents < 0, do: "−$#{div(-cents, 100)}"
  defp format_dollars(cents), do: "$#{div(cents, 100)}"

  # "2026-09-15T21:01:07.415-04:00" -> "2026-09-15 21:01", in the time zone
  # PrizePicks recorded it in (the bettor's local time), not converted.
  defp format_iso(nil), do: "-"

  defp format_iso(s) when is_binary(s) and byte_size(s) >= 16,
    do: String.slice(s, 0, 10) <> " " <> String.slice(s, 11, 5)

  defp format_iso(s), do: to_string(s)

  defp format_date(nil), do: ""
  defp format_date(s), do: String.slice(to_string(s), 0, 10)

  # Profit on one entry, or nil when it isn't a counted bet yet (open) or
  # never will be (void) -- the same split BoardLive.Performance uses.
  defp entry_profit(%{result: result, settled: settled} = e) do
    if settled == 1 and not BoardLive.Relay.Results.void?(result) do
      (e.amount_won_cents || 0) - (e.amount_bet_cents || 0)
    end
  end

  attr :run, :map, default: nil
  attr :request, :map, default: nil

  # The daily reconciliation's last result plus the button that starts one.
  # See BoardLive.Performance.Reconcile and prediction/pp_account.py's
  # _reconcile_lifetime for what each number means.
  defp reconcile_panel(assigns) do
    rec = assigns.run && assigns.run.metrics["reconcile"]

    assigns =
      assigns
      |> assign(:rec, rec)
      |> assign(:running, BoardLive.Performance.Reconcile.in_progress?(assigns.run))
      |> assign(:gap, rec && rec["lifetime_deposits"])

    ~H"""
    <div class="border rounded p-3 mb-4 text-sm">
      <div class="flex flex-wrap items-center gap-3 mb-1">
        <h3 class="font-semibold">Daily check</h3>
        <button
          phx-click="run_reconcile"
          disabled={@running}
          class={[
            "px-2 py-1 text-xs rounded border",
            if(@running,
              do: "text-gray-400 border-gray-200 cursor-not-allowed",
              else: "border-blue-400 text-blue-700 hover:bg-blue-50"
            )
          ]}
        >
          {if @running, do: "Check running...", else: "Run check now"}
        </button>
      </div>
      <p class="text-xs text-gray-500 mb-2">
        Every day at 09:00 (<code>algo - account batch</code>, <code>pp_account --daily</code>)
        re-fetches this and last month's ledger from PrizePicks, compares
        it row by row against what's stored, fixes anything missing or
        stale, and checks lifetime deposits against the account's own
        total -- walking further back when they disagree. Rows stored but
        absent from PrizePicks are reported, never deleted. The button starts
        the same scheduled task; it needs the Windows user logged in, since
        the fetch opens the signed-in Chrome.
      </p>

      <p :if={@request} class="text-xs mb-2">
        <%= case @request.result do %>
          <% {:ok, _} -> %>
            <span class="text-blue-700">
              Requested {format_epoch(@request.at)} -- the result shows here when the run finishes.
            </span>
          <% {:error, msg} -> %>
            <span class="text-red-600">Could not start the check: {msg}</span>
        <% end %>
      </p>

      <p :if={is_nil(@run)} class="text-gray-400 italic">no check has run yet</p>

      <div :if={@run}>
        <div class="mb-1">
          Last run {format_epoch(@run.started_ts)}:
          <span class={[
            "font-semibold",
            case @run.status do
              "ok" -> "text-green-600"
              "failed" -> "text-red-600"
              _ -> "text-blue-700"
            end
          ]}>
            {@run.status}
          </span>
          <span :if={@run.error} class="text-red-600 text-xs">-- {@run.error}</span>
        </div>

        <p :if={@run.status != "running" and is_nil(@rec)} class="text-gray-400 italic text-xs">
          no reconciliation recorded for this run {if @run.metrics["fetch_failed"],
            do: "(fetch failed: #{@run.metrics["fetch_failed"]})"}
        </p>

        <ul :if={@rec} class="text-xs space-y-0.5">
          <li>
            <span class={if @rec["ok"], do: "text-green-600", else: "text-amber-600"}>
              {if @rec["ok"], do: "Ledger matches PrizePicks", else: "Needs attention"}
            </span>
            -- {@rec["months_checked"]} month(s) checked{if @rec["deep_walk"],
              do: " (walked further back: lifetime deposits disagreed)"}
          </li>
          <li>
            Corrected {@rec["corrected"]}: {@rec["missing"]} missing row(s) added, {@rec["changed"]} stale row(s) updated
          </li>
          <li :if={@rec["extra"] > 0} class="text-amber-600">
            {@rec["extra"]} stored row(s) PrizePicks no longer lists (kept, not deleted)
          </li>
          <li :if={@rec["failed_months"] != []} class="text-red-600">
            Could not fetch: {Enum.join(@rec["failed_months"], ", ")}
          </li>
          <li :if={@gap}>
            Lifetime deposits: account {format_cents(@gap["account_cents"])},
            ledger {format_cents(@gap["ledger_cents"])}
            <span :if={(@gap["gap_cents"] || 0) > 0} class="text-amber-600">
              -- ledger short by {format_cents(@gap["gap_cents"])}; PrizePicks' ledger does not serve that older history
            </span>
          </li>
        </ul>
      </div>
    </div>
    """
  end

  defp tab_button(assigns) do
    ~H"""
    <button
      phx-click="switch_tab"
      phx-value-tab={@tab}
      class={[
        "px-3 py-2 text-sm border-b-2 -mb-px",
        if(@tab == @current,
          do: "border-blue-600 font-medium",
          else: "border-transparent text-gray-500"
        )
      ]}
    >
      {@label}
    </button>
    """
  end

  # "By stream" -- view one sport's quotes/matches at a time, or all of
  # them. A stream in this app IS a sport (one BoardLive.ParlaySocket per
  # sport), so filtering by sport is filtering by stream.
  defp stream_filter(assigns) do
    assigns = assign(assigns, :sports, BoardLive.ParlaySupervisor.sports())

    ~H"""
    <div class="flex gap-1 mb-2">
      <button
        phx-click={@event}
        phx-value-sport="all"
        class={[
          "px-2 py-0.5 text-xs rounded border",
          if(@selected == "all",
            do: "bg-gray-800 text-white border-gray-800",
            else: "border-gray-300"
          )
        ]}
      >
        all streams
      </button>
      <button
        :for={sport <- @sports}
        phx-click={@event}
        phx-value-sport={sport}
        class={[
          "px-2 py-0.5 text-xs rounded border font-mono",
          if(@selected == sport,
            do: "bg-gray-800 text-white border-gray-800",
            else: "border-gray-300"
          )
        ]}
      >
        {sport}
      </button>
    </div>
    """
  end

  @doc false
  # Public and pure -- "all" (the default) is not a real sport value, so it
  # can't just be MapSet-membership-checked against @rows/@matches like the
  # tier filter is.
  def filter_by_sport(rows, "all"), do: rows
  def filter_by_sport(rows, sport), do: Enum.filter(rows, &(Map.get(&1, :sport) == sport))
end
