defmodule BoardLive.Board do
  @moduledoc """
  Holds the current PrizePicks board in memory, indexed by BoardLive.Names'
  name_key for BoardLive.Matcher to look up against live quotes.

  TWO SOURCES NOW, PREFERRED IN ORDER:

  1. data/board.db's `board` table (shared/boardstore.py), when it has
     any rows. This is the SAME table batch_pickem/scrape.py's own
     upsert(rows, source: "scrape") writes into AND the one
     prediction/pickem_bridge.py's live extension capture writes into
     (upsert(rows, source: "live")) -- one row per PrizePicks
     projection_id, live rows naturally overwriting scraped ones since
     they're written later. Reading this instead of the plain scrape file
     costs nothing (same scheduled scrape already keeps it populated) and
     gains real intraday freshness whenever the extension has been open,
     entirely for free: no BoardLive.Relay work needed, since Python's
     bridge is already the one keeping it current today.
  2. data/board_latest.jsonl, written solely by the scheduled scrape,
     as a fallback for whenever board.db doesn't exist yet or a read
     against it fails for any reason (matching BoardLive.Sqlite's own
     "never raise, return no rows" contract) -- this is the only source
     that existed before board.db reading was added here, so it's the
     safety net, not a second live source competing with the first.

  Prefers whichever ACTUALLY HAS ROWS rather than something more clever
  (an explicit freshness comparison, say): board.db is a strict superset
  of what board_latest.jsonl has by construction (see above), so "has any
  rows at all" already means "board.db is populated and current," and
  falling through only when it genuinely has nothing keeps the two
  sources from needing to agree on what "fresher" means.

  scrape.py also runs shared/boardstore.py's own prune() right after
  every scrape (DELETE WHERE updated < 36h ago), so board.db's `board`
  table doesn't accumulate stale rows unboundedly the way an upsert-only
  table otherwise would.

  Read-only: this doesn't scrape or drive a browser itself, it reads what
  Python's board capture (and, now, BoardLive.Relay's own writes) already
  wrote down. Reloads every @reload_interval_ms because both sources keep
  getting rewritten, and a snapshot taken once at boot would go stale
  silently.
  """
  use GenServer
  require Logger

  alias BoardLive.{Names, Sqlite}

  @reload_interval_ms 5 * 60 * 1000

  @db_columns ~w(player team league stat stat_key line tier wager_sides is_promo flash_line status start_time projection_id player_id source)a

  # WHAT YOU CAN ACTUALLY BET ON RIGHT NOW.
  #
  # The board is an archive as much as a menu: shared/boardstore.py keeps rows
  # for 36 hours, so a scrape at 17:00 leaves this table holding last night's
  # games alongside tonight's. Measured 2026-09-17 on the real board: of 45,681
  # rows, 15,378 were `finished` -- the game was over -- plus 2,289 `suspended`
  # and 2,088 `removed`. 44% of the board was unbettable.
  #
  # Nothing filtered it. This module did not even SELECT the status column, so
  # BoardLive.Matcher happily matched live book quotes against finished games
  # and the Recommendations tab ranked them next to real ones. A row saying
  # what WAS offered was being used to answer what CAN be bet.
  #
  # in_progress is kept deliberately: PrizePicks offers live lines and the
  # ParlayAPI quotes are live too, so that pairing is legitimate. Only the
  # three states you genuinely cannot enter are dropped.
  @bettable_statuses ~w(pre_game in_progress)
  def bettable_statuses, do: @bettable_statuses

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "All board rows for a player, by their (already-computed) name_key. [] if none."
  def rows_for(name_key) do
    case :ets.lookup(__MODULE__, name_key) do
      [{^name_key, rows}] -> rows
      [] -> []
    end
  end

  @doc """
  Every row on the board right now, flattened across every player -- for the
  Coverage tab's live sport/market breakdown. `:ets.tab2list/1` on a `:set`
  table this size (thousands of players, a handful of rows each) is a single
  cheap pass; this is not on any hot path BoardLive.Matcher itself uses.
  """
  def all_rows do
    __MODULE__
    |> :ets.tab2list()
    |> Enum.flat_map(fn {_name_key, rows} -> rows end)
  rescue
    # THE TABLE IS GONE, WHICH IS A REAL STATE, not an impossible one: it
    # exists only while this process does, so a caller racing a supervisor
    # restart -- or running in a process that never started the Board at all,
    # like mix board_live.shortlist_preview -- hits a raise where [] is the
    # honest answer. An empty board reads as "nothing to recommend"; a raise
    # takes the caller down with it.
    ArgumentError -> []
  end

  @doc """
  How many players are indexed. Doubles as a BOOT BARRIER: a GenServer serves
  its `handle_continue` before any call, so this returns only once the board
  is actually loaded.

  The timeout is explicit and generous because the wait is proportional to
  the board, not to anything this call does -- 81,000 rows on 2026-09-19, up
  from 71,000 the same morning, each turned into a map and inserted into ETS.
  At the default 5s this started timing out as the board grew, which reads as
  a broken process rather than a slow one.
  """
  def row_count(timeout \\ 30_000), do: GenServer.call(__MODULE__, :row_count, timeout)

  @impl true
  def init(_init_arg) do
    :ets.new(__MODULE__, [:named_table, :public, :set, read_concurrency: true])
    {:ok, %{loaded_players: 0, data_age_s: nil}, {:continue, :load}}
  end

  @impl true
  def handle_continue(:load, state) do
    state = reload(state)
    schedule_reload()
    {:noreply, state}
  end

  @impl true
  def handle_info(:reload, state) do
    schedule_reload()
    {:noreply, reload(state)}
  end

  @impl true
  def handle_call(:row_count, _from, state), do: {:reply, state.loaded_players, state}

  def handle_call(:stats, _from, state),
    do: {:reply, %{players: state.loaded_players, data_age_s: state.data_age_s}, state}

  defp schedule_reload, do: Process.send_after(self(), :reload, @reload_interval_ms)

  defp reload(state) do
    index = load_index()
    :ets.delete_all_objects(__MODULE__)
    Enum.each(index, fn {key, rows} -> :ets.insert(__MODULE__, {key, rows}) end)

    if map_size(index) == 0 do
      Logger.warning("BoardLive.Board: no board rows loaded from #{board_path()}")
    else
      Logger.info("BoardLive.Board: indexed #{map_size(index)} players from the board")
    end

    %{state | loaded_players: map_size(index), data_age_s: data_age_s()}
  end

  @doc """
  How old the BOARD ITSELF is, in seconds -- not how long since we reloaded it.

  The distinction is the entire point. This process re-reads its source every
  five minutes, so "last reload" is always under five minutes and is therefore
  worthless as a freshness signal: it would read healthy while re-reading a
  file nothing had written for a week. What matters is when the DATA was last
  written, which for board.db is the newest `updated` its own writers stamped.

  Worth watching because the board is the half of the match that does NOT
  stream. ParlaySocket delivers book quotes continuously, but the PrizePicks
  side moves only when the 17:00 scrape runs (or when the browser extension is
  live, which it currently is not). So the plausible failure here is not a
  crash -- it is the scrape quietly stopping while everything else looks
  perfect, and every match after that pairing a fresh book price against a
  progressively older DFS line.
  """
  def stats, do: GenServer.call(__MODULE__, :stats)

  defp data_age_s do
    case Sqlite.query(db_path(), "SELECT MAX(updated) AS updated FROM board", [], [:updated]) do
      [%{updated: ts}] when is_number(ts) and ts > 0 ->
        max(System.system_time(:second) - trunc(ts), 0)

      _ ->
        # board.db unreadable or empty: fall back to the jsonl the scrape also
        # writes, since that is what load_index/0 would have used anyway.
        case File.stat(board_path(), time: :posix) do
          {:ok, %{mtime: m}} -> max(System.system_time(:second) - m, 0)
          _ -> nil
        end
    end
  rescue
    # A freshness reading must never be the thing that stops the board loading.
    _ -> nil
  end

  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")
  defp board_path, do: Path.join(repo_root(), "data/board_latest.jsonl")
  defp db_path, do: Path.join(repo_root(), "data/board.db")

  defp load_index, do: prefer(load_from_db(), load_from_jsonl())

  @doc false
  # Public and pure, split out from load_index/0 specifically so the
  # preference rule (board.db whenever it has anything, jsonl only as a
  # fallback) is testable with two fixture maps -- no file, no database,
  # no touching the real, shared, always-running BoardLive.Board process
  # to prove it.
  def prefer(db_index, jsonl_index) do
    if map_size(db_index) > 0, do: db_index, else: jsonl_index
  end

  defp load_from_db do
    db_path()
    |> Sqlite.query(
      # A ParlayAPI standard line the feed also lists as goblin or demon is
      # dropped: the feed puts one line under two tiers, and a goblin pays
      # less than standard. Same text as batch_pickem/parlay_board.py's
      # NOT_TIER_CONFLICT_SQL, which tests/test_parlay_board.py holds equal.
      "SELECT player, team, league, stat, stat_key, line, tier, wager_sides, is_promo, flash_line, status, start_time, projection_id, player_id, source FROM board b WHERE NOT (b.source = 'parlayapi' AND COALESCE(b.tier, 'standard') = 'standard' AND EXISTS (SELECT 1 FROM board o WHERE o.source = 'parlayapi' AND COALESCE(o.tier, 'standard') != 'standard' AND COALESCE(o.status, '') != 'removed' AND o.player_key = b.player_key AND o.stat_key = b.stat_key AND o.line = b.line AND o.league = b.league))",
      [],
      @db_columns
    )
    |> index_db_rows()
  end

  defp load_from_jsonl do
    path = board_path()

    if File.exists?(path) do
      path
      |> File.stream!()
      |> Stream.map(&safe_decode/1)
      |> Stream.filter(&is_map/1)
      |> Enum.to_list()
      |> index_rows()
    else
      %{}
    end
  rescue
    e ->
      Logger.warning("BoardLive.Board: could not read #{board_path()} (#{Exception.message(e)})")
      %{}
  end

  defp safe_decode(line) do
    case JSON.decode(line) do
      {:ok, decoded} -> decoded
      _ -> nil
    end
  rescue
    _ -> nil
  end

  @doc false
  # Public, pure, and separate from the file read so it's testable with
  # small fixtures instead of the real 30MB board -- same split as
  # BoardLive.ParlayProtocol's real_two_sided_player_prop?/to_quote.
  def index_rows(raw_rows) do
    raw_rows
    |> Enum.filter(&valid_row?/1)
    |> Enum.group_by(&Names.name_key(&1["player_display_name"]), &row_summary/1)
  end

  defp valid_row?(row) do
    is_binary(row["player_display_name"]) and
      is_binary(row["stat_type"]) and
      is_number(row["line_score"])
  end

  defp row_summary(row) do
    %{
      player: row["player_display_name"],
      player_team: row["player_team"],
      league: row["league"],
      stat_type: row["stat_type"],
      line_score: row["line_score"] * 1.0,
      tier: row["tier"] || "standard",
      is_discounted: !!row["is_discounted"]
    }
  end

  @doc false
  # Public and pure for the same reason index_rows/1 is -- board.db rows
  # (BoardLive.Sqlite's atom-keyed maps) have a different shape than the
  # JSONL's string-keyed ones, so this is a distinct function rather than
  # a branch inside row_summary/1, but produces the identical output
  # shape BoardLive.Matcher and BoardLive.Board.rows_for/1 already expect
  # -- callers never need to know which source a row came from.
  def index_db_rows(db_rows) do
    db_rows
    |> Enum.filter(&valid_db_row?/1)
    |> Enum.group_by(&Names.name_key(&1.player), &db_row_summary/1)
  end

  # Map.get, not dot access -- index_db_rows/1 is public, and a caller
  # (a test fixture, a future partial-column query) supplying a map
  # missing one of these keys entirely should filter the row out the same
  # way a nil value already does, not raise. Same reasoning valid_row?/1
  # already applies to the JSONL side's bracket access.
  defp valid_db_row?(row) do
    is_binary(Map.get(row, :player)) and is_binary(Map.get(row, :stat)) and
      is_number(Map.get(row, :line)) and bettable?(Map.get(row, :status))
  end

  # A MISSING status is KEPT, not dropped. The jsonl fallback and older rows
  # may not carry one, and silently emptying the board because a column was
  # absent would be a far worse failure than including a stale row -- the
  # matcher would simply stop matching and every check would still read green.
  defp bettable?(nil), do: true
  defp bettable?(status), do: status in @bettable_statuses

  defp db_row_summary(row) do
    %{
      player: row.player,
      player_team: Map.get(row, :team),
      league: Map.get(row, :league),
      stat_type: row.stat,
      tier: Map.get(row, :tier) || "standard",
      # WHICH SIDE PRIZEPICKS WILL ACTUALLY TAKE. "over", "under", or
      # "under_or_over"; nil when the capture never recorded it.
      #
      # THIS COLUMN WAS IN board.db AND NOT SELECTED HERE, which is the whole of
      # the "it told me to bet the under on a demon" bug. BoardLive.Matcher picks
      # the Under whenever PrizePicks' line sits ABOVE the book's, because that is
      # where the value is -- and a demon line is set above the true line BY
      # DESIGN, so the under is always the value side and PrizePicks offers only
      # the over on 16,111 of its 21,267 demon rows. The logic that finds an edge
      # was therefore the logic that found unplaceable bets, and it ranked them
      # top because the displacement is largest.
      #
      # Measured 2026-09-30: 1,061 STANDARD rows are over-only too, so a tier
      # filter alone does not close it.
      wager_sides: Map.get(row, :wager_sides),
      # parse.py's own definition on the scrape side: a flash sale line
      # counts as a discount even when the raw is_promo flag doesn't --
      # board.db carries both as separate columns (is_promo, flash_line),
      # so this reconstructs the same boolean board_latest.jsonl already
      # computes as is_discounted, rather than treating is_promo alone as
      # equivalent and quietly under-counting flash-only discounts.
      is_discounted: Map.get(row, :is_promo) == 1 or not is_nil(Map.get(row, :flash_line)),
      # THE LINE YOU WOULD ACTUALLY BET. A flash sale replaces the number, it
      # does not annotate it: a real row on 2026-09-17 carried line=57.5 with
      # flash_line=34.5 for DJ Moore Receiving Yards -- 40% softer. Until now
      # only the boolean `is_discounted` survived here, so the matcher paired
      # book quotes against 57.5 and the whole displaced-line analysis missed
      # the single biggest discount PrizePicks offers.
      #
      # Both are kept: line_score stays the effective (bettable) number so
      # every consumer is right by default, and base_line_score preserves what
      # it was discounted FROM, which is the interesting part for backtesting.
      line_score: effective_line(row),
      base_line_score: row.line * 1.0,
      flash?: not is_nil(Map.get(row, :flash_line)),
      # ISO-8601 with an offset, straight from PrizePicks (e.g.
      # "2026-09-17T20:15:00.000-04:00"). Kept as the string here and turned
      # into a countdown at match time -- see BoardLive.Matcher.
      start_time: Map.get(row, :start_time),
      # `scrape` (the 17:00 batch sweep of the whole board) or `live` (the
      # browser extension and websocket deltas -- only what was being
      # watched). Carried through because a line's ABSENCE means different
      # things under each: missing from a sweep means PrizePicks was not
      # offering it, missing from live means nobody was looking.
      board_source: Map.get(row, :source),
      # THE JOIN KEYS, and without them the archive answers half a question.
      #
      # Every archived match records how the lines MOVED, but carried no way to
      # reach what actually HAPPENED: no projection_id, no player_id, no
      # stat_key. Joining line movement to a result therefore meant matching on
      # player NAME and market string -- exactly the fuzzy comparison
      # shared/identity.py exists to make unnecessary, and the one that
      # silently disagrees with itself over accents and suffixes.
      #
      # projection_id is PrizePicks' own primary key and is populated on 100%
      # of graded_legs, so archive -> result is a single exact join. player_id
      # is on 98.9% of board rows (Python's resolver fills it during the
      # scrape) and reaches outcomes/players. Both were sitting in board.db
      # already; this module simply never SELECTed them.
      projection_id: Map.get(row, :projection_id),
      player_id: Map.get(row, :player_id),
      stat_key: Map.get(row, :stat_key)
    }
  end

  defp effective_line(row) do
    case Map.get(row, :flash_line) do
      f when is_number(f) -> f * 1.0
      _ -> row.line * 1.0
    end
  end
end
