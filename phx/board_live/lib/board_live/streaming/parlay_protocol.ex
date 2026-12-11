defmodule BoardLive.ParlayProtocol do
  @moduledoc """
  Pure logic for the real ParlayAPI live connection -- ported from
  prediction/parlay_ws.py's hard-won lessons, kept separate from the actual
  socket handling (BoardLive.ParlaySocket) so the close-code/backoff rules
  and the row-filtering/mapping rules are each testable offline, without a
  live connection.

  Close-code handling: parlay_ws.py's own docstring is most emphatic about
  getting this backwards -- "cost 120s of that sport every time it
  happened... 182 of these in 28 minutes."

  Row filtering/mapping (real_two_sided_player_prop?/1, to_quote/1): moved
  here from BoardLive.Replay when Replay was removed outright (2026-09-15,
  see dashboard_live.ex's "Found live" section) -- these two functions are
  what BoardLive.ParlaySocket actually calls on every live row, not
  vestigial fallback logic, so they belong in the module that's still real
  infrastructure rather than one that got deleted.
  """

  # -- close code classification -----------------------------------------
  #
  # 1013 ("Current snapshot unavailable. Reconnect to reconcile.") means two
  # OPPOSITE things, and the only thing that tells them apart is whether the
  # session that just closed ever carried a frame:
  #
  #   * carried at least one frame -> the server wants a resync. Routine,
  #     frequent, reconnect PROMPTLY (2s), and does not escalate.
  #   * never carried a frame -> this key is already streaming elsewhere, or
  #     the connection cap (100 concurrent, Business tier) is full. Retrying
  #     fast just stacks ghost connections against the very limit it's
  #     waiting on -- wait long enough (120s) for the ~30s heartbeat timeout
  #     to reap dead slots first.
  #
  # 4002 (documented cap-reached code) is always a refusal, frames or not.
  @resync_code 1013
  @refusal_codes MapSet.new([4002, 1013])

  @resync_backoff_ms 2_000
  @refusal_backoff_ms 120_000
  @initial_other_backoff_ms 1_000
  @max_other_backoff_ms 60_000

  @doc """
  Classify a closed session so the caller knows which backoff applies.

  `session_frames` is the count of frames received DURING THIS SESSION (not
  ever) -- reset per connection attempt, exactly like parlay_ws.py's own
  `session_frames`. A session that connected, was closed, and reconnected
  looks identical to a healthy one by `connected` alone; only counting
  per-session frames tells a resync apart from a refusal.
  """
  def classify_close(code, session_frames) when is_integer(session_frames) do
    cond do
      code == @resync_code and session_frames > 0 -> :resync
      MapSet.member?(@refusal_codes, code) -> :refusal
      true -> :other
    end
  end

  @doc """
  The next backoff in milliseconds, before jitter. `previous_ms` is only
  consulted for :other (exponential, capped) -- :resync and :refusal are
  FIXED and do not escalate: the server asks for a resync on its own
  schedule, and a refusal doesn't get worse by waiting longer than 120s.
  """
  def next_backoff_ms(:resync, _previous_ms), do: @resync_backoff_ms
  def next_backoff_ms(:refusal, _previous_ms), do: @refusal_backoff_ms

  def next_backoff_ms(:other, previous_ms) do
    previous_ms
    |> Kernel.*(2)
    |> min(@max_other_backoff_ms)
  end

  @doc "The starting backoff for a fresh :other sequence, before any doubling."
  def initial_other_backoff_ms, do: @initial_other_backoff_ms

  @doc """
  Apply jitter so several clients restarting together (a reboot, say) don't
  dial back in lockstep -- same +/-20% window parlay_ws.py uses
  (`delay * (0.8 + 0.4 * random())`). `rand_fun` is injectable so this stays
  a pure, deterministic function under test rather than actually calling
  :rand.uniform/0 every time.
  """
  def jittered(delay_ms, rand_fun \\ &:rand.uniform/0) do
    round(delay_ms * (0.8 + 0.4 * rand_fun.()))
  end

  # -- row mapping ----------------------------------------------------------
  #
  # Maps one raw ParlayAPI row to a %{"payload" => %{...}} envelope. Field
  # renames mirror parlay_ws.py's own _publish_rows exactly (market_key ->
  # market, bookmaker -> book, over_price/under_price -> over_american/
  # under_american).
  def to_envelope_payload(row, sport) when is_map(row) do
    %{
      "payload" => %{
        "player" => row["player"],
        "market" => row["market_key"],
        "book" => row["bookmaker"],
        "sport" => sport,
        "line" => row["line"],
        "over_american" => row["over_price"],
        "under_american" => row["under_price"],
        "is_dfs_flat_payout" => !!row["is_dfs_flat_payout"]
      }
    }
  end

  # -- envelope filtering/mapping --------------------------------------------
  #
  # Formerly BoardLive.Replay's -- moved here 2026-09-15 when Replay (the
  # "replay an old captured event log" GenServer) was removed outright.
  # Replay's real data source (data/events/venue=parlayapi) was deleted along
  # with algo-stream, the collector that used to write it; what's left after
  # that is what THIS module actually needs for the live socket, so the pure
  # logic moved to its real, load-bearing caller instead of staying behind in
  # a deleted file's shadow.
  #
  # Same shape run/stream.py's own capture-path comment described: a two-
  # sided quote is one that can be devigged, which is the only kind that's a
  # real "price" rather than a one-sided number. player_* is a proxy for
  # "player prop, not a game line" (h2h/totals/spreads carry player: null or
  # "Total"/"Moneyline").
  # DFS PICK'EM APPS ARE NOT BOOKS, AND THE SOCKET DOES NOT SAY WHICH ARE.
  #
  # The REST feed flags them -- `is_dfs_flat_payout: true` on every underdog
  # and sleeper row (checked 2026-10-15, 123 and 108 NFL rows), false on novig
  # and fliff -- and shared/feeds/parlayapi.py's _usable drops them as
  # circular: pricing PrizePicks against Underdog is pricing pick'em against
  # pick'em. The WEBSOCKET row carries no such field at all, so the check
  # below was `nil != true` for every DFS row and let them through. Measured
  # in line_moves: underdog + sleeper were 13-58% of all book observations per
  # day (Oct 6-14), and the "corrupt underdog 0.5 strikeouts" leg in the Docs
  # tab's consensus section was this. Excluded by name as well as by flag;
  # the list is the same one parlayapi.DFS_BOOKS holds.
  @dfs_books MapSet.new(~w(prizepicks underdog sleeper pick6 betr dabble))
  def dfs_books, do: @dfs_books

  def real_two_sided_player_prop?(%{"payload" => payload}) when is_map(payload) do
    is_binary(payload["player"]) and
      is_binary(payload["market"]) and
      String.starts_with?(payload["market"], "player_") and
      is_number(payload["line"]) and
      is_integer(payload["over_american"]) and
      is_integer(payload["under_american"]) and
      payload["is_dfs_flat_payout"] != true and
      not MapSet.member?(@dfs_books, String.downcase(to_string(payload["book"])))
  end

  def real_two_sided_player_prop?(_), do: false

  def to_quote(%{"payload" => payload}) do
    %{
      id: 0,
      player: payload["player"],
      market: payload["market"],
      line: payload["line"] * 1.0,
      over_american: payload["over_american"],
      under_american: payload["under_american"],
      book: payload["book"],
      sport: payload["sport"],
      at: DateTime.utc_now()
    }
  end
end
