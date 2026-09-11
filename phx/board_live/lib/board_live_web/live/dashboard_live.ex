defmodule BoardLiveWeb.DashboardLive do
  @moduledoc """
  The tabbed live dashboard from the design: Live Board / Matched Props /
  Performance / Coverage. Only "Live Board" is wired to real data right now
  (the ticker stub) -- the rest are stubs so the tab shell exists to build
  into as each stage of the migration lands.
  """
  use BoardLiveWeb, :live_view

  @max_rows 25

  @impl true
  def mount(_params, _session, socket) do
    if connected?(socket), do: Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Ticker.topic())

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
        Phase 1 scaffold -- the rows below come from an in-process fake ticker,
        not ParlayAPI or PrizePicks yet. Proves the GenServer -> PubSub -> LiveView
        wire before any real feed is plugged in.
      </p>

      <div class="flex gap-1 border-b mb-4">
        <.tab_button tab="live" current={@tab} label={"Live Board (#{@tick_count})"} />
        <.tab_button tab="matched" current={@tab} label="Matched Props" />
        <.tab_button tab="performance" current={@tab} label="Performance" />
        <.tab_button tab="coverage" current={@tab} label="Coverage" />
      </div>

      <div :if={@tab == "live"}>
        <table class="w-full text-sm">
          <thead>
            <tr class="text-left border-b">
              <th class="py-1 pr-3">Player</th>
              <th class="py-1 pr-3">Market</th>
              <th class="py-1 pr-3">Line</th>
              <th class="py-1 pr-3">Book</th>
              <th class="py-1 pr-3">At</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={r <- @rows} class="border-b border-gray-100">
              <td class="py-1 pr-3">{r.player}</td>
              <td class="py-1 pr-3">{r.market}</td>
              <td class="py-1 pr-3">{r.line}</td>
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
      <div :if={@tab == "performance"} class="text-gray-400 italic">
        Stub -- mirrors pickem_ui's Performance tab once account/settlement
        data has a path into this app.
      </div>
      <div :if={@tab == "coverage"} class="text-gray-400 italic">
        Stub -- coverage_audit stays a Python job (it patches this repo's own
        source and commits); this tab would just display its latest results.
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
        if(@tab == @current, do: "border-blue-600 font-medium", else: "border-transparent text-gray-500")
      ]}
    >
      {@label}
    </button>
    """
  end
end
