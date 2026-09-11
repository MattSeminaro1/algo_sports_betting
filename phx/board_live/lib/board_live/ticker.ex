defmodule BoardLive.Ticker do
  @moduledoc """
  STUB for the real ParlayAPI GenServer (phase 3 of the migration).

  Produces one fake quote per second so the PubSub -> LiveView pipeline can be
  proven end to end before any real websocket is wired in. Nothing here reads
  a network socket; `BoardLive.PubSub` topic "board:ticks" is the only contract
  the real producer will need to keep.
  """
  use GenServer

  @topic "board:ticks"
  def topic, do: @topic

  @players ["A. Judge", "S. Ohtani", "J. Allen", "N. Jokic", "C. McCaffrey"]
  @markets ["points", "hits", "passing_yards", "rebounds", "receptions"]

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{n: 0}, name: __MODULE__)

  @impl true
  def init(state) do
    schedule()
    {:ok, state}
  end

  @impl true
  def handle_info(:tick, %{n: n} = state) do
    quote_ = %{
      id: n,
      player: Enum.random(@players),
      market: Enum.random(@markets),
      line: (:rand.uniform(400) / 10.0) |> Float.round(1),
      book: Enum.random(["draftkings", "fanduel", "parlayapi_consensus"]),
      at: DateTime.utc_now()
    }

    Phoenix.PubSub.broadcast(BoardLive.PubSub, @topic, {:tick, quote_})
    schedule()
    {:noreply, %{state | n: n + 1}}
  end

  defp schedule, do: Process.send_after(self(), :tick, 1_000)
end
