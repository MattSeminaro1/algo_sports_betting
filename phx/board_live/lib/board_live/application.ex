defmodule BoardLive.Application do
  # See https://elixir.hexdocs.pm/Application.html
  # for more information on OTP Applications
  @moduledoc false

  use Application

  @impl true
  def start(_type, _args) do
    children =
      [
        BoardLiveWeb.Telemetry,
        {DNSCluster, query: Application.get_env(:board_live, :dns_cluster_query) || :ignore},
        {Phoenix.PubSub, name: BoardLive.PubSub},
        # Early, and before anything that does real work: it can only report
        # pathologies it was registered in time to see.
        BoardLive.VmMonitor,
        # Reads config.local.json on demand (the ntfy topic). Cheap, no network,
        # and degrades to "unconfigured" rather than failing, so it needs no
        # gating of its own.
        BoardLive.LocalConfig,
        BoardLive.Board,
        # One aggregate over graded_legs, refreshed on a timer, degrading to
        # the inferred constant when the archive is thin -- so it is safe to
        # start unconditionally alongside the other read-only caches.
        BoardLive.TierProb,
        # Same shape: a small read-only cache over board.db, degrading to
        # "unknown" rather than failing when the table is empty.
        BoardLive.Lineups,
        # NOT gated with the archive, despite consuming the same broadcasts:
        # Archive writes files and MoveRecorder writes board.db, which is why
        # those are off in tests. This is pure in-memory ETS, and the
        # Recommendations tab is unusable without it -- gating it made the
        # tab silently rank an empty pool.
        BoardLive.Recommendations.Universe,
        # Measures what the app ACTUALLY quoted, from `entries`. Read-only,
        # degrades to the published table when unmeasured.
        BoardLive.Recommendations.Quotes,
        # Measured pair lift from the graded archive, read-only.
        BoardLive.Recommendations.Correlations,
        BoardLive.Matcher
      ] ++
        parlay_stream_children() ++
        archive_children() ++
        lake_maintenance_children() ++
        relay_children() ++
        health_children() ++
        pusher_children() ++
        performance_watcher_children() ++
        [
          # Start to serve requests, typically the last entry
          BoardLiveWeb.Endpoint
        ]

    # INTENSITY RAISED FROM THE DEFAULT 3-in-5s, which is the other half of the
    # 2026-09-15 shutdown. ParlaySupervisor's own budget was the first thing to
    # be exceeded that night, but raising only that left this level still able
    # to give up after three subtree collapses in five seconds -- taking the
    # Endpoint, the Relay, the Archive and the dashboard down with it, none of
    # which have anything to do with ParlayAPI being unreachable.
    #
    # The property worth holding: THE APP SURVIVES THE UPSTREAM BEING GONE.
    # A dead book feed should degrade this to a board you can still read, an
    # extension that still reports, and an archive that still holds what it
    # already captured -- not an exited application and a crash dump.
    #
    # 10-in-60s, not unlimited: a genuine boot fault (bad config, missing key,
    # a port already held by a second copy) must still fail loudly and quickly
    # rather than spin forever looking healthy-ish.
    Supervisor.start_link(children, supervisor_opts())
  end

  @doc """
  Top-level supervisor options. Public so the restart budget can be asserted
  without starting a second copy of the application -- see
  test/board_live/application_test.exs for why it is worth asserting.
  """
  def supervisor_opts do
    [
      strategy: :one_for_one,
      name: BoardLive.Supervisor,
      max_restarts: 10,
      max_seconds: 60
    ]
  end

  # Tell Phoenix to update the endpoint configuration
  # whenever the application is updated.
  @impl true
  def config_change(changed, _new, removed) do
    BoardLiveWeb.Endpoint.config_change(changed, removed)
    :ok
  end

  # Gated on config, not Mix.env/0 -- Mix isn't available at runtime in a
  # compiled release, and this decision has to hold there too, not just in
  # `mix test`. Defaults to true (every real environment wants the live
  # socket); config/test.exs is the one place that turns it off.
  defp parlay_stream_children do
    if Application.get_env(:board_live, :start_parlay_stream, true) do
      [{Registry, keys: :unique, name: BoardLive.ParlayRegistry}, BoardLive.ParlaySupervisor]
    else
      []
    end
  end

  # Gated like the others, and for a sharper reason than the rest: this one
  # makes real outbound HTTP requests on a timer. A test suite that started it
  # would ping the live dead man's switch from CI and mark a healthy system as
  # reporting in when it was not running at all.
  defp health_children do
    if Application.get_env(:board_live, :start_health_monitor, true) do
      [BoardLive.Health]
    else
      []
    end
  end

  # Gated for two reasons, not one: it would subscribe to the match topic and
  # accumulate during unrelated tests, and set_interval/1 writes a settings
  # file into the REAL data/ directory (config/test.exs points :repo_root
  # there). Its callbacks are plain functions and are tested directly, the same
  # way BoardLive.ParlaySocket's are.
  defp pusher_children do
    if Application.get_env(:board_live, :start_recommendation_pusher, true) do
      [BoardLive.Recommendations.Pusher]
    else
      []
    end
  end

  # Read-only, but gated anyway: it polls data/board.db once a second, and a
  # test suite has no business holding handles on the real betting database
  # in the background of unrelated tests. See BoardLive.Performance.Watcher.
  defp performance_watcher_children do
    if Application.get_env(:board_live, :start_performance_watcher, true) do
      [BoardLive.Performance.Watcher]
    else
      []
    end
  end

  # Same reasoning as parlay_stream_children/0: gated on config so the test
  # suite's own synthetic {:matched, ...} broadcasts (dashboard_live_test.exs)
  # don't write real files into data/events.
  # MoveRecorder rides the same flag: it consumes the same broadcasts and
  # writes the same facts, to board.db instead of JSONL, so "the archive is
  # running" and "line moves are being recorded" are one condition, not two
  # that can disagree.
  defp archive_children do
    if Application.get_env(:board_live, :start_archive, true) do
      [BoardLive.Archive, BoardLive.MoveRecorder]
    else
      []
    end
  end

  # Same reasoning again: gated so `mix test` doesn't start real timers
  # scanning/compacting the real data/events tree on every run. Tied to
  # :start_archive rather than a third flag -- there's nothing to compact,
  # monitor, or purge without the archive also running.
  defp lake_maintenance_children do
    if Application.get_env(:board_live, :start_archive, true) do
      [BoardLive.Lake.Compactor, BoardLive.Lake.Monitor]
    else
      []
    end
  end

  # BoardLive.Relay -- receives the SAME frames prediction/pickem_extension's
  # relay.js sends. Cut over 2026-09-14: relay.js already pointed at
  # ws://127.0.0.1:8788 and needed zero changes -- prediction/pickem_bridge.py
  # was the thing listening there, and is now stopped (its "algo - bridge"
  # scheduled task disabled so it doesn't relaunch and fight Bandit for the
  # port on next logon). :board_live, :relay_port now defaults to the real
  # 8788, not the old 8791 shadow port this ran on while board.db/account
  # writes were still being built and verified inert.
  #
  # Disclosed, accepted regression from this cutover: BoardLive.Relay does
  # NOT port shared/identity.py or shared/accountstore.py's full column set
  # (see BoardLive.Relay.Store's moduledoc) -- player_id/game_id resolution
  # and several entries columns (payout_ladder, pick_protection,
  # is_perfect_lineup, promo_tag, first_settled_at, cashed_out_at, leg_ids,
  # entry_legs, transactions) go permanently nil for any row first captured
  # from here on, since Python's bridge is no longer running to fill them
  # in. Matching (BoardLive.Board/Matcher) never read player_id/game_id, so
  # this doesn't affect the board; it affects downstream consumers of those
  # specific columns (analytics/backtesting) for future data.
  #
  # Gated on the same :start_archive flag as everything else file-writing --
  # `mix test`'s synthetic env has no reason to bind a real port either.
  defp relay_children do
    if Application.get_env(:board_live, :start_archive, true) do
      port = Application.get_env(:board_live, :relay_port, 8788)

      bandit_spec =
        Supervisor.child_spec(
          {Bandit, plug: BoardLive.Relay.Plug, port: port, ip: {127, 0, 0, 1}},
          id: BoardLive.Relay.Bandit
        )

      [bandit_spec, BoardLive.Relay.Stats]
    else
      []
    end
  end
end
