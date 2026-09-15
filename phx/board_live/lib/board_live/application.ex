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
        BoardLive.Replay,
        BoardLive.Board,
        BoardLive.Matcher
      ] ++
        parlay_stream_children() ++
        archive_children() ++
        lake_maintenance_children() ++
        relay_children() ++
        [
          # Start to serve requests, typically the last entry
          BoardLiveWeb.Endpoint
        ]

    # See https://elixir.hexdocs.pm/Supervisor.html
    # for other strategies and supported options
    opts = [strategy: :one_for_one, name: BoardLive.Supervisor]
    Supervisor.start_link(children, opts)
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

  # Same reasoning as parlay_stream_children/0: gated on config so the test
  # suite's own synthetic {:matched, ...} broadcasts (dashboard_live_test.exs)
  # don't write real files into data/events.
  defp archive_children do
    if Application.get_env(:board_live, :start_archive, true) do
      [BoardLive.Archive]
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
