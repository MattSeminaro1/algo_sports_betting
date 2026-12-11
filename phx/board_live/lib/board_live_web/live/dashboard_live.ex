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

  # RECOMMENDATIONS ARE COMPUTED ON A TIMER, NOT PER RENDER.
  #
  # The pool moved from a 25-row window to the full shared Universe (~1,200
  # props), and the ranking over it is not cheap: consensus across books, a
  # best leg per player, then every parlay combination. This page re-renders
  # several times a second, and doing that work inside render/1 put a
  # ~500ms GC on the mount path and timed out unrelated GenServer calls.
  #
  # Five seconds is also better to READ. Recomputing four times a second made
  # the table flicker between near-identical rankings while you were trying
  # to look at it.
  @rec_refresh_ms 5_000

  # Config-overridable so the test env can set 0 and see a broadcast reflected
  # in the very next render. In production the debounce is the whole point;
  # in a test, "eventually" is a flake.
  defp rec_refresh_ms,
    do: Application.get_env(:board_live, :rec_refresh_ms, @rec_refresh_ms)

  # How often buffered stream messages are actually rendered. See the
  # handle_info({:tick, ...}) clause for why this exists at all.
  @flush_interval_ms 250
  # Long enough that a double-tap is swallowed, short enough that a genuine
  # re-send after the board moves is not blocked.
  @push_cooldown_ms 10_000

  @tabs ~w(live matched recommendations performance paper coverage control history agents docs)

  @impl true
  def mount(_params, _session, socket) do
    if connected?(socket) do
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.ParlaySocket.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Matcher.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Relay.Store.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Performance.topic())
      Process.send_after(self(), :poll_control, @poll_interval_ms)
      Process.send_after(self(), :flush_stream, @flush_interval_ms)
      Process.send_after(self(), :refresh_recommendations, 0)
    end

    {:ok,
     socket
     |> assign(:tab, "live")
     # Agents tab. Loaded lazily in select_tab/2, like history -- reading the
     # run log and scanning data/agents at mount would cost every visitor a
     # SQLite open and a directory listing for a tab most never open.
     # Paper tab, loaded lazily in select_tab/2 like history and agents.
     |> assign(:paper_entries, [])
     |> assign(:paper_summary, nil)
     |> assign(:paper_sections, [])
     |> assign(:paper_sources, [])
     |> assign(:paper_triggers, [])
     |> assign(:paper_open, nil)
     |> assign(:agents, [])
     |> assign(:agent_answers, %{})
     |> assign(:agent_busy, nil)
     |> assign(:agent_open_report, nil)
     |> assign(:agent_report_body, nil)
     |> assign(:tick_count, 0)
     |> assign(:rows, [])
     |> assign(:match_count, 0)
     |> assign(:matches, [])
     # Filled by :refresh_recommendations, which is sent immediately on mount
     # and every @rec_refresh_ms after. [] until the first one lands, which
     # renders as "nothing matched yet" rather than crashing on a missing
     # assign.
     |> assign(:rec_universe, [])
     |> assign(:rec_refreshed_at, 0)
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
     # Nothing narrowed on load -- see BoardLive.Recommendations.Filters.
     |> assign(:rec_filters, BoardLive.Recommendations.Filters.default())
     |> assign(:push_result, nil)
     |> assign(:pusher, pusher_status())
     |> assign(:push_times_error, nil)
     |> assign(:reconcile_request, nil)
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

  def handle_event("filter_live_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :live_sport_filter, sport)}
  end

  def handle_event("filter_matched_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :matched_sport_filter, sport)}
  end

  def handle_event("filter_recommendations_sport", %{"sport" => sport}, socket) do
    {:noreply, assign(socket, :recommendations_sport_filter, sport)}
  end

  # The form carries all three selects on every change, so the params ARE the
  # complete filter state -- see Filters.from_params/1 for why that is built
  # from the default rather than merged into what was there.
  def handle_event("set_rec_filters", params, socket) do
    {:noreply,
     assign(socket, :rec_filters, BoardLive.Recommendations.Filters.from_params(params))}
  end

  def handle_event("clear_rec_filters", _params, socket) do
    {:noreply, assign(socket, :rec_filters, BoardLive.Recommendations.Filters.default())}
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

  # ------------------------------------------------------------------ agents
  #
  # ASK IS SAFE TO EXPOSE AS A TEXT BOX and `run` is not the same thing.
  # agents/runner.py routes every question through the sealed read-only profile
  # whichever agent it names, so the worst a crafted question can produce is a
  # SELECT. `run` can rewrite the repository and commit to main, so the name is
  # dispatched from BoardLive.Agents.known/0 and never from the request --
  # exactly as run/agent_daemon.py dispatches from its TARGETS table.

  def handle_event("paper_legs", %{"id" => id}, socket) do
    id = String.to_integer(id)
    open = if socket.assigns.paper_open == id, do: nil, else: id
    {:noreply, assign(socket, :paper_open, open)}
  end

  def handle_event("agent_ask", %{"name" => name, "question" => q}, socket) do
    q = String.trim(q)

    cond do
      q == "" ->
        {:noreply, socket}

      not BoardLive.Agents.known?(name) ->
        {:noreply, put_flash(socket, :error, "unknown agent")}

      true ->
        BoardLive.Agents.ask(name, q, self())
        {:noreply, assign(socket, :agent_busy, name)}
    end
  end

  def handle_event("agent_run", %{"name" => name}, socket) do
    if BoardLive.Agents.known?(name) do
      BoardLive.Agents.run(name, self())

      # Status refreshed immediately so the row flips to RUNNING rather than
      # waiting for the next poll. A button that appears to do nothing gets
      # pressed again, and the second run would refuse on a dirty tree and read
      # as the agent failing rather than the button being slow.
      {:noreply,
       socket
       |> assign(:agent_busy, name)
       |> assign(:agents, BoardLive.Agents.status())}
    else
      {:noreply, put_flash(socket, :error, "unknown agent")}
    end
  end

  def handle_event("agent_report", %{"name" => name}, socket) do
    if socket.assigns.agent_open_report == name do
      {:noreply, socket |> assign(:agent_open_report, nil) |> assign(:agent_report_body, nil)}
    else
      body = name |> BoardLive.Agents.latest_report() |> BoardLive.Agents.read_report()
      {:noreply, socket |> assign(:agent_open_report, name) |> assign(:agent_report_body, body)}
    end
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

  def handle_event("set_push_interval", %{"minutes" => minutes}, socket) do
    # "" is the Off option's value -- a select cannot carry nil.
    parsed =
      case Integer.parse(to_string(minutes)) do
        {n, _} when n > 0 -> n
        _ -> nil
      end

    BoardLive.Recommendations.Pusher.set_interval(parsed)
    {:noreply, assign(socket, :pusher, pusher_status())}
  end

  # A TYPO MUST SAY SO. Silently dropping "7:00" would leave the user with a
  # schedule they believe is set and a push that never comes, and no way to
  # tell the two apart -- so the refused values are named back at them.
  def handle_event("set_push_times", %{"times" => text}, socket) do
    alias BoardLive.Recommendations.Pusher

    case Pusher.set_times(Pusher.parse_times(text)) do
      {:error, :unavailable} ->
        {:noreply, assign(socket, :push_times_error, "scheduler is not running")}

      {:error, bad} ->
        {:noreply, assign(socket, :push_times_error, Enum.join(bad, ", "))}

      _ok ->
        {:noreply,
         socket
         |> assign(:pusher, pusher_status())
         |> assign(:push_times_error, nil)}
    end
  end

  def handle_event("toggle_push_paused", _params, socket) do
    case BoardLive.Recommendations.Pusher.set_paused(not socket.assigns.pusher.paused) do
      {:error, :unavailable} ->
        {:noreply, assign(socket, :push_times_error, "scheduler is not running")}

      _ok ->
        {:noreply,
         socket
         |> assign(:pusher, pusher_status())
         |> assign(:push_times_error, nil)}
    end
  end

  # Sends the Recommendations shortlist to the phone. Kept with the other
  # handle_event clauses because Elixir wants same-name/arity clauses grouped,
  # and the prod release build treats that warning as an error.
  def handle_event("push_shortlist", _params, socket) do
    # THE SHARED POOL, not socket.assigns.matches. That list is capped at
    # @max_rows (25) because it also backs the Live Board TABLE, where 25 rows
    # is the right amount to look at -- but ranking 25 recent matches and
    # calling the winner "the best play" is a different claim entirely.
    # Read LIVE here, not from the cached assign: a button press is a
    # deliberate act and should send what is true now, not what the 5-second
    # timer last saw.
    rec_matches =
      filter_by_sport(
        BoardLive.Recommendations.Universe.all() ++ socket.assigns.matches,
        socket.assigns.recommendations_sport_filter
      )

    # A DOUBLE-TAP MUST NOT SEND TWICE. A phone notification is not idempotent
    # the way a re-render is, and the button sits on a page that updates
    # underneath you, so a second click while the first is landing is the
    # normal accident rather than an unlikely one.
    now = System.monotonic_time(:millisecond)
    last = socket.assigns[:push_at]

    cond do
      # `is_integer(last)`, NOT `last || 0`. Erlang's monotonic clock starts at
      # an arbitrary point that is routinely NEGATIVE, so defaulting "never
      # pushed" to 0 made `now - last` negative on a fresh mount -- which is
      # less than the cooldown, so the FIRST click on every page load reported
      # "just sent" and never pushed at all. Caught by a test; it would have
      # looked like the button simply not working.
      is_integer(last) and now - last < @push_cooldown_ms ->
        {:noreply, assign(socket, :push_result, "just sent -- wait a moment")}

      rec_matches == [] ->
        {:noreply, assign(socket, :push_result, "nothing matched to send")}

      true ->
        # THE BUTTON SENDS WHAT THE TAB IS SHOWING. If the screen is
        # narrowed to 2-leg entries within three hours, a push that ignored
        # that would contradict the page it was pressed on -- and the
        # message names the narrowing, because a notification read later has
        # no dropdown next to it.
        {title, body} =
          rec_matches
          |> BoardLive.Recommendations.Shortlist.build(
            BoardLive.Recommendations.Shortlist.top_n(),
            socket.assigns.rec_filters
          )
          |> BoardLive.Recommendations.Shortlist.to_message()

        # OFF THE LIVEVIEW PROCESS. This used to call Notify.push/2 inline, and
        # a LiveView handle_event is synchronous: the process is blocked until
        # it returns, so the whole page froze for the round trip. Measured
        # 2026-09-16: ~400ms to ntfy.sh on a good connection -- and the client
        # timeout is 10 SECONDS, so one slow request meant ten seconds of a
        # completely dead page, on a tab that is also re-rendering 4x a second
        # off the live stream.
        #
        # Task.start, not start_link: an unlinked task cannot take the LiveView
        # down with it. Notify.push/3 already returns tagged tuples rather than
        # raising, so there is nothing to trap -- this is belt and braces.
        parent = self()

        Task.start(fn ->
          send(parent, {:push_result, title, BoardLive.Notify.push(title, body)})
        end)

        {:noreply, socket |> assign(:push_result, "sending…") |> assign(:push_at, now)}
    end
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

  # Every Performance-tab read, in one place, as assigns, so the live updates
  # below refresh the whole tab. The tab is deposits and withdrawals only --
  # see BoardLive.Performance's moduledoc for why the betting math went.
  defp assign_performance(socket) do
    rows = BoardLive.Performance.money_rows()
    curve = BoardLive.Performance.money_curve(rows)

    socket
    |> assign(:perf_summary, BoardLive.Performance.money_summary(rows))
    |> assign(:perf_months, BoardLive.Performance.money_by_month(rows))
    |> assign(:perf_curve, curve)
    |> assign(:perf_recent, curve |> Enum.reverse() |> Enum.take(25))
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
  # BUFFERED, NOT ASSIGNED. This is why the page stops fighting your clicks.
  #
  # These two used to assign on EVERY message. Measured 2026-09-16: 153
  # quotes/sec off the live sockets, so the LiveView re-rendered and pushed a
  # websocket diff 153 times a second and the browser applied 153 DOM patches a
  # second. The server shrugged that off -- reductions sat under 1% of one core,
  # max message queue 1, run queue 0 -- but the BROWSER's main thread is single
  # threaded, and a click has to queue behind all of it. Hence "when it streams
  # fast I can't click the other tabs".
  #
  # Returning the socket UNCHANGED is the whole trick: with no assign, change
  # tracking finds nothing dirty, so no diff is computed and nothing is sent
  # down the socket at all. The work moves to :flush_stream below, 4x a second.
  #
  # The buffer lives in the process dictionary rather than an assign precisely
  # BECAUSE an assign would defeat the purpose -- assigning is the thing being
  # avoided. It is process-local to this LiveView and dies with it.
  # An agent finished. For a privileged run this can be twenty-five minutes
  # after the click, so the page has been reading status/0 in the meantime and
  # this only carries the final text.
  def handle_info({:agent_answer, name, result}, socket) do
    text =
      case result do
        {:ok, out} -> out
        {:error, out} -> "FAILED\n" <> out
      end

    {:noreply,
     socket
     |> assign(:agent_busy, nil)
     |> assign(:agent_answers, Map.put(socket.assigns.agent_answers, name, text))
     |> assign(:agents, BoardLive.Agents.status())}
  end

  def handle_info({:tick, quote_}, socket) do
    if buffer_stream?() do
      Process.put(:tick_buf, [quote_ | Process.get(:tick_buf, [])])
      {:noreply, socket}
    else
      {:noreply,
       socket
       |> assign(:rows, Enum.take([quote_ | socket.assigns.rows], @max_rows))
       |> update(:tick_count, &(&1 + 1))}
    end
  end

  def handle_info({:matched, matched}, socket) do
    if buffer_stream?() do
      Process.put(:match_buf, [matched | Process.get(:match_buf, [])])
      {:noreply, socket}
    else
      {:noreply,
       socket
       |> assign(:matches, Enum.take([matched | socket.assigns.matches], @max_rows))
       |> update(:match_count, &(&1 + 1))
       # DEBOUNCED, not per match. Matches arrive ~17/second and ranking the
       # whole Universe is not cheap, but waiting the full timer after a
       # match lands makes the tab feel stale. Refresh at most once per
       # window, on arrival.
       |> maybe_refresh_recommendations()}
    end
  end

  # One render per @flush_interval_ms instead of one per message. 250ms is
  # four updates a second: past the point a human can read a scrolling table,
  # and ~38x fewer diffs than before.
  #
  # Counts come from the buffer length, so tick_count stays exact -- throttling
  # the RENDER must not start throttling the arithmetic.
  # The async push landing. Its own clause rather than a reply inside
  # handle_event, because the work deliberately happens off this process.
  def handle_info({:push_result, title, outcome}, socket) do
    text =
      case outcome do
        :ok -> "sent: #{title}"
        {:error, :disabled} -> "pushes are disabled in this environment"
        {:error, :not_configured} -> "no ntfy_topic in config.local.json"
        {:error, reason} -> "push failed (#{inspect(reason)})"
      end

    {:noreply, assign(socket, :push_result, text)}
  end

  def handle_info(:flush_stream, socket) do
    Process.send_after(self(), :flush_stream, @flush_interval_ms)

    ticks = Process.get(:tick_buf, [])
    matches = Process.get(:match_buf, [])
    Process.put(:tick_buf, [])
    Process.put(:match_buf, [])

    socket =
      if ticks == [] do
        socket
      else
        socket
        |> assign(:rows, Enum.take(ticks ++ socket.assigns.rows, @max_rows))
        |> update(:tick_count, &(&1 + length(ticks)))
      end

    socket =
      if matches == [] do
        socket
      else
        socket
        |> assign(:matches, Enum.take(matches ++ socket.assigns.matches, @max_rows))
        |> update(:match_count, &(&1 + length(matches)))
      end

    {:noreply, socket}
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

  def handle_info(:refresh_recommendations, socket) do
    Process.send_after(self(), :refresh_recommendations, @rec_refresh_ms)
    {:noreply, refresh_recommendations(socket)}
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
      |> assign(:pusher, pusher_status())
      |> assign(:control_poll, %{
        at_ms: now,
        seen: matcher_stats.seen,
        matched: matcher_stats.matched
      })

    {:noreply, socket}
  end

  defp maybe_refresh_recommendations(socket) do
    if now_ms() - socket.assigns.rec_refreshed_at >= rec_refresh_ms() do
      refresh_recommendations(socket)
    else
      socket
    end
  end

  # THE SHARED POOL PLUS THIS VIEW'S OWN RECENT MATCHES.
  #
  # Union, not either-or. The Universe is the real answer in production -- it
  # holds every prop the books are quoting, where socket.assigns.matches is
  # capped at @max_rows because it also backs the Live Board TABLE. But a
  # match broadcast directly at one LiveView (which is how the test suite
  # drives this page, and what happens in the instant before the Universe
  # process has seen it) must still be rankable.
  #
  # Safe to concatenate because BoardLive.Consensus groups by (prop, book) and
  # keeps the newest -- a prop present in both collapses to one quote rather
  # than counting as two books agreeing.
  defp refresh_recommendations(socket) do
    # RE-CHECKED AGAINST THE BOARD, as the push already was: a pool entry can
    # describe a row PrizePicks has since retiered or pulled, and the tab must
    # not offer what the phone has dropped. See Shortlist.reject_moved_matches/2.
    pool =
      (BoardLive.Recommendations.Universe.all() ++ socket.assigns.matches)
      |> BoardLive.Recommendations.Shortlist.reject_moved_matches()

    socket
    |> assign(:rec_universe, pool)
    |> assign(:rec_refreshed_at, now_ms())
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

  # Gated the same way :start_parlay_stream and :start_archive are, and for the
  # same reason: the test env wants the synchronous behaviour so a broadcast is
  # observable in the very next render/1, while every real environment wants the
  # throttle. Defaults to ON -- config/test.exs is the one place that turns it
  # off, so a new environment gets the fast path rather than inheriting a
  # test-only compromise.
  # Degrades to a disabled-looking status rather than raising: the scheduler is
  # gated off in the test env, and a Control tab that 500s because an optional
  # child is not running would be a poor trade for a convenience feature.
  defp pusher_status do
    BoardLive.Recommendations.Pusher.status()
  catch
    :exit, _ ->
      # EVERY KEY THE TEMPLATE READS, including the fixed-time ones. This
      # clause exists for the case where the Pusher is down, which is exactly
      # when a missing key would take the whole Control tab with it.
      %{
        interval_minutes: nil,
        at_times: [],
        paused: false,
        next_at: nil,
        last_push_at: nil,
        last_result: nil,
        sent_count: 0,
        suppressed_count: 0,
        window: 0
      }
  end

  defp buffer_stream?, do: Application.get_env(:board_live, :buffer_stream_updates, true)

  defp now_ms, do: System.monotonic_time(:millisecond)

  # Read once per tab open, not per render: three derived tables off one query.
  defp assign_paper(socket) do
    rows = BoardLive.Paper.entries()

    socket
    |> assign(:paper_entries, rows)
    |> assign(:paper_summary, BoardLive.Paper.summary(rows))
    |> assign(:paper_sections, BoardLive.Paper.by_section(rows))
    |> assign(:paper_sources, BoardLive.Paper.by_source(rows))
    |> assign(:paper_triggers, BoardLive.Paper.by_trigger(rows))
  end

  defp select_tab(socket, tab) do
    socket = assign(socket, :tab, tab)

    case tab do
      # History is loaded HERE, on first open, not at mount -- see
      # assign_history_lazily/1 for the 2.5 seconds that bought back.
      "history" -> assign_history_lazily(socket)
      "agents" -> assign(socket, :agents, BoardLive.Agents.status())
      "paper" -> assign_paper(socket)
      _ -> socket
    end
  end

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
        (BoardLive.ParlaySocket, {length(BoardLive.ParlaySupervisor.sports())} sports).
        See the Docs tab for details.
      </p>
      
      <div class="flex gap-1 border-b mb-4 flex-wrap">
        <.tab_button tab="live" current={@tab} label={"Live Board (#{@tick_count})"} />
        <.tab_button tab="matched" current={@tab} label={"Matched Props (#{@match_count})"} />
        <.tab_button tab="recommendations" current={@tab} label="Recommendations" />
        <.tab_button tab="performance" current={@tab} label="Performance" />
        <.tab_button tab="paper" current={@tab} label="Paper" />
        <.tab_button tab="coverage" current={@tab} label="Coverage" />
        <.tab_button tab="control" current={@tab} label="Control" />
        <.tab_button tab="history" current={@tab} label="History" />
        <.tab_button tab="agents" current={@tab} label="Agents" />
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
              
              <th class="py-1 pr-3">At (CT)</th>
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
              
              <td class="py-1 pr-3 text-gray-400">{BoardLive.LocalTime.format(r.at, "%H:%M:%S")}</td>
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
          <strong>Side is the PrizePicks line's direction, not the book's.</strong>
          The books quote one number and PrizePicks offers another 45% of the
          time, so a row is ranked by how much SOFTER the PrizePicks line is:
          books saying 52% to clear 40 while PrizePicks offers 20 means
          clearing 20 is <em>at least</em>
          52% -- guaranteed, because a lower
          line is always easier. That is why those rows show &ge; and why
          Fair Prob is a floor, not an estimate. Turning the floor into a point
          estimate needs a distribution model calibrated against graded
          outcomes, which is deliberately not done yet.
          Edge = |fair probability - 0.50| -- how far the devigged
          book price is from a coinflip. This is NOT PrizePicks-specific EV:
          it doesn't account for payout-tier multipliers (batch_pickem's
          price_tiers.py models those with a playing-time-adjusted
          probability curve, not ported here). A real edge signal, a
          simplified one -- see Docs.
        </p>
        
        <.stream_filter selected={@recommendations_sport_filter} event="filter_recommendations_sport" />
        <.rec_filter_bar filters={@rec_filters} /> <% rec_matches =
          @rec_universe
          |> filter_by_sport(@recommendations_sport_filter)
          |> BoardLive.Recommendations.Filters.legs(@rec_filters) %>
        <div class="flex items-center gap-3 my-2">
          <button
            phx-click="push_shortlist"
            disabled={rec_matches == []}
            class="px-3 py-1 rounded bg-gray-800 text-white text-xs disabled:opacity-40"
          >
            Push top 3 to phone
          </button>
           <span :if={@push_result} class="text-xs text-gray-500">{@push_result}</span>
        </div>
        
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
              
              <th class="py-1 pr-3">PP line</th>
              
              <th class="py-1 pr-3">To game</th>
            </tr>
          </thead>
          
          <tbody>
            <tr :for={r <- top_recommendations(rec_matches)} class="border-b border-gray-100">
              <td class="py-1 pr-3">{r.player}</td>
              
              <td class="py-1 pr-3 font-mono text-xs">{r.sport}</td>
              
              <td class="py-1 pr-3">{r.market}</td>
              
              <td class="py-1 pr-3 capitalize">{r.tier}</td>
              
              <td class="py-1 pr-3 font-medium">{r.side}</td>
              
              <td class="py-1 pr-3">
                {r.pp_line}
                <span :if={r.flash} class="text-orange-600 text-xs font-semibold">
                  FLASH from {r.base_line}
                </span>
              </td>
              
              <td class="py-1 pr-3">{r.book_line}</td>
              
              <td class="py-1 pr-3 text-xs">{Enum.join(r.books, ", ")}</td>
              
              <td class="py-1 pr-3 font-mono">
                <span :if={!r.line_match} class="text-gray-400">&ge;</span>{r.prob}
              </td>
              
              <td class="py-1 pr-3 font-mono text-green-600">+{r.edge}</td>
              
              <td class="py-1 pr-3 font-mono">
                <span :if={r.line_edge > 0} class="text-blue-600">
                  {Float.round(r.line_edge * 100, 1)}% softer
                </span>
                 <span :if={r.line_edge == 0.0} class="text-gray-400">exact</span>
              </td>
              
              <td class="py-1 pr-3 font-mono text-xs">{format_countdown(r.secs_to_game)}</td>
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
          (what research/correlation.py exists to verify empirically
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
         <% parlays =
          BoardLive.ParlayBuilder.possible_parlays(rec_matches,
            sizes: BoardLive.Recommendations.Filters.sizes(@rec_filters, 2..6)
          )
          |> Enum.filter(&BoardLive.Recommendations.Filters.keep_play?(&1, @rec_filters)) %>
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
        <% s = @perf_summary %> <% this_month = List.first(@perf_months) %>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
          <.stat_tile label="Deposited" value={format_cents(s.deposited_cents)}>
            {s.n_deposits} deposits since {format_date(s.first_at)}
          </.stat_tile>
          
          <.stat_tile label="Withdrawn" value={format_cents(s.withdrawn_cents)}>
            {s.n_withdrawals} withdrawals
          </.stat_tile>
          
          <.stat_tile label="Net" value={format_signed_cents(s.net_cents)} tone={s.net_cents}>
            withdrawn minus deposited
          </.stat_tile>
          
          <.stat_tile
            label={if this_month, do: this_month.label, else: "This month"}
            value={format_signed_cents(this_month && this_month.net_cents)}
            tone={this_month && this_month.net_cents}
          >
            {if this_month,
              do:
                "#{format_cents(this_month.deposited_cents)} in, #{format_cents(this_month.withdrawn_cents)} out",
              else: "nothing yet"}
          </.stat_tile>
        </div>
        
        <div class="border rounded p-3 mb-4">
          <div class="flex flex-wrap items-baseline justify-between gap-2 mb-1">
            <h3 class="text-sm font-semibold">Net over time</h3>
            
            <span class="text-xs text-gray-500">
              withdrawn minus deposited after every transaction; hover for each one
            </span>
          </div>
           <.cash_chart points={@perf_curve} />
        </div>
        
        <h3 class="text-sm font-semibold mb-1">By month</h3>
        
        <div class="overflow-x-auto mb-4">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">Month (CT)</th>
                
                <th class="py-1 pr-3 text-right">Deposited</th>
                
                <th class="py-1 pr-3 text-right">Withdrawn</th>
                
                <th class="py-1 pr-3 text-right">Net</th>
                
                <th class="py-1 pr-3 text-right"># deposits</th>
                
                <th class="py-1 pr-3 text-right"># withdrawals</th>
              </tr>
            </thead>
            
            <tbody>
              <tr :for={m <- @perf_months} class="border-b border-gray-100">
                <td class="py-1 pr-3 whitespace-nowrap">{m.label}</td>
                
                <td class="py-1 pr-3 text-right font-mono">{format_cents(m.deposited_cents)}</td>
                
                <td class="py-1 pr-3 text-right font-mono">{format_cents(m.withdrawn_cents)}</td>
                
                <td class={["py-1 pr-3 text-right font-mono", tone_class(m.net_cents)]}>
                  {format_signed_cents(m.net_cents)}
                </td>
                
                <td class="py-1 pr-3 text-right">{m.n_deposits}</td>
                
                <td class="py-1 pr-3 text-right">{m.n_withdrawals}</td>
              </tr>
            </tbody>
          </table>
        </div>
        
        <p :if={@perf_months == []} class="text-gray-400 italic mb-4">
          no deposits or withdrawals recorded yet
        </p>
        
        <h3 class="text-sm font-semibold mb-1">Recent deposits &amp; withdrawals</h3>
        
        <div class="overflow-x-auto mb-4">
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left border-b">
                <th class="py-1 pr-3">When (CT)</th>
                
                <th class="py-1 pr-3">Type</th>
                
                <th class="py-1 pr-3 text-right">Amount</th>
                
                <th class="py-1 pr-3">Method</th>
              </tr>
            </thead>
            
            <tbody>
              <tr :for={t <- @perf_recent} class="border-b border-gray-100">
                <td class="py-1 pr-3 text-gray-500 whitespace-nowrap">{format_iso(t.created_at)}</td>
                
                <td class="py-1 pr-3 capitalize">{t.kind}</td>
                
                <td class={["py-1 pr-3 text-right font-mono", tone_class(t.net_cents)]}>
                  {format_signed_cents(t.net_cents)}
                </td>
                
                <td class="py-1 pr-3 text-xs text-gray-500">{t.method || "-"}</td>
              </tr>
            </tbody>
          </table>
        </div>
         <.reconcile_panel run={@last_reconcile} request={@reconcile_request} />
        <%!-- phx-mounted ignore_attributes("open"): this LiveView re-renders
        every second (:poll_control), and each patch reset a <details> the
        server never marked open back to closed -- a click opened it for
        under 300ms. Ignoring "open" leaves it to the browser. Needs a stable
        id so the patch can match the element. --%>
        <details id="perf-how-computed" phx-mounted={JS.ignore_attributes("open")}>
          <summary class="text-sm font-semibold cursor-pointer">
            How these numbers are computed
          </summary>
          
          <div class="text-xs text-gray-600 space-y-2 mt-2">
            <p>
              Only money moving in and out of the account: every <code>deposit</code>
              and <code>withdrawal</code>
              row in PrizePicks' ledger (<code>transactions</code>
              in <code>data/board.db</code>), read by <code>BoardLive.Performance</code>.
              Stakes, payouts and promos are not counted. Net is withdrawn minus
              deposited, so positive means more has come out than went in.
            </p>
            
            <p>
              Months are Chicago calendar months. PrizePicks' ledger starts in
              January 2025; any deposits before that are not in these totals
              (the daily check reports the difference against the account's
              lifetime total).
            </p>
            
            <p>
              <strong>Live:</strong>
              a deposit or withdrawal captured by the browser extension shows up
              the moment <code>BoardLive.Relay.Store.record_transactions/3</code>
              writes it, and anything written by another process (the daily
              check, a manual <code>pp_account</code>
              poll) within a second, via <code>BoardLive.Performance.Watcher</code>.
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
            <strong>Name join.</strong> <code>BoardLive.Names.name_key(quote.player)</code>
            looks up <code>BoardLive.Board</code>'s
            in-memory index -- the same normalization <code>shared/names.py</code>
            uses, so "A. Judge" and "Aaron Judge"
            key identically. No board rows for this name at all -> no match.
          </li>
          
          <li>
            <strong>Market join.</strong> <code>BoardLive.MarketMap.to_stat_type/1</code>
            converts the quote's ParlayAPI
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
            <strong>Takeable-side check.</strong>
            The side the step above chose has to be a side PrizePicks will
            actually accept. <code>board.wager_sides</code>
            is <code>over</code>, <code>under</code>
            or <code>under_or_over</code>, and a match whose chosen side is not
            offered is DROPPED rather than switched -- if the under is the
            value side then the over is a bet the model thinks is bad, so
            offering it instead would recommend a negative-EV leg to fill a
            slot. Added 2026-09-30 after the push recommended <em>Under 1.5 shots on goal</em>
            on an over-only demon: a demon's
            line is set above the true line by design, so the under is always
            the value side and its displacement is the largest on the board --
            the logic that found an edge was the logic that found unplaceable
            bets, and it ranked them first. The tier filter does not cover it
            (1,061 <em>standard</em>
            rows are over-only, and a line can be
            re-tiered after it was matched). A NULL <code>wager_sides</code>
            is kept: the field is missing from some
            capture paths rather than false.
          </li>
          
          <li>
            <strong>Devig.</strong> <code>BoardLive.Devig.devig_two_way/2</code> needs real American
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
          hand-curated table -- just the markets observed live across the {length(
            BoardLive.ParlaySupervisor.sports()
          )} streamed sports
          ({Enum.join(BoardLive.ParlaySupervisor.sports(), ", ")}), verified against real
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
        
        <div class="border rounded p-3 mb-4">
          <div class="flex items-center justify-between mb-1">
            <div class="font-medium text-sm">Scheduled push to phone</div>
            
            <button
              phx-click="toggle_push_paused"
              class={[
                "px-2 py-0.5 rounded border text-xs",
                if(@pusher.paused,
                  do: "bg-amber-100 border-amber-500 text-amber-800",
                  else: "border-gray-300 text-gray-600"
                )
              ]}
            >
              {if @pusher.paused, do: "PAUSED -- resume", else: "pause"}
            </button>
          </div>
          
          <p :if={@pusher.paused} class="text-xs text-amber-700 mb-1">
            Paused. The schedule below is kept, and nothing is sent -- a time
            that comes round while paused is skipped, not queued, so resuming
            will not fire one you already silenced.
          </p>
          
          <p class="text-xs text-gray-500 mb-2">
            Sends the same top-3 shortlist the Recommendations tab pushes, on a
            timer, with no browser open -- it keeps its own match window rather
            than reading a tab's. <strong>A run that would repeat the previous
            shortlist sends nothing instead</strong>, so an unchanged board stays
            quiet. The manual button still works and is unaffected.
          </p>
          
          <form id="push-interval" phx-change="set_push_interval" class="flex items-center gap-3">
            <label class="text-xs text-gray-500 w-20">Every</label>
            <select name="minutes" class="border rounded px-2 py-1 text-sm">
              <option
                :for={{label, value} <- BoardLive.Recommendations.Pusher.intervals()}
                value={value}
                selected={@pusher.interval_minutes == value}
              >
                {label}
              </option>
            </select>
            
            <span class="text-xs text-gray-500">
              {@pusher.window} matches held · {@pusher.sent_count} sent · {@pusher.suppressed_count} suppressed
            </span>
          </form>
          
          <form id="push-at" phx-submit="set_push_times" class="flex items-center gap-3 mt-2">
            <label class="text-xs text-gray-500 w-20">At</label>
            <input
              type="text"
              name="times"
              value={Enum.join(@pusher.at_times, ", ")}
              placeholder="17:00, 09:30"
              class="border rounded px-2 py-1 text-sm font-mono w-40"
            /> <button type="submit" class="px-2 py-1 rounded border text-xs">set</button>
            <span :if={@pusher.next_at} class="text-xs text-gray-500">
              next at {@pusher.next_at} local
            </span>
            
            <span :if={@pusher.at_times == []} class="text-xs text-gray-400">
              no fixed times
            </span>
          </form>
          
          <p class="text-xs text-gray-500 mt-1">
            <strong>"Every" answers how often; "At" answers when.</strong>
            An interval drifts with whenever the service last restarted, so it
            cannot land beside the 17:00 batch -- set a time for that. Both may
            be on at once, times are LOCAL, and a time more than {BoardLive.Recommendations.Pusher.grace_minutes()}m late (service
            was down) is skipped rather than sent for a slate that has moved on.
          </p>
          
          <div :if={@push_times_error} class="text-xs text-red-600 mt-1">
            {if @push_times_error == "scheduler is not running",
              do: "the scheduler is not running -- nothing was changed",
              else: "not a 24h HH:MM time: #{@push_times_error}"}
          </div>
          
          <div :if={@pusher.last_result} class="text-xs text-gray-500 mt-1">
            last: {@pusher.last_result}
          </div>
        </div>
        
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
              <th class="py-1 pr-3">At (CT)</th>
              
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
              <td class="py-1 pr-3 text-gray-400">{BoardLive.LocalTime.format(r["at"])}</td>
              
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
      
      <BoardLiveWeb.PaperPanel.panel
        :if={@tab == "paper" and @paper_summary != nil}
        summary={@paper_summary}
        sources={@paper_sources}
        triggers={@paper_triggers}
        sections={@paper_sections}
        entries={@paper_entries}
        open_entry={@paper_open}
      />
      <BoardLiveWeb.AgentsPanel.panel
        :if={@tab == "agents"}
        agents={@agents}
        answers={@agent_answers}
        busy={@agent_busy}
        open_report={@agent_open_report}
        report_body={@agent_report_body}
      /> <BoardLiveWeb.DocsPanel.panel :if={@tab == "docs"} />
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
  # Pre-put_pp_view matches (already in the archive, and fixtures built before
  # the field existed) must still render rather than KeyError.
  # "2h14m", "18m", "LIVE" -- a countdown is read at a glance, an ISO
  # timestamp is not, and how close a line is to kickoff changes what it means.
  defp format_countdown(nil), do: "-"
  defp format_countdown(s) when s < 0, do: "LIVE"
  defp format_countdown(s) when s < 3600, do: "#{div(s, 60)}m"
  defp format_countdown(s) when s < 86_400, do: "#{div(s, 3600)}h#{rem(div(s, 60), 60)}m"
  defp format_countdown(s), do: "#{div(s, 86_400)}d"

  defp fallback_side(m) do
    if m.fair_prob_over >= m.fair_prob_under, do: "Over", else: "Under"
  end

  defp fallback_prob(m), do: max(m.fair_prob_over, m.fair_prob_under)

  def top_recommendations(matches, n \\ 10) do
    matches
    |> Enum.group_by(&{&1.player, &1.market})
    |> Enum.map(fn {_key, group} ->
      # group is already newest-first: callers (DashboardLive) prepend each
      # new match, and Enum.group_by preserves relative order within a group.
      newest = hd(group)

      # THE PRIZEPICKS LINE'S OWN VIEW, not the book's. This used to take the
      # higher of fair_prob_over/under -- which answers a question about the
      # BOOK's line, and 45.5% of matches sit at a different number. See
      # BoardLive.Matcher.put_pp_view/5 for why a displaced line can be priced
      # as a lower bound without assuming any distribution.
      side = Map.get(newest, :pp_side) || fallback_side(newest)
      prob = Map.get(newest, :pp_prob_floor) || fallback_prob(newest)
      line_edge = Map.get(newest, :line_edge) || 0.0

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
        line_match: Map.get(newest, :line_match, true),
        line_edge: line_edge,
        flash: Map.get(newest, :pp_flash, false),
        base_line: Map.get(newest, :pp_base_line),
        secs_to_game: Map.get(newest, :secs_to_game),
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
    # RANKED BY THE SOFTER LINE FIRST, and this is the whole point of the
    # change. Sorting by `edge` alone buries the best opportunities: books at
    # 40 saying 52% while PrizePicks offers 20 yields edge = 0.02, which looks
    # negligible and is in fact close to a lock. `line_edge` is how much softer
    # the PrizePicks line is, relative to the book's, so it ranks that row
    # where it belongs. `edge` (the guaranteed floor above a coinflip) breaks
    # ties among equally-displaced lines.
    |> Enum.sort_by(&{&1.line_edge, &1.edge}, :desc)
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

  # Every full timestamp on this page goes through BoardLive.LocalTime:
  # America/Chicago, "2026-09-17 01:46". format_epoch/1 takes board.db's unix
  # epochs, format_epoch_dt/1 a DateTime (BoardLive.Lake.Compactor's :at).
  defp format_epoch(ts), do: BoardLive.LocalTime.format(ts)
  defp format_epoch_dt(dt), do: BoardLive.LocalTime.format(dt)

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

  attr :points, :list, required: true

  # Running withdrawn-minus-deposited, one point per deposit or withdrawal.
  # Server-rendered SVG -- no JS dependency -- with a zero line, a few
  # round-dollar gridlines, the final value labeled at the line's end, and a
  # per-transaction hover target (a transparent column carrying a <title>,
  # wider than the 2px line).
  defp cash_chart(assigns) do
    assigns = assign(assigns, :geo, cash_chart_geometry(assigns.points))

    ~H"""
    <p :if={@points == []} class="text-gray-400 italic text-sm">
      no deposits or withdrawals yet
    </p>

    <div :if={@points != []} class="overflow-x-auto">
      <svg
        viewBox={"0 0 #{@geo.w} #{@geo.h}"}
        class="w-full h-auto min-w-[560px]"
        role="img"
        aria-label={"Withdrawn minus deposited over #{length(@points)} transactions, ending at #{format_signed_cents(List.last(@points).cum_cents)}"}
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
              {format_iso(p.created_at)} {p.kind} {format_cents(p.amount_cents)} (net {format_signed_cents(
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
  def cash_chart_geometry(points) do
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

  defp format_dollars(cents) when cents < 0, do: "−$#{div(-cents, 100)}"
  defp format_dollars(cents), do: "$#{div(cents, 100)}"

  # "2026-09-15T21:01:07.415-04:00" (PrizePicks records Eastern) ->
  # "2026-09-15 20:01", converted to Chicago like every other time here.
  defp format_iso(s), do: BoardLive.LocalTime.format(s)

  defp format_date(nil), do: ""
  defp format_date(s), do: BoardLive.LocalTime.format(s, "%Y-%m-%d")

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
              -- ledger short by {format_cents(@gap["gap_cents"])}{cond do
                @rec["history_ends"] ->
                  "; PrizePicks' ledger has nothing from #{@rec["history_ends"]} back, so that is older deposits"

                @rec["deep_walk"] ->
                  " even after walking back 36 months"

                true ->
                  ""
              end}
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

  # THE THREE NARROWINGS, and the "showing everything" state is a real
  # button rather than the absence of one.
  #
  # Every row here defaults to its widest option, and the banner appears the
  # moment any of them does not. A filter left on from an hour ago looks
  # exactly like a quiet board -- fewer rows, fewer plays, nothing obviously
  # wrong -- so the tab has to say which it is without being asked. See
  # BoardLive.Recommendations.Filters.
  defp rec_filter_bar(assigns) do
    assigns = assign(assigns, :active, BoardLive.Recommendations.Filters.active?(assigns.filters))

    ~H"""
    <div class={[
      "border rounded p-3 mb-3 text-xs",
      if(@active, do: "border-amber-400 bg-amber-50", else: "border-gray-200 bg-gray-50")
    ]}>
      <form id="rec-filters" phx-change="set_rec_filters" class="flex flex-wrap items-end gap-4">
        <.filter_select
          name="to_game"
          label="To game"
          current={@filters.to_game}
          options={BoardLive.Recommendations.Filters.options(:to_game)}
        />
        <.filter_select
          name="legs"
          label="Legs"
          current={@filters.legs}
          options={BoardLive.Recommendations.Filters.options(:legs)}
        />
        <.filter_select
          name="correlation"
          label="Correlation"
          current={@filters.correlation}
          options={BoardLive.Recommendations.Filters.options(:correlation)}
        />
        <button
          :if={@active}
          type="button"
          phx-click="clear_rec_filters"
          class="px-2 py-1 rounded border border-amber-600 text-amber-800 bg-white"
        >
          reset
        </button>
      </form>
      
      <p :if={@active} class="mt-2 text-amber-800">
        Showing a NARROWED board: {BoardLive.Recommendations.Filters.describe(@filters)}. Plays
        outside this are hidden, and the phone push will send what you see here.
      </p>
      
      <p :if={!@active} class="mt-2 text-gray-400">
        No filters applied -- this is the whole board.
      </p>
    </div>
    """
  end

  attr :name, :string, required: true
  attr :label, :string, required: true
  attr :current, :any, required: true
  attr :options, :list, required: true

  defp filter_select(assigns) do
    assigns =
      assign(assigns, :value, BoardLive.Recommendations.Filters.value(assigns.current))

    ~H"""
    <label class="flex flex-col gap-1">
      <span class="text-gray-500 uppercase tracking-wide text-[10px]">{@label}</span>
      <select
        name={@name}
        class="border border-gray-300 rounded px-2 py-1 bg-white text-xs min-w-[8.5rem]"
      >
        <option :for={{value, label} <- @options} value={value} selected={value == @value}>
          {label}
        </option>
      </select>
    </label>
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
