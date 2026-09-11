defmodule BoardLive.Ticker do
  @moduledoc """
  STUB for the real ParlayAPI GenServer (phase 3 of the migration).

  Produces one fake quote per second so the PubSub -> LiveView pipeline can be
  proven end to end before any real websocket is wired in. Nothing here reads
  a network socket; `BoardLive.PubSub` topic "board:ticks" is the only contract
  the real producer will need to keep.

  The fake data is deliberately realistic per market, not just random: an
  earlier version paired any player with any market and drew one uniform
  0-40 line for all of them, so "A. Judge passing_yards 38.5" and "S. Ohtani
  hits 38.5" were both things it could show. A stub whose output is
  obviously nonsense is worse than no demo data at all -- it's the fake-data
  equivalent of the "stale price is worse than no price" rule in
  prediction/pickem_extension/relay.js. Each player is now pinned to their
  own sport's markets, and each market draws from a range shaped like a real
  prop line, rounded to the nearest half-point the way books actually quote.
  """
  use GenServer

  @topic "board:ticks"
  def topic, do: @topic

  # player -> the markets that player could plausibly have a prop for.
  @player_markets %{
    "A. Judge" => ["hits", "total_bases", "runs"],
    "S. Ohtani" => ["hits", "total_bases", "strikeouts"],
    "J. Allen" => ["passing_yards", "passing_tds", "rushing_yards"],
    "N. Jokic" => ["points", "rebounds", "assists"],
    "C. McCaffrey" => ["rushing_yards", "receptions", "receiving_yards"]
  }

  # market -> {min, max} for a line that looks like a real prop, not a
  # uniform draw across a range no market actually uses.
  @market_ranges %{
    "hits" => {0.5, 2.5},
    "total_bases" => {1.5, 3.5},
    "runs" => {0.5, 1.5},
    "strikeouts" => {4.5, 8.5},
    "passing_yards" => {175.5, 325.5},
    "passing_tds" => {0.5, 2.5},
    "rushing_yards" => {40.5, 95.5},
    "points" => {15.5, 32.5},
    "rebounds" => {5.5, 12.5},
    "assists" => {4.5, 10.5},
    "receptions" => {3.5, 8.5},
    "receiving_yards" => {35.5, 85.5}
  }

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{n: 0}, name: __MODULE__)

  @impl true
  def init(state) do
    schedule()
    {:ok, state}
  end

  @impl true
  def handle_info(:tick, %{n: n} = state) do
    quote_ = random_quote(n)
    Phoenix.PubSub.broadcast(BoardLive.PubSub, @topic, {:tick, quote_})
    schedule()
    {:noreply, %{state | n: n + 1}}
  end

  @doc false
  # Exposed (not private) so the test suite can assert player/market/line
  # stay consistent across many draws without depending on random luck to
  # eventually hit every combination.
  def random_quote(id) do
    player = Enum.random(Map.keys(@player_markets))
    market = Enum.random(Map.fetch!(@player_markets, player))

    %{
      id: id,
      player: player,
      market: market,
      line: random_line(market),
      book: Enum.random(["draftkings", "fanduel", "parlayapi_consensus"]),
      at: DateTime.utc_now()
    }
  end

  defp random_line(market) do
    {lo, hi} = Map.fetch!(@market_ranges, market)
    raw = lo + :rand.uniform() * (hi - lo)
    # Round to the nearest 0.5 -- real prop lines don't quote to a full
    # decimal place, and a line landing on an exact integer usually means a
    # push exists, which the fake data has no business implying.
    (Float.round(raw * 2) / 2) |> ensure_half_point()
  end

  # Float.round(x * 2) / 2 can still land on a whole number (e.g. 6.0) when
  # the rounded doubled value is even; nudge it up half a point so every
  # line stays a genuine half-point like real books quote.
  defp ensure_half_point(v) when v == trunc(v), do: v + 0.5
  defp ensure_half_point(v), do: v

  defp schedule, do: Process.send_after(self(), :tick, 1_000)
end
