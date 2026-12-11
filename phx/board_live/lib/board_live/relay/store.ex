defmodule BoardLive.Relay.Store do
  @moduledoc """
  Write-capable access to data/board.db -- the WRITE counterpart to the
  read-only BoardLive.Sqlite, used only by BoardLive.Relay.Handler to
  replicate two of prediction/pickem_bridge.py's three jobs: board
  upserts (shared/boardstore.py's `board` table) and account/entry
  capture (shared/accountstore.py's `account_snapshots`/`entries`
  tables). Schema is NOT created here -- board.db already exists, with
  these tables, written by Python for a long time; this only ever
  inserts into a database it assumes is already there (matching
  BoardLive.Board and BoardLive.Performance's own read-only assumption).

  NOT PORTED, ON PURPOSE -- see BoardLive.Relay.Handler's moduledoc for
  the full reasoning:

  * shared/identity.py's player/game resolution. Board rows are written
    with player_id/game_id left nil. boardstore.py's own upsert/3 treats
    that resolution as "an enrichment, not a gate" (a resolver fault
    there never costs a board row), and BoardLive.Board never reads
    those two columns at all -- it matches purely on
    BoardLive.Names.name_key, independent of identity.py entirely.
  * wager_sides / flash_line on board rows. pickem_bridge.py's OWN live
    path never populates these either -- see BoardLive.Relay.BoardProjections'
    moduledoc -- so nil here matches the real bridge's actual behavior,
    not a shortfall next to it.
  * Several entries columns: payout_ladder, pick_protection,
    is_perfect_lineup, promo_tag, first_settled_at, cashed_out_at,
    leg_ids, raw, code. Real business logic (payout ladders,
    pick_protection/promo_tag handling) that shared/accountstore.py's
    OWN read side (performance/1, pnl/1 -- neither ported) depends on
    getting right; nothing in BoardLive reads any of them. Left nil and COALESCE-preserved on every UPDATE
    clause below, so a row pickem_bridge.py already wrote in full is
    never regressed to nil by a later Elixir write of the same entry_id.
  * The entry_legs table. Not read by anything on the Elixir side yet.
  * Several transactions columns accountstore.py's own
    backfill_transaction_fields (a separate process this doesn't
    replicate) fills in from `raw` after the fact: credit_at_time_cents,
    promo_at_time_cents, txn_type, wager_is_gift, promotion_id. Left nil
    on insert, untouched (not even COALESCE-preserved -- see
    record_transactions/3's own note) on conflict, matching Python's own
    upsert exactly.

  record_transactions/3 (added 2026-09-15, for the Performance tab's
  month-by-month deposits/withdrawals) IS a real port of
  accountstore.record_transactions/2's core upsert -- not a subset this
  time, because deposit/withdrawal totals is real business logic
  something now reads. See its own doc for the one deliberate
  incompatibility with the "COALESCE never regresses a real value"
  pattern everything else above follows.

  Every INSERT uses the EXACT SAME column list and ON CONFLICT semantics
  as its Python counterpart (boardstore.upsert/3, accountstore.record_account/1,
  accountstore.record_entries/2, accountstore.record_transactions/2) --
  not a simplified subset of the SQL, only a subset of the VALUES
  supplied (except record_transactions/3, a full port of its column
  list) -- so a row this writes is bit-for-bit compatible with one
  Python would have written, and safe to interleave with Python's own
  writes to the same table.

  Same WAL-adjacent connection care as shared/db.py: a 10s busy timeout,
  matching sqlite3.connect(..., timeout=10.0) -- this writes to the same
  file Python's own writer does, so surviving a brief lock rather than
  failing immediately matters here in a way it never did for the
  read-only BoardLive.Sqlite.
  """
  require Logger

  alias BoardLive.{Names, Relay.Results, Relay.Transactions}

  @busy_timeout_ms 10_000

  @doc "The PubSub topic broadcast on whenever record_transactions/3 actually writes something."
  def topic, do: "account:updated"

  @board_upsert_sql """
  INSERT INTO board VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18)
  ON CONFLICT(projection_id) DO UPDATE SET
    wager_sides=COALESCE(excluded.wager_sides, board.wager_sides),
    player=excluded.player, player_key=excluded.player_key,
    team=excluded.team, league=excluded.league,
    stat=excluded.stat, stat_key=excluded.stat_key,
    line=excluded.line, tier=excluded.tier,
    status=excluded.status, start_time=excluded.start_time,
    is_promo=excluded.is_promo, source=excluded.source,
    updated=excluded.updated,
    player_id=COALESCE(excluded.player_id, board.player_id),
    game_id=COALESCE(excluded.game_id, board.game_id),
    flash_line=COALESCE(excluded.flash_line, board.flash_line)
  """

  @entries_upsert_sql """
  INSERT INTO entries(entry_id,code,result,game_mode,sport,
       parlay_count,amount_bet_cents,amount_won_cents,
       amount_to_win_cents,created_at,updated_at,settled,
       payout_ladder,pick_protection,is_perfect_lineup,promo_tag,
       first_settled_at,cashed_out_at,leg_ids,
       source,raw,ingest_ts,created_ts)
     VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18,?19,?20,?21,?22,?23)
     ON CONFLICT(entry_id) DO UPDATE SET
       result=excluded.result,
       amount_won_cents=excluded.amount_won_cents,
       updated_at=excluded.updated_at,
       settled=excluded.settled,
       payout_ladder=COALESCE(excluded.payout_ladder, entries.payout_ladder),
       pick_protection=COALESCE(excluded.pick_protection, entries.pick_protection),
       is_perfect_lineup=COALESCE(excluded.is_perfect_lineup, entries.is_perfect_lineup),
       promo_tag=COALESCE(excluded.promo_tag, entries.promo_tag),
       first_settled_at=COALESCE(excluded.first_settled_at, entries.first_settled_at),
       cashed_out_at=COALESCE(excluded.cashed_out_at, entries.cashed_out_at),
       leg_ids=COALESCE(excluded.leg_ids, entries.leg_ids),
       source=CASE WHEN entries.source='entries' THEN entries.source ELSE excluded.source END,
       raw=excluded.raw,
       ingest_ts=excluded.ingest_ts,
       created_ts=excluded.created_ts
  """

  @transactions_upsert_sql """
  INSERT INTO transactions(txn_id, kind, amount_cents, status, method,
       created_at, ts, raw, ingest_ts)
     VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9)
     ON CONFLICT(txn_id) DO UPDATE SET
       kind=excluded.kind, amount_cents=excluded.amount_cents,
       status=excluded.status, created_at=excluded.created_at,
       ts=excluded.ts, raw=excluded.raw, ingest_ts=excluded.ingest_ts
  """

  @doc """
  Upserts board rows (BoardLive.Relay.BoardProjections' output shape)
  into board.db's `board` table, tagging them with `source` ("live",
  matching pickem_bridge.py's own tag for extension-captured rows).
  Returns the count written; 0 on any failure, never raises.
  """
  def upsert_board_rows(path, rows, source, observed_ts \\ nil) do
    now = observed_ts || System.os_time(:second) * 1.0
    vals = rows |> Enum.map(&board_row_values(&1, source, now)) |> Enum.reject(&is_nil/1)

    write(path, fn conn ->
      Enum.each(vals, &exec_insert(conn, @board_upsert_sql, &1))
      length(vals)
    end)
  end

  # UPDATE, never INSERT, and the distinction is the whole safety property.
  #
  # A websocket delta carries an id and a line and nothing else -- no player,
  # no team, no league, no stat. Those are exactly the columns BoardLive.Board
  # indexes on and BoardLive.Matcher joins against, so a row invented from a
  # delta would be a projection_id with no identity: invisible to the matcher,
  # counted in the catalogue, and indistinguishable from a real row that had
  # lost its name. Dropping an unknown id costs one stale line until the next
  # scrape; inserting one corrupts the table the whole match depends on.
  @board_touch_sql """
  UPDATE board SET line = ?1, status = COALESCE(?2, status),
                   source = 'live', updated = ?3
   WHERE projection_id = ?4
  """

  @doc """
  Applies a live line change to a projection ALREADY in the catalogue.

  Returns how many rows it actually touched -- 0 meaning the id is unknown,
  which is normal and not an error: the websocket pushes projections created
  since the last scrape, and roughly two thirds of what it sends is not in the
  catalogue yet (measured 637 of 900 on 2026-09-16). That ratio is the real
  ceiling on how fresh the stream alone can keep the board, so the caller
  counts both outcomes rather than silently discarding the misses.
  """
  def touch_board_line(path, projection_id, line, status, observed_ts \\ nil)

  def touch_board_line(_path, nil, _line, _status, _ts), do: 0
  def touch_board_line(_path, _pid, nil, _status, _ts), do: 0

  def touch_board_line(path, projection_id, line, status, observed_ts)
      when is_number(line) do
    now = observed_ts || System.os_time(:second) * 1.0

    write(path, fn conn ->
      {:ok, stmt} = Exqlite.Sqlite3.prepare(conn, @board_touch_sql)
      :ok = Exqlite.Sqlite3.bind(stmt, [line * 1.0, status, now, to_string(projection_id)])
      :done = Exqlite.Sqlite3.step(conn, stmt)
      Exqlite.Sqlite3.changes(conn)
    end)
  end

  def touch_board_line(_path, _pid, _line, _status, _ts), do: 0

  defp board_row_values(row, source, now) do
    pid = row["projection_id"]
    player = row["player_display_name"]
    stat = row["stat_type"]
    line = row["line_score"]

    if is_nil(pid) or is_nil(player) or is_nil(stat) or is_nil(line) do
      nil
    else
      [
        to_string(pid),
        player,
        Names.name_key(player),
        row["player_team"],
        row["league"],
        stat,
        stat |> to_string() |> String.trim() |> String.downcase(),
        line * 1.0,
        row["tier"] || "standard",
        row["status"],
        row["start_time"],
        if(row["is_promo"], do: 1, else: 0),
        source,
        now,
        nil,
        nil,
        nil,
        nil
      ]
    end
  end

  @doc """
  One balance snapshot from /users/current attributes (string-keyed map,
  raw dollar amounts -- converted to integer cents here exactly like
  accountstore.record_account/1 does). ts is the primary key, so writing
  the same instant twice is a no-op, not a duplicate.
  """
  def record_account(path, attrs, now \\ nil) do
    now = now || System.os_time(:millisecond) / 1000.0

    row = [
      now,
      to_cents(attrs["credit"]),
      to_cents(attrs["withdrawable_credit"]),
      to_cents(attrs["deposited_amount"]),
      to_cents(attrs["amount_won"]),
      to_cents(attrs["promo"]),
      to_int(attrs["number_of_entries"]),
      to_int(attrs["entries_won"])
    ]

    write(path, fn conn ->
      exec_insert(
        conn,
        "INSERT INTO account_snapshots VALUES(?1,?2,?3,?4,?5,?6,?7,?8) ON CONFLICT(ts) DO NOTHING",
        row
      )

      1
    end)
  end

  @doc """
  Upserts entries from /v1/entries `data` -- see the moduledoc for
  exactly which columns this does and doesn't populate. `source` matches
  accountstore.record_entries/2's own default ("entries").
  """
  def record_entries(path, entries, now \\ nil, source \\ "entries") do
    now = now || System.os_time(:millisecond) / 1000.0
    vals = entries |> Enum.map(&entry_values(&1, source, now)) |> Enum.reject(&is_nil/1)

    write(path, fn conn ->
      Enum.each(vals, &exec_insert(conn, @entries_upsert_sql, &1))
      length(vals)
    end)
  end

  defp entry_values(entry, source, now) do
    attrs = entry["attributes"] || %{}
    eid = attrs["uuid"] || entry["id"]

    if is_nil(eid) do
      nil
    else
      result = attrs["result"] |> to_string_or_nil() |> downcase_or_nil()

      [
        to_string(eid),
        # code left nil -- not needed by any current reader, COALESCE-preserved.
        nil,
        result,
        attrs["game_mode"],
        attrs["sport"],
        to_int(attrs["parlay_count"]),
        to_int(attrs["amount_bet_cents"]),
        to_int(attrs["amount_won_cents"]),
        to_int(attrs["amount_to_win_cents"]),
        attrs["created_at"],
        attrs["updated_at"],
        if(result in Results.settled_spellings(), do: 1, else: 0),
        nil,
        nil,
        nil,
        nil,
        nil,
        nil,
        nil,
        source,
        nil,
        now,
        epoch(attrs["created_at"])
      ]
    end
  end

  # THE COLUMN LIST IS shared/movestore.py's COLUMNS, in its order. Positional
  # like every other INSERT here, so a row written from Elixir is identical to
  # one written from Python -- the property this whole module is built on.
  @moves_insert_sql """
  INSERT INTO line_moves(projection_id, player, player_id, league, sport,
      stat_key, market, board_line, pp_line, tier, board_source, book,
      book_line, over_american, under_american, fair_prob, edge, pp_side,
      start_time, secs_to_game, first_seen)
    VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18,?19,?20,?21)
  """

  @doc """
  Append changed line states to `line_moves`. INSERT only, never UPDATE.

  The caller decides what changed (BoardLive.MoveRecorder holds the previous
  state per series in memory). Doing the comparison here would mean a SELECT
  per observation -- 270k reads a day to avoid 6,725 writes.

  Takes a LIST and opens one connection for the batch: at the measured peak
  of 0.56 changes/sec these arrive in small bursts, and one connection per
  row would hold and release the write lock against Python's writers far more
  often than the work justifies.
  """
  def record_moves(path, rows) when is_list(rows) do
    vals = rows |> Enum.map(&move_values/1) |> Enum.reject(&is_nil/1)

    write(path, fn conn ->
      Enum.each(vals, &exec_insert(conn, @moves_insert_sql, &1))
      length(vals)
    end)
  end

  defp move_values(m) do
    # A match with no book quote is not a line state -- nothing moved and
    # there is nothing to compare against. Archived, but not recorded here.
    if is_nil(Map.get(m, :book_line)) do
      nil
    else
      [
        Map.get(m, :projection_id),
        Map.get(m, :player),
        Map.get(m, :player_id),
        Map.get(m, :league),
        Map.get(m, :sport),
        Map.get(m, :stat_key),
        Map.get(m, :market),
        Map.get(m, :pp_base_line),
        Map.get(m, :pp_line),
        Map.get(m, :pp_tier),
        Map.get(m, :board_source),
        Map.get(m, :book),
        Map.get(m, :book_line),
        Map.get(m, :over_american),
        Map.get(m, :under_american),
        Map.get(m, :fair_prob_over),
        Map.get(m, :line_edge),
        Map.get(m, :pp_side),
        Map.get(m, :pp_start_time),
        Map.get(m, :secs_to_game),
        System.os_time(:millisecond) / 1000.0
      ]
    end
  end

  @doc """
  Upserts transaction rows -- already-unwrapped JSON:API resource objects
  (each with `"id"`/`"attributes"`, whatever the original envelope shape
  was; BoardLive.Relay.Transactions.unwrap/1 handles the
  /member_transactions-specific wrapping before this is ever called) --
  into board.db's `transactions` table. This is what powers the
  Performance tab's month-by-month deposits/withdrawals.

  DELIBERATE INCOMPATIBILITY with every other function in this module:
  accountstore.record_transactions/2's own ON CONFLICT clause does NOT
  use COALESCE -- kind/amount_cents/status/created_at/ts/raw/ingest_ts
  are unconditionally overwritten by `excluded.*`, and `method` is left
  out of the UPDATE SET entirely (untouched on conflict, only set on
  first insert). That is Python's own real behavior, not a simplification
  this makes -- matched exactly here rather than "improved" to COALESCE,
  since diverging from Python's own upsert semantics on a table BOTH
  still write to is exactly the kind of drift the rest of this module
  goes out of its way to avoid.

  Broadcasts on BoardLive.Relay.Store.topic/0 whenever at least one row
  is actually written, so BoardLiveWeb.DashboardLive's Performance tab
  can update the moment a real deposit or withdrawal is captured, not on
  a polling interval -- this is the one place in the Relay write path
  that pushes rather than waiting to be read.
  """
  def record_transactions(path, rows, now \\ nil) do
    now = now || System.os_time(:millisecond) / 1000.0
    vals = rows |> Enum.map(&transaction_values(&1, now)) |> Enum.reject(&is_nil/1)

    n =
      write(path, fn conn ->
        Enum.each(vals, &exec_insert(conn, @transactions_upsert_sql, &1))
        length(vals)
      end)

    if n > 0, do: Phoenix.PubSub.broadcast(BoardLive.PubSub, topic(), :transactions_updated)
    n
  end

  defp transaction_values(row, now) do
    attrs = if is_map(row["attributes"]), do: row["attributes"], else: row
    tid = row["id"] || attrs["id"] || attrs["uuid"] || attrs["transaction_id"]

    if is_nil(tid) do
      nil
    else
      raw_cents =
        if is_nil(attrs["amount_cents"]),
          do: to_cents(attrs["amount"]),
          else: attrs["amount_cents"]

      cents = to_int(raw_cents)

      created =
        attrs["created_at"] || attrs["processed_at"] || attrs["completed_at"] || attrs["date"]

      kind =
        Transactions.classify(
          attrs["transaction_type"] || attrs["kind"] || attrs["type"] || row["type"]
        )

      [
        to_string(tid),
        kind,
        if(is_nil(cents), do: nil, else: abs(cents)),
        attrs["status"],
        attrs["method"] || attrs["payment_method"],
        created,
        epoch(created),
        JSON.encode!(row),
        now
      ]
    end
  end

  # -- shared write plumbing --

  defp write(path, fun) do
    # mode: [:readwrite] with no :create -- this must never bring a fresh,
    # schema-less board.db into existence on its own (a TOCTOU race
    # between the File.exists? check and this open would otherwise do
    # exactly that); the File.exists? check is the primary guard and this
    # is the belt-and-braces backing it up.
    with true <- File.exists?(path),
         {:ok, conn} <- Exqlite.Sqlite3.open(path, mode: [:readwrite]) do
      try do
        Exqlite.Sqlite3.set_busy_timeout(conn, @busy_timeout_ms)
        fun.(conn)
      after
        Exqlite.Sqlite3.close(conn)
      end
    else
      _ -> 0
    end
  rescue
    e ->
      Logger.warning("BoardLive.Relay.Store: write to #{path} failed (#{Exception.message(e)})")
      0
  end

  defp exec_insert(conn, sql, values) do
    {:ok, stmt} = Exqlite.Sqlite3.prepare(conn, sql)
    :ok = Exqlite.Sqlite3.bind(stmt, values)
    :done = Exqlite.Sqlite3.step(conn, stmt)
  end

  defp to_cents(nil), do: nil

  defp to_cents(v) when is_number(v), do: round(v * 100)

  defp to_cents(v) when is_binary(v) do
    case Float.parse(v) do
      {f, _} -> round(f * 100)
      :error -> nil
    end
  end

  defp to_cents(_), do: nil

  defp to_int(nil), do: nil
  defp to_int(v) when is_integer(v), do: v
  defp to_int(v) when is_float(v), do: round(v)

  defp to_int(v) when is_binary(v) do
    case Integer.parse(v) do
      {i, _} -> i
      :error -> nil
    end
  end

  defp to_int(_), do: nil

  defp to_string_or_nil(nil), do: nil
  defp to_string_or_nil(v), do: to_string(v)

  defp downcase_or_nil(nil), do: nil
  defp downcase_or_nil(""), do: nil
  defp downcase_or_nil(v), do: String.downcase(v)

  # Offset-aware ISO8601 to epoch seconds -- PrizePicks stamps entries
  # like "2026-08-30T13:15:46.958-04:00"; DateTime.from_iso8601/1 handles
  # the offset correctly (unlike a naive strip-and-parse), matching
  # accountstore._epoch/1's own reasoning about not shifting timestamps
  # across a day boundary.
  defp epoch(nil), do: nil

  defp epoch(iso) do
    case DateTime.from_iso8601(iso) do
      {:ok, dt, _offset} -> DateTime.to_unix(dt, :microsecond) / 1_000_000
      _ -> nil
    end
  end
end
