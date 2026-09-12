defmodule BoardLive.Ticker do
  @moduledoc """
  Pure synthetic quote generator. Originally the phase-1 stub standing in for
  the real ParlayAPI GenServer (phase 2 -- still not connected, see
  BoardLive.Replay's moduledoc for why); now BoardLive.Replay's own fallback
  for a machine with no captured event log yet, via random_quote/1.

  Nothing here reads a network socket; `BoardLive.PubSub` topic "board:ticks"
  is the only contract the real producer will need to keep.

  The fake data is deliberately realistic per market, not just random: an
  earlier version paired any player with any market and drew one uniform
  0-40 line for all of them, so "A. Judge passing_yards 38.5" and "S. Ohtani
  hits 38.5" were both things it could show. A stub whose output is
  obviously nonsense is worse than no demo data at all -- it's the fake-data
  equivalent of the "stale price is worse than no price" rule in
  prediction/pickem_extension/relay.js. Each player is now pinned to their
  own sport's markets, and each market draws from a range shaped like a real
  prop line, rounded to the nearest half-point the way books actually quote.

  Also carries over_american/under_american odds now, not just a line --
  the design's board box means an actual quote (price both ways), and the
  first version of this stub only had the number, not the price attached to
  it. Same field names shared/quotes.py's BookLine uses downstream.

  Not a GenServer -- it was one, back when it was the thing started in the
  supervision tree and ticking on its own timer. Now BoardLive.Replay is the
  process; this is just the pure fallback data it calls, so the GenServer
  scaffolding (start_link/init/handle_info/schedule) was dead code left over
  from before that split, and got removed rather than kept "in case" --
  unused code claiming to be live infrastructure is the same species of
  confusing as the phase-numbering and nonsensical-line bugs fixed earlier.
  """

  # player -> the markets that player could plausibly have a prop for.
  @player_markets %{
    "A. Judge" => ["hits", "total_bases", "runs"],
    "S. Ohtani" => ["hits", "total_bases", "strikeouts"],
    "J. Allen" => ["passing_yards", "passing_tds", "rushing_yards"],
    "N. Jokic" => ["points", "rebounds", "assists"],
    "C. McCaffrey" => ["rushing_yards", "receptions", "receiving_yards"]
  }

  # player -> one of the 4 real streamed sports (no americanfootball_ncaaf
  # representative here; a minor, accepted gap in a last-resort fallback)
  # so a quote from this fallback can still be filtered "by stream"
  # (BoardLive.ParlaySupervisor.enabled?/1, DashboardLive's stream filter)
  # the same way a real quote can.
  @player_sport %{
    "A. Judge" => "baseball_mlb",
    "S. Ohtani" => "baseball_mlb",
    "J. Allen" => "americanfootball_nfl",
    "N. Jokic" => "basketball_nba",
    "C. McCaffrey" => "americanfootball_nfl"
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

  @doc false
  # Exposed (not private) so the test suite can assert player/market/line
  # stay consistent across many draws without depending on random luck to
  # eventually hit every combination.
  def random_quote(id) do
    player = Enum.random(Map.keys(@player_markets))
    market = Enum.random(Map.fetch!(@player_markets, player))

    {over_american, under_american} = random_odds()

    %{
      id: id,
      player: player,
      sport: Map.fetch!(@player_sport, player),
      market: market,
      line: random_line(market),
      # Same field names the real pipeline uses (shared/quotes.py's BookLine,
      # pickem_ui.py's _live_on_row) -- so when the real GenServer replaces
      # this stub, the LiveView template doesn't need to change at all.
      over_american: over_american,
      under_american: under_american,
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

  # Both sides vig'd, like a real player prop almost always is -- plus-money
  # on both sides of a two-way market would mean the book is giving away
  # free EV, which is not a thing that happens. -140..-100 keeps every draw
  # a legal American price (nothing in the dead (-100, 100) zone) without
  # wandering into unrealistically long odds for a coinflip-ish prop.
  defp random_odds, do: {Enum.random(-140..-100), Enum.random(-140..-100)}
end
