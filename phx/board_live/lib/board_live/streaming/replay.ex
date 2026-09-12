defmodule BoardLive.Replay do
  @moduledoc """
  Replaces BoardLive.Ticker's synthetic data with REAL captured ParlayAPI
  quotes, read from data/events/date=*/venue=parlayapi/events.jsonl -- the
  same event log run/stream.py has been writing all along.

  READ-ONLY, and read-only is the point: this only ever opens the file to
  scan a bounded prefix. It never connects to ParlayAPI itself, so it can't
  contend for the "one subscription per (API key, sport)" limit a second
  LIVE connection would trip -- see run/stream.py's own docstring on the
  1013 close code and the 2026-09-07 incident where a second collector on
  the same key knocked seven sports off the production algo - stream
  service. Wiring the real socket (phase 2) is a decision for whoever holds
  that key, not something to default into quietly; reading the file that
  key's own collector already wrote down is not that decision.

  Falls back to BoardLive.Ticker's synthetic generator if no event log is
  found OR the one that exists is stale (see @max_file_age_s) -- a fresh
  machine that hasn't captured anything, and a machine whose collector has
  been retired, both look the same from here: no usable real-and-current
  data. Either way the PubSub -> LiveView pipeline keeps working.

  Re-scans and reloads its working set every @reload_interval_ms, WHEN the
  underlying file is still actually being written to. This was written
  assuming algo - stream would keep growing that file forever; it was
  retired (2026-09-11, once BoardLive.ParlaySocket took over live
  ParlayAPI collection) and the file it used to write immediately froze.
  Nothing here noticed for hours -- a frozen file still parses and still
  yields 400 "real" quotes, just increasingly stale ones stamped with
  `at: DateTime.utc_now()` as if fresh. Freshness is now checked before a
  file is trusted at all, not just before a reload is bothered with.
  """
  use GenServer
  require Logger

  @topic "board:ticks"
  def topic, do: @topic

  # Bound how much of a multi-GB, actively-growing file gets scanned. Real
  # two-sided player props showed up well inside the first 300k lines when
  # this was written against a live capture; 500k is headroom, not a
  # measured guess at every day's density.
  @max_lines_scanned 500_000
  @max_quotes_kept 400
  @reload_interval_ms 5 * 60 * 1000

  # FOUND LIVE: once algo - stream was retired, data/events/.../venue=
  # parlayapi/events.jsonl stopped being written to AT ALL -- it was the
  # thing that used to grow it. Nothing here noticed, because a frozen file
  # still exists, still parses, and still yields 400 "real captured
  # quotes"; this kept serving them with `at: DateTime.utc_now()`, which is
  # exactly the "stale price presented as current" failure relay.js's own
  # MAX_BUFFER_AGE_MS exists to prevent, just further downstream. A file
  # untouched for longer than this is treated as NOT a usable live-ish
  # source -- 10x the reload interval, comfortably longer than any gap a
  # genuinely running collector would leave, but far short of the
  # hours-to-days staleness a permanently retired one accumulates.
  @max_file_age_s 10 * 60

  def max_file_age_s, do: @max_file_age_s

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @impl true
  def init(_init_arg) do
    {:ok, %{quotes: [], idx: 0, n: 0}, {:continue, :load_quotes}}
  end

  @impl true
  def handle_continue(:load_quotes, state) do
    # Done in handle_continue, not init, so a multi-GB file scan can't delay
    # the rest of the supervision tree booting.
    state = reload(state, log_unchanged?: false)
    schedule()
    schedule_reload()
    {:noreply, state}
  end

  @impl true
  def handle_info(:tick, state) do
    {quote_, state} = next_quote(state)

    # Only a REAL quote (one with a sport tag) is deferred to the control
    # panel's per-sport on/off -- the synthetic Ticker fallback has no
    # sport, and filtering it too would mean it silently stops working
    # entirely the moment the supervisor is up but every sport is off,
    # which isn't a case anyone asked this fallback to handle.
    if sport_enabled?(quote_[:sport]) do
      Phoenix.PubSub.broadcast(BoardLive.PubSub, @topic, {:tick, quote_})
    end

    schedule()
    {:noreply, state}
  end

  @impl true
  def handle_info(:reload, state) do
    state = reload(state, log_unchanged?: true)
    schedule_reload()
    {:noreply, state}
  end

  @doc false
  # Public so the nil-bypass is directly testable. The real delegation
  # (ParlaySupervisor.enabled?/1's "not running -> true, running -> defer"
  # logic) is tested at its own source rather than re-verified here.
  def sport_enabled?(nil), do: true
  def sport_enabled?(sport), do: BoardLive.ParlaySupervisor.enabled?(sport)

  defp reload(state, log_unchanged?: log_unchanged?) do
    quotes = load_real_quotes()

    cond do
      quotes == [] ->
        Logger.warning(
          "BoardLive.Replay: no captured event log found under #{events_root()} -- " <>
            "falling back to BoardLive.Ticker's synthetic data"
        )

      log_unchanged? ->
        Logger.info("BoardLive.Replay: reloaded #{length(quotes)} real captured quotes")

      true ->
        Logger.info("BoardLive.Replay: loaded #{length(quotes)} real captured quotes to replay")
    end

    # idx resets to 0 on every reload, not just the first load -- an old idx
    # against a freshly reloaded (and likely different-length) list is an
    # off-by-luck bug waiting to happen, not a real position to preserve.
    %{state | quotes: quotes, idx: 0}
  end

  defp next_quote(%{quotes: []} = state) do
    {BoardLive.Ticker.random_quote(state.n), %{state | n: state.n + 1}}
  end

  defp next_quote(%{quotes: quotes, idx: idx, n: n} = state) do
    base = Enum.at(quotes, idx)
    # Real player/market/line/odds; timestamp is "now" because this is a
    # replay for a live demo, not a claim that the quote itself is current --
    # the Docs tab says which one this is, and that distinction matters (see
    # relay.js's "a stale price is worse than no price" rule).
    quote_ = %{base | id: n, at: DateTime.utc_now()}
    {quote_, %{state | idx: rem(idx + 1, length(quotes)), n: n + 1}}
  end

  defp schedule, do: Process.send_after(self(), :tick, 1_000)
  defp schedule_reload, do: Process.send_after(self(), :reload, @reload_interval_ms)

  defp events_root do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/events")
  end

  defp load_real_quotes do
    case latest_event_log() do
      {:ok, path} ->
        path
        |> File.stream!()
        |> Stream.take(@max_lines_scanned)
        |> Stream.map(&safe_decode/1)
        |> Stream.filter(&is_map/1)
        |> Stream.filter(&real_two_sided_player_prop?/1)
        |> Stream.map(&to_quote/1)
        |> Enum.take(@max_quotes_kept)

      :error ->
        []
    end
  rescue
    e ->
      Logger.warning("BoardLive.Replay: could not read event log (#{Exception.message(e)})")
      []
  end

  # Most recent date= partition that actually has a parlayapi log -- not
  # hardcoded to "today", since a capture gap (or running this the morning
  # after) shouldn't mean falling all the way back to synthetic data when
  # yesterday's real capture is right there. BUT freshness still gates it:
  # a capture GAP (nothing written recently, collector down or retired) is
  # not the same situation as "yesterday's file is the newest one that
  # exists" -- the former means this file is no longer being written by
  # anything, and serving it as if current is exactly the bug fixed above.
  defp latest_event_log do
    root = events_root()

    with true <- File.dir?(root),
         dates when dates != [] <-
           root
           |> File.ls!()
           |> Enum.filter(&String.starts_with?(&1, "date="))
           |> Enum.sort(:desc),
         path <- Path.join([root, hd(dates), "venue=parlayapi", "events.jsonl"]),
         true <- File.exists?(path),
         true <- fresh_enough?(path) do
      {:ok, path}
    else
      _ -> :error
    end
  end

  defp fresh_enough?(path) do
    case File.stat(path, time: :posix) do
      {:ok, %{mtime: mtime}} ->
        age_s = System.system_time(:second) - mtime

        if age_s <= @max_file_age_s do
          true
        else
          Logger.warning(
            "BoardLive.Replay: #{path} hasn't been written to in #{age_s}s " <>
              "(> #{@max_file_age_s}s) -- treating it as stale, not a live-ish " <>
              "source. Whatever collector used to write it (algo - stream, " <>
              "retired 2026-09-11) isn't running."
          )

          false
        end

      {:error, _} ->
        false
    end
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
  # Public (not private) so the test suite can check this against fixed
  # example payloads pulled from the real event log, same reasoning as
  # Ticker.random_quote/1 -- and the same split batch_pickem/match.py uses:
  # pure, offline-testable filtering logic, separate from the live
  # orchestration (the file scan) around it.
  #
  # Same shape run/stream.py's own capture-path comment describes: a two-
  # sided quote is one that can be devigged, which is the only kind that's a
  # real "price" rather than a one-sided number. player_* is a proxy for
  # "player prop, not a game line" (h2h/totals/spreads carry player: null or
  # "Total"/"Moneyline").
  def real_two_sided_player_prop?(%{"payload" => payload}) when is_map(payload) do
    is_binary(payload["player"]) and
      is_binary(payload["market"]) and
      String.starts_with?(payload["market"], "player_") and
      is_number(payload["line"]) and
      is_integer(payload["over_american"]) and
      is_integer(payload["under_american"]) and
      payload["is_dfs_flat_payout"] != true
  end

  def real_two_sided_player_prop?(_), do: false

  @doc false
  def to_quote(%{"payload" => payload}) do
    %{
      id: 0,
      player: payload["player"],
      market: payload["market"],
      line: payload["line"] * 1.0,
      over_american: payload["over_american"],
      under_american: payload["under_american"],
      book: payload["book"],
      # Needed so a replayed quote can be filtered against
      # BoardLive.ParlaySupervisor.enabled?/1 the same way a live one is --
      # without this, stopping a sport in the control panel only stopped its
      # ParlaySocket, and BoardLive.Replay (unaware of the toggle, since it
      # doesn't run per sport) kept cycling that sport's captured quotes
      # through regardless. Observed live: NBA/MLB kept appearing after
      # stopping every sport, because those happened to dominate the cached
      # 400-quote window.
      sport: payload["sport"],
      at: DateTime.utc_now()
    }
  end
end
