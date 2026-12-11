defmodule BoardLive.MarketMap do
  @moduledoc """
  ParlayAPI market key -> PrizePicks stat_type string, for the markets
  actually observed live on the sports BoardLive.ParlaySupervisor streams --
  six as of 2026-09-29: baseball_mlb, americanfootball_nfl,
  americanfootball_ncaaf, basketball_nba, basketball_wnba (added 2026-09-19)
  and icehockey_nhl (added 2026-09-29).

  SPORT-BLIND BY CONSTRUCTION: one flat market_key -> stat_type map with no
  league dimension, because BoardLive.Matcher looks a row up by name_key and
  stat_type alone. That is safe only as long as no two STREAMED sports use the
  same feed key for different events, which is a property of @sports and not
  of this file -- see the CS2 note beside the hockey entries for the one
  collision already known to be waiting.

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
    # --- FOOTBALL ALIASES, added 2026-10-10. The feed spells several football
    # markets two ways, and this map knew only the long one: on the Control
    # tab's unmapped list that day, player_rush_yds (424k), player_pass_yds
    # (367k), player_rec_yds (316k) and player_reception_yds (766k) were all
    # being dropped while their long twins above matched. Every label behind
    # them in data/coverage_evidence.json (2026-10-09) is FULL-GAME --
    # "Rushing Yards", "Pass Yards", "Receiving Yards" -- and the short three
    # carry bovada and fanduel, consensus books the long spellings do not.
    #
    # player_pass_completions and player_kicking_points are new stats, not
    # aliases: 80 standard Pass Completions and 63 standard Kicking Points
    # rows across NFL and CFB matched nothing on 2026-10-10.
    #
    # TRANSCRIBED, NOT DERIVED: each key is one shared/feeds/parlayapi.py's
    # PARLAY_TO_ODDS_MARKET already normalises, to a canonical that BOTH
    # NFL_MAP and CFB_MAP in batch_pickem/league_markets.py accept. Both maps,
    # because this one has no league dimension and NFL and CFB share stat
    # names. That rule is what keeps three tempting neighbours OUT:
    #   * player_rush_attempts / player_pass_attempts (and the -ing forms) and
    #     player_rush_reception_yds -- NFL_MAP accepts them, CFB_MAP rejects
    #     them, and mapping them here would match CFB rows anyway. Needs a
    #     league dimension first.
    #   * player_pass_tds -- both maps accept "pass tds", but the RAW key is
    #     labelled "1Q Pass TDs" / "1H Pass TDs" on some books (league_markets
    #     records both), which would price a period line against full-game
    #     rows. player_passing_tds above is the safe spelling.
    #
    # AND THE TWO BIGGEST UNMAPPED KEYS ARE NOT OVERSIGHTS, noted here because
    # a reader checking the Control tab's list will see them at the top and
    # wonder. Both are excluded by the FIRST half of the rule above:
    #
    #   * player_anytime_touchdowns (968,867 seen) and player_anytime_td
    #     (197,322) -- the largest unmapped markets on the board, and neither
    #     is in PARLAY_TO_ODDS_MARKET at all. They are also yes/no markets
    #     with no line, so there is no over/under for a board row to be priced
    #     against; a stat_type here would match nothing and mean nothing.
    #   * player_passing_touchdowns (155,103) -- normalises to player_pass_tds,
    #     which both maps accept, so the both-maps rule would admit it. It is
    #     held out anyway because it is the SAME market as the raw
    #     player_pass_tds key excluded just above, and carries the same period
    #     labelling. Mapping one spelling and not the other would be worse
    #     than mapping neither.
    "player_rush_yds" => "Rush Yards",
    "player_pass_yds" => "Pass Yards",
    "player_rec_yds" => "Receiving Yards",
    "player_reception_yds" => "Receiving Yards",
    "player_pass_completions" => "Pass Completions",
    "player_kicking_points" => "Kicking Points",
    "player_points" => "Points",
    "player_rebounds" => "Rebounds",
    "player_assists" => "Assists",
    # --- HOCKEY, added 2026-09-29 alongside icehockey_nhl's subscription in
    # BoardLive.ParlaySupervisor. Without these four keys that subscription
    # reaches ZERO board rows: the socket connects, frames arrive, and
    # BoardLive.Matcher drops every one of them at the
    # `MarketMap.to_stat_type(quote_.market)` clause -- "connected, 0%
    # useful", which reads healthier in every aggregate than a sport that is
    # plainly down. `player_points` and `player_assists` above already carry
    # NHL by coincidence (hockey and basketball spell both stats the same),
    # which is why this is four entries and not six.
    #
    # NOT GUESSED, AND NOT TOKEN-MATCHED -- the failure mode this module's
    # moduledoc exists to warn about. These are transcribed from
    # batch_pickem/league_markets.py's NHL_MAP, which probed icehockey_nhl on
    # 2026-09-23 and corrected its own reasons on 2026-09-29, and which
    # carries exactly six ACCEPTED hockey mappings against ten explicit
    # rejections. The rejections are as load-bearing as the acceptances and
    # are deliberately NOT reproduced here: Power Play Points (83 rows on
    # tonight's board), Plus/Minus (54), Time On Ice (21), Hits (19),
    # Faceoffs Won (9), Goals Allowed (8) and Fantasy Score all have a
    # plausible-looking feed key and are rejected there for reasons this file
    # cannot re-derive -- no consensus book behind them, or a key that does
    # not normalise, or both. Read that file before adding any of them.
    #
    # ONE TRAP WORTH NAMING, because it is the reason this map's sport-
    # blindness is safe only by accident: league_markets.py records that
    # esports/CS2's own `player_shots_on_goal` is labelled "Headshots on Maps
    # 1+2". This map has no sport dimension, so if `esports_cs2` is ever added
    # to @sports, a CS2 headshot quote will match an NHL shots-on-goal board
    # row through this entry. Tonight that cannot happen -- CS2 is not
    # subscribed, and no non-NHL league on the board uses the stat_type string
    # "Shots On Goal" at all (measured: 340 NHL rows, 105 NHL1P, nothing
    # else). Adding CS2 means splitting this map by sport first.
    "player_shots_on_goal" => "Shots On Goal",
    "player_goals" => "Goals",
    "player_blocked_shots" => "Blocked Shots",
    "player_total_saves" => "Goalie Saves"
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
