defmodule BoardLive.ParlayProtocol do
  @moduledoc """
  Pure logic for the real ParlayAPI live connection (phase 2) -- ported from
  prediction/parlay_ws.py's hard-won lessons, kept separate from the actual
  socket handling (BoardLive.ParlayLive, not yet written) the same way
  BoardLive.Replay splits filtering/mapping from the file scan around it.

  Deliberately landed WITHOUT the live GenServer wired up yet: this touches
  a real, capped, paid connection on a freshly issued key, and the one thing
  parlay_ws.py's own docstring is most emphatic about is getting the close-
  code handling backwards -- "cost 120s of that sport every time it
  happened... 182 of these in 28 minutes." That's not a mistake to risk
  making for the first time against the live socket with an hour left
  before a hard stop. This module is safe to write and test fully offline;
  the socket wiring is the deliberately-next step.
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
  # Maps one raw ParlayAPI row to the SAME %{"payload" => %{...}} shape
  # BoardLive.Replay already reads off the event log -- deliberately, so
  # Replay.real_two_sided_player_prop?/1 and Replay.to_quote/1 can be reused
  # unchanged on live rows instead of re-deriving "what counts as a real
  # price" a second time. Field renames mirror parlay_ws.py's own
  # _publish_rows exactly (market_key -> market, bookmaker -> book,
  # over_price/under_price -> over_american/under_american) -- that
  # relabeling is what made the event log's field names match Replay's
  # expectations in the first place.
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
end
