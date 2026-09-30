defmodule BoardLive.ParlaySupervisor do
  @moduledoc """
  Supervises one BoardLive.ParlaySocket per sport.

  Deliberately a SMALL, fixed list -- not the ~40 sports the key's own
  MAX_STREAMS allows. This was the first time this app had ever opened a live
  connection on a freshly dedicated key; proving 4 sports worked correctly
  (right protocol, right reconnect behavior, no fighting the cap) before
  dialing anywhere near 40 was the same judgment call as landing
  ParlayProtocol tested-but-unwired the session before rather than rushing
  straight to a live socket. The original four mirrored run/stream.py's
  DEFAULT_SPORTS -- the set its own author had already chosen as a sane
  default before board-driven sport selection existed. THAT FILE NO LONGER
  EXISTS (the Python collector was retired 2026-09-14 and deleted), so this
  list is now the only place the streamed set is written down, and additions
  are judged against the board rather than against it.

  ADDING A SPORT IS NOT A ONE-LINE CHANGE, which this moduledoc claimed until
  2026-09-29 and the icehockey_nhl note on @sports below disproves in detail.
  The supervision shape is genuinely one line -- each sport is an independent,
  independently-reconnecting process. Making the sport SEEABLE takes two more
  edits outside this file, in BoardLive.MarketMap and BoardLive.Matcher's
  period guard, and skipping either yields a socket that connects and prices
  nothing or one that prices the wrong span of game. Check both before adding
  to @sports.
  """
  use Supervisor

  # basketball_wnba ADDED 2026-09-19, and not on a hunch -- batch_pickem's
  # report was recommending WNBA legs this app could not see at all, because
  # nothing here was streaming that sport. The board carried 512 bettable WNBA
  # rows at the time.
  #
  # batch_pickem/league_markets.py had a standing question against it: the
  # feed's own market listing labelled `player_points` for basketball_wnba as
  # "Both Teams to Score 68+ Points and Winner", which would make it a GAME
  # market wearing a player key -- the shape that produces confident
  # recommendations from data that does not mean what it says. That note asked
  # for a per-row check once WNBA rows existed. Done: the rows are ordinary
  # two-sided player lines (Alyssa Thomas, Points, 14.5, -116/-115), 80 of 80
  # passed _usable, and 62 matchable pairs came out. The listing sample had
  # landed on a parlay. See that file for the full record.
  #
  # icehockey_nhl ADDED 2026-09-29, and it is THREE changes in one commit
  # rather than the one-line change the moduledoc above promises -- because
  # subscribing a sport is only the first of the three things that have to be
  # true before a single row of it can be priced, and the other two were both
  # false for hockey:
  #
  #   1. this list (the socket opens at all),
  #   2. BoardLive.MarketMap (the feed's market keys mean something) -- it had
  #      NO hockey keys, so NHL would have connected, delivered frames, and
  #      matched zero rows: "connected, 0% useful", which every aggregate
  #      reads as healthy,
  #   3. BoardLive.Matcher's period_league? guard (the rows it reaches measure
  #      the same span of game the book is quoting) -- its regex was
  #      `\d(H|Q)$` and hockey numbers its periods with P, so NHL1P's 247 rows
  #      carry stat names byte-identical to full-game NHL and would have
  #      rematerialised the units bug commit 1f60930 fixed.
  #
  # WHY NOW: the NHL regular season is underway and MLB's ended 2026-09-27, so
  # this is a swap in what the fleet is pointed at more than an expansion of
  # it. The board carries 1,544 NHL full-game rows across 351 players and 19
  # games tonight; the feed carries icehockey_nhl (confirmed in /v1/sports).
  # What it cost to be missing, measured the same night: one live flash leg
  # (Kevin Lankinen, Goalie Saves 27.5 -> 21.5) produced no play at all,
  # because a flash leg needs a partner and PrizePicks requires 2+ legs, so
  # Shortlist.ranked_plays/1 returned 0 from a correctly-detected signal.
  #
  # WHAT THIS REACHES, stated honestly rather than as the headline row count:
  # @default_tiers in BoardLive.Matcher is `standard` only, and just 163 of
  # those 1,544 NHL rows are standard (1,208 are demon, 173 goblin). So the
  # default-tier reach is 163 rows, not 1,544 -- the larger number is what
  # becomes reachable when an operator widens the tier filter, not what
  # matches tonight.
  @sports ~w(baseball_mlb americanfootball_nfl americanfootball_ncaaf basketball_nba basketball_wnba icehockey_nhl)

  def sports, do: @sports

  def start_link(_opts), do: Supervisor.start_link(__MODULE__, :ok, name: __MODULE__)

  @impl true
  def init(:ok) do
    children = Enum.map(@sports, &BoardLive.ParlaySocket.child_spec/1)

    # RESTART INTENSITY SCALES WITH @sports, because these children are NOT
    # independent. They all dial the same host with the same key, so an
    # upstream problem does not fail one of them, it fails ALL of them inside
    # the same second.
    #
    # The default (3 restarts in 5 seconds) assumes uncorrelated failures and
    # is therefore guaranteed to be exceeded here by any shared outage: 4
    # sports crashing together is already 4 restarts. That is not theory --
    # on 2026-09-15 ParlayAPI returned HTTP 530 to every sport at once, this
    # supervisor gave up, and the escalation reached BoardLive.Supervisor,
    # which shut the entire application down. The socket bug that started it
    # is fixed, but "one upstream hiccup can kill the app" was the deeper
    # fault and would outlive that one bad message shape.
    #
    # Per sport rather than a flat number so that extending @sports -- which
    # the moduledoc above correctly calls a one-line change -- cannot silently
    # make the whole app more fragile. At 40 sports a flat 3 would be hopeless.
    Supervisor.init(children,
      strategy: :one_for_one,
      max_restarts: length(@sports) * 3,
      max_seconds: 60
    )
  end

  @doc """
  Turn one sport's live connection off -- for the control panel. Plain
  Supervisor.terminate_child/2 works here even though this isn't a
  DynamicSupervisor: the child spec was registered at init (fixed list,
  see @sports), and terminate_child stops that specific child while the
  supervisor keeps remembering its spec, ready for start_sport/1 to bring
  it back. Idempotent: terminating an already-stopped child is a no-op
  {:error, :not_found} that this treats as success.
  """
  def stop_sport(sport) when sport in @sports do
    case Supervisor.terminate_child(__MODULE__, {BoardLive.ParlaySocket, sport}) do
      :ok -> :ok
      {:error, :not_found} -> :ok
    end
  catch
    :exit, _ -> :ok
  end

  @doc "Turn a stopped sport's connection back on."
  def start_sport(sport) when sport in @sports do
    case Supervisor.restart_child(__MODULE__, {BoardLive.ParlaySocket, sport}) do
      {:ok, _pid} -> :ok
      {:error, :running} -> :ok
      other -> other
    end
  catch
    :exit, _ -> :ok
  end

  @doc """
  true if the sport's connection is currently on (whether or not connected
  yet). false, not a crash, when the supervisor itself isn't running at all
  -- config :board_live, :start_parlay_stream, false (config/test.exs), or a
  machine with no PARLAY_API_KEY.
  """
  def running?(sport) do
    __MODULE__
    |> Supervisor.which_children()
    |> Enum.any?(fn {id, pid, _type, _mods} ->
      id == {BoardLive.ParlaySocket, sport} and is_pid(pid)
    end)
  catch
    :exit, _ -> false
  end
end
