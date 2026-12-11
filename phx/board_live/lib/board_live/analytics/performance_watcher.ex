defmodule BoardLive.Performance.Watcher do
  @moduledoc """
  Makes the Performance tab streaming for EVERY writer of the account
  tables, not just this VM.

  BoardLive.Relay.Store already broadcasts the instant it records a
  transaction. But the same tables are also written by processes this VM
  cannot hear: the daily reconciliation (`pp_account --daily`, which is
  exactly the thing that corrects a wrong row) and any manual
  `pp_account` poll. Without this, a correction the check made would sit
  invisible on an open tab until someone reloaded it -- the one update a
  viewer most needs to see.

  So: once a second, read BoardLive.Performance.fingerprint/0 (four tiny
  aggregate queries) and broadcast `:performance_updated` on
  BoardLive.Performance.topic/0 when it differs from the last one. Nothing
  is broadcast on the first read -- that is the baseline, not a change.

  Polling, not a SQLite update hook: a hook only sees writes made through
  its own connection, and every writer that matters here is another
  process.
  """
  use GenServer

  alias BoardLive.Performance

  @interval_ms 1_000

  def start_link(opts \\ []) do
    GenServer.start_link(__MODULE__, opts, name: Keyword.get(opts, :name, __MODULE__))
  end

  @impl true
  def init(opts) do
    interval = Keyword.get(opts, :interval_ms, @interval_ms)
    send(self(), :poll)
    {:ok, %{interval: interval, last: :unset}}
  end

  @impl true
  def handle_info(:poll, state) do
    Process.send_after(self(), :poll, state.interval)
    fp = Performance.fingerprint()

    if state.last != :unset and fp != state.last do
      Phoenix.PubSub.broadcast(BoardLive.PubSub, Performance.topic(), :performance_updated)
    end

    {:noreply, %{state | last: fp}}
  end
end
