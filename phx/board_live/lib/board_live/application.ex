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
end
