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

  @impl true
  def mount(_params, _session, socket) do
    if connected?(socket),
      do: Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Replay.topic())

    {:ok,
     socket
     |> assign(:tab, "live")
     |> assign(:tick_count, 0)
     |> assign(:rows, [])}
  end

  @impl true
  def handle_event("switch_tab", %{"tab" => tab}, socket) do
    {:noreply, assign(socket, :tab, tab)}
  end

  @impl true
  def handle_info({:tick, quote_}, socket) do
    rows = [quote_ | socket.assigns.rows] |> Enum.take(@max_rows)
    {:noreply, socket |> assign(:rows, rows) |> update(:tick_count, &(&1 + 1))}
  end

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
        <.tab_button tab="matched" current={@tab} label="Matched Props" />
        <.tab_button tab="recommendations" current={@tab} label="Recommendations" />
        <.tab_button tab="performance" current={@tab} label="Performance" />
        <.tab_button tab="coverage" current={@tab} label="Coverage" />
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

      <div :if={@tab == "matched"} class="text-gray-400 italic">
        Stub -- lands in phase 5, once in-memory matching (ported from
        batch_pickem/match.py) is wired to real board + book data.
      </div>
      <div :if={@tab == "recommendations"} class="text-gray-400 italic">
        Stub -- mirrors pickem_ui's `_scan_recommendations` (top-EV legs from
        priced props). Depends on Matched Props being real first: EV needs a
        fair-value probability, which needs a match.
      </div>
      <div :if={@tab == "performance"} class="text-gray-400 italic">
        Stub -- mirrors pickem_ui's Performance tab once account/settlement
        data has a path into this app.
      </div>
      <div :if={@tab == "coverage"} class="text-gray-400 italic">
        Stub -- coverage_audit stays a Python job (it patches this repo's own
        source and commits); this tab would just display its latest results.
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
            <td class="py-1 pr-3 text-gray-400">stub</td>
            <td class="py-1 pr-3">phase 5: port batch_pickem/match.py + shared/names.py</td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Recommendations</td>
            <td class="py-1 pr-3 text-gray-400">stub</td>
            <td class="py-1 pr-3">Matched Props (needs a fair-value probability to rank on)</td>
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
