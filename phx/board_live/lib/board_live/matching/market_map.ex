defmodule BoardLive.MarketMap do
  @moduledoc """
  ParlayAPI market key -> PrizePicks stat_type string, for the markets
  actually observed live on the 4 streamed sports (baseball_mlb,
  americanfootball_nfl, americanfootball_ncaaf, basketball_nba).

  THIS IS A DELIBERATE SUBSET, NOT A PORT OF batch_pickem/league_markets.py.
  That module is a large, hand-curated table across every league and market
  PrizePicks and the books both carry -- and per run/coverage_audit.py's own
  docstring, getting it right is a JUDGMENT call an LLM makes, not a
  mechanical one ("Player Touchdowns" -> an alternate-lines market scored a
  perfect token-overlap match and was still wrong). Reproducing that whole
  system tonight would mean either re-deriving judgment calls blind or
  re-running that same audit process in Elixir -- neither is a reasonable
  scope for proving matching works end to end. This covers the markets this
  app has actually seen live, verified against real stat_type strings pulled
  from data/board_latest.jsonl, so BoardLive.Matcher has real (if narrower)
  coverage rather than none.

  KNOWN LIMITATION: player_strikeouts is ambiguous -- MLB has both "Pitcher
  Strikeouts" and "Hitter Strikeouts" as distinct PrizePicks markets, and
  ParlayAPI's raw row doesn't say which role the player has. Every live
  sample observed while this was written was a pitcher, so it maps there;
  a real hitter strikeout prop will simply fail to match rather than match
  wrong (BoardLive.Board looks up by stat_type string, so a wrong guess here
  finds nothing, not something incorrect).
  """

  @map %{
    "player_home_runs" => "Home Runs",
    "player_outs" => "Pitching Outs",
    "player_strikeouts" => "Pitcher Strikeouts",
    "player_total_bases" => "Total Bases",
    "player_hits" => "Hits",
    "player_rbis" => "RBIs",
    "player_runs" => "Runs",
    "player_passing_yards" => "Pass Yards",
    "player_passing_tds" => "Pass TDs",
    "player_rushing_yards" => "Rush Yards",
    "player_receptions" => "Receptions",
    "player_receiving_yards" => "Receiving Yards",
    "player_interceptions" => "INT",
    "player_longest_reception" => "Longest Reception",
    "player_points" => "Points",
    "player_rebounds" => "Rebounds",
    "player_assists" => "Assists"
  }

  @doc "The PrizePicks stat_type string for a ParlayAPI market key, or nil."
  def to_stat_type(market_key), do: Map.get(@map, market_key)

  @doc false
  def known_markets, do: Map.keys(@map)

  @doc """
  The full ParlayAPI market key -> PrizePicks stat_type map, for display
  (the Coverage tab shows this live rather than a hand-copied static list,
  so it can never drift from what BoardLive.Matcher actually uses).
  """
  def known_markets_map, do: @map
end
