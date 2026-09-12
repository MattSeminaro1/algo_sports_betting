defmodule BoardLiveWeb.DashboardLive do
  @moduledoc """
  The tabbed live dashboard from the design: Live Board / Matched Props /
  Recommendations / Performance / Coverage / Docs. "Live Board" is wired to
  BoardLive.ParlaySocket's real live quotes plus BoardLive.Replay's captured
  data as a baseline -- the rest are stubs so the tab shell exists to build
  into as each stage of the migration lands. "Docs" is the other exception:
  it's real content today, since it doesn't depend on any upstream feed --
  keep it updated as each phase above actually ships.
  """
  use BoardLiveWeb, :live_view

  @max_rows 25

  @poll_interval_ms 1_000

  @impl true
  def mount(_params, _session, socket) do
    if connected?(socket) do
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Replay.topic())
      Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Matcher.topic())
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
     |> assign(:control_poll, %{at_ms: now_ms(), seen: 0, matched: 0})
     |> assign_history(%{})}
  end

  @impl true
  def handle_event("switch_tab", %{"tab" => tab}, socket) do
    {:noreply, assign(socket, :tab, tab)}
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
    {:noreply, assign_history(socket, params)}
  end

  # Re-reads available_dates/0 every query (not just at mount): the archive
  # gains a new date= partition at UTC midnight while a viewer could easily
  # still be connected from the day before, and a query tab that can never
  # see today without a page reload defeats the point of it being live.
  defp assign_history(socket, params) do
    dates = BoardLive.History.available_dates()
    prior_date = socket.assigns[:history_date]
    date = blank_to_nil(params["date"]) || prior_date || List.first(dates)
    player = Map.get(params, "player", socket.assigns[:history_player] || "")
    market = Map.get(params, "market", socket.assigns[:history_market] || "")
    tier = Map.get(params, "tier", socket.assigns[:history_tier] || "")

    rows =
      if date do
        BoardLive.History.query(date,
          player: player,
          market: blank_to_nil(market),
          tier: blank_to_nil(tier)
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
      |> assign(:control_poll, %{
        at_ms: now,
        seen: matcher_stats.seen,
        matched: matcher_stats.matched
      })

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
        (BoardLive.ParlaySocket, 4 sports) interleaved with BoardLive.Replay's
        captured-data ticks as a baseline so the board never goes empty
        during a reconnect backoff. See the Docs tab for details.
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
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">Line</th>
              <th class="py-1 pr-3">Odds (O/U)</th>
              <th class="py-1 pr-3">Book</th>
              <th class="py-1 pr-3">At</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={r <- @rows} class="border-b border-gray-100">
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
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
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
            <tr :for={m <- @matches} class="border-b border-gray-100">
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
            <tr :for={r <- top_recommendations(@matches)} class="border-b border-gray-100">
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
        <p :if={@matches == []} class="text-gray-400 italic">
          no matches yet -- Recommendations ranks Matched Props, nothing to rank
          until that tab has rows.
        </p>
      </div>
      <div :if={@tab == "performance"} class="text-gray-400 italic">
        Stub -- mirrors pickem_ui's Performance tab once account/settlement
        data has a path into this app.
      </div>
      <div :if={@tab == "coverage"} class="text-gray-400 italic">
        Stub -- coverage_audit stays a Python job (it patches this repo's own
        source and commits); this tab would just display its latest results.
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
          This doesn't touch BoardLive.ParlaySocket or BoardLive.Replay at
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
            />
            {tier}
          </label>
        </div>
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
        </form>

        <p :if={@history_dates == []} class="text-gray-400 italic">
          no archive yet -- BoardLive.Archive writes the first row the moment
          a real match happens.
        </p>
        <table :if={@history_dates != []} class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">At</th>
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
              BoardLive.ParlaySocket streams 4 sports over a real websocket;
              BoardLive.Replay's captured-data ticks fill in as a baseline
              (and full fallback if the socket has no key). See below.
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
            <td class="py-1 pr-3 text-gray-400">stub</td>
            <td class="py-1 pr-3">a path for account/settlement data (pp_account.py stays Python)</td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Coverage</td>
            <td class="py-1 pr-3 text-gray-400">stub</td>
            <td class="py-1 pr-3">
              read-only view of coverage_audit's output; the job itself stays Python
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Control</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              Tick/match rate (1s poll window) and per-sport on/off, backed by
              BoardLive.ParlaySupervisor's stop_sport/1 and start_sport/1. See below.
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
        live ParlayAPI collector. <code>BoardLive.Replay</code>
        stays wired
        in too, both broadcasting to the same topic: real-time when the
        socket's up, real-but-slightly-older when it's mid-reconnect, so the
        board never goes blank during a backoff window.
      </p>

      <h2 class="text-lg font-semibold">Matching: real join, real math, narrower coverage</h2>
      <p>
        BoardLive.Board reads <code>data/board_latest.jsonl</code>
        -- the same file both the scheduled headed-Chrome scrape and the
        (still Python-only) browser extension relay write to. Read-only,
        same principle as Replay: this app doesn't scrape or drive a
        browser, it reads what Python's board capture already wrote down.
        Not yet built: a direct websocket receiver for the extension relay
        itself. That would mean editing <code>prediction/pickem_extension/relay.js</code>
        to either redirect away from <code>pickem_bridge.py</code>
        or fan out to both -- and that file also captures the live bet slip
        and account data <code>pickem_ui.py</code>'s
        betting overlay depends on. Touching it is a decision for whoever
        relies on that capture path, not something to default into. Reading
        the file it already writes gets real board data without that risk.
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
        <strong>Fixed, found from real use:</strong>
        stopping a sport used to only stop its ParlaySocket -- BoardLive.Replay
        (the captured-data baseline) kept cycling that sport's cached quotes
        through regardless, unaware the control panel had turned it off.
        Reported live: every sport stopped, NBA and MLB kept appearing anyway.
        Fixed by tagging every quote with its sport and having Replay check
        <code>BoardLive.ParlaySupervisor.enabled?/1</code>
        before broadcasting a
        replayed row -- true for every sport when there's no live-stream
        supervisor running at all (nothing to defer to, so the fallback stays
        a real fallback), otherwise deferring to that sport's actual on/off
        state. Stopping a sport now genuinely silences it, live and replayed.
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
        rather than a new format to learn. Deliberately minimal: no
        rotation beyond the daily directory, no compaction, a plain
        File.write per match rather than a buffered handle -- extend it
        when a real consumer (a backtest, a Python job) needs more, not
        speculatively.
      </p>
      <p>
        The History tab is BoardLive.Archive's read side -- a plain module,
        no GenServer, no cache: it opens the day's matched.jsonl on demand,
        filters (player substring, market/tier exact), and returns up to 200
        rows newest-first. Bounded the same way BoardLive.Replay and
        BoardLive.Board are (@max_lines_scanned) -- one day's archive already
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

      <h2 class="text-lg font-semibold">What stays Python, on purpose</h2>
      <ul class="list-disc pl-5">
        <li>
          The scheduled PrizePicks board scrape and <code>pp_account.py</code> --
          both go through a headed, DataDome-fingerprinted Chrome profile, which
          the Elixir ecosystem has no equivalent for. The extension relay
          sidesteps DataDome entirely (it isn't automation, it rides your real
          session) but only captures while a tab is open.
        </li>
        <li>
          <code>coverage_audit.py</code> isn't a data pipeline stage at all -- it
          patches this repo's own Python mapping config, gates the change on
          the Python test suite, commits, and pushes. There's nothing to move.
        </li>
        <li>Historical backtesting and ML, as originally planned.</li>
      </ul>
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
end
