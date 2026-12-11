defmodule BoardLive.MarketMapTest do
  use ExUnit.Case, async: true
  alias BoardLive.MarketMap

  test "maps observed live markets to their real PrizePicks stat_type string" do
    assert MarketMap.to_stat_type("player_home_runs") == "Home Runs"
    assert MarketMap.to_stat_type("player_receptions") == "Receptions"
    assert MarketMap.to_stat_type("player_points") == "Points"
  end

  test "an unmapped market returns nil rather than guessing" do
    assert MarketMap.to_stat_type("player_total") == nil
    assert MarketMap.to_stat_type("some_market_never_seen") == nil
  end

  # Added 2026-09-29 with icehockey_nhl's subscription. Without these four,
  # that subscription reaches ZERO board rows -- the socket connects, frames
  # arrive, and BoardLive.Matcher drops every one at the to_stat_type/1 clause.
  # The stat_type strings are the real ones on the PrizePicks board, not
  # plausible spellings: "Shots On Goal" (340 NHL rows on 2026-09-29), "Goals"
  # (256), "Blocked Shots" (59), "Goalie Saves" (56).
  test "the six hockey markets resolve to the board's own stat_type strings" do
    assert MarketMap.to_stat_type("player_shots_on_goal") == "Shots On Goal"
    assert MarketMap.to_stat_type("player_goals") == "Goals"
    assert MarketMap.to_stat_type("player_blocked_shots") == "Blocked Shots"
    assert MarketMap.to_stat_type("player_total_saves") == "Goalie Saves"
    # Hockey and basketball spell these two the same, so NHL rode in on the
    # existing entries. Asserted anyway: deleting either for a basketball
    # reason would silently cost NHL 622 rows.
    assert MarketMap.to_stat_type("player_points") == "Points"
    assert MarketMap.to_stat_type("player_assists") == "Assists"
  end

  # THE REJECTIONS ARE AS LOAD-BEARING AS THE ACCEPTANCES, and this pins them
  # by name the way batch_pickem's own tests pin its three traps. Every key
  # here has a real icehockey_nhl market behind it and is rejected in
  # league_markets.py's NHL_MAP for a reason this file cannot re-derive -- no
  # consensus book, or a key that does not normalise, or both. A future commit
  # that "completes" the hockey map by pattern-matching names fails here.
  test "hockey markets league_markets.py explicitly rejected stay unmapped" do
    for key <- ~w(player_powerplay_points player_power_play_points player_plus_minus
                  player_goals_allowed player_time_on_ice player_faceoffs_won) do
      assert MarketMap.to_stat_type(key) == nil,
             "#{key} is rejected in batch_pickem/league_markets.py's NHL_MAP -- " <>
               "read the reason there before mapping it here"
    end
  end

  # Added 2026-10-10. The short spellings are the SAME full-game markets as the
  # long ones already mapped (labels "Rushing Yards" / "Pass Yards" /
  # "Receiving Yards" in coverage_evidence.json), so both must land on one
  # stat_type -- a split here would match one book and not the other.
  test "football short-spelling aliases land on the same stat as the long ones" do
    assert MarketMap.to_stat_type("player_rush_yds") == MarketMap.to_stat_type("player_rushing_yards")
    assert MarketMap.to_stat_type("player_pass_yds") == MarketMap.to_stat_type("player_passing_yards")
    assert MarketMap.to_stat_type("player_rec_yds") == "Receiving Yards"
    assert MarketMap.to_stat_type("player_reception_yds") == "Receiving Yards"
    assert MarketMap.to_stat_type("player_pass_completions") == "Pass Completions"
    assert MarketMap.to_stat_type("player_kicking_points") == "Kicking Points"
  end

  # The map has no league dimension, so a key is only safe if NFL_MAP AND
  # CFB_MAP both accept its stat. These are NFL-accepted, CFB-rejected
  # (attempts, rush+rec), or period-labelled on some books (player_pass_tds:
  # "1Q Pass TDs"). Mapping any of them prices rows it must not.
  test "football keys that need a league or period dimension stay unmapped" do
    for key <- ~w(player_rush_attempts player_rushing_attempts player_pass_attempts
                  player_passing_attempts player_rush_reception_yds player_pass_tds) do
      assert MarketMap.to_stat_type(key) == nil,
             "#{key} is unsafe in a sport-blind map -- see the alias note in market_map.ex"
    end
  end

  # player_hits is the sharpest one: icehockey_nhl's own feed key for a body
  # check, which normalize_market sends to BASEBALL's `batter_hits` because it
  # is sport-blind. It would be the right event under a canonical name and
  # would actually match rows -- it fails on the books alone (prizepicks and
  # underdog, 0 of 11 consensus, both circular). MLB's "Hits" is what this map
  # means by player_hits, and NHL's 19 "Hits" rows must not reach it.
  test "player_hits stays MLB's, not hockey's body checks" do
    assert MarketMap.to_stat_type("player_hits") == "Hits"
  end

  test "known_markets_map/0 is the real map the Coverage tab renders, not a copy" do
    map = MarketMap.known_markets_map()
    assert map["player_home_runs"] == "Home Runs"
    # Same source both callers read from -- to_stat_type/1 is just Map.get
    # against this map, so the two can never disagree.
    for {market_key, stat_type} <- map do
      assert MarketMap.to_stat_type(market_key) == stat_type
    end
  end
end
