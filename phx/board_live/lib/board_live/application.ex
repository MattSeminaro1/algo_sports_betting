defmodule BoardLive.Application do
  # See https://elixir.hexdocs.pm/Application.html
  # for more information on OTP Applications
  @moduledoc false

  use Application

  @impl true
  def start(_type, _args) do
    children = [
      BoardLiveWeb.Telemetry,
      {DNSCluster, query: Application.get_env(:board_live, :dns_cluster_query) || :ignore},
      {Phoenix.PubSub, name: BoardLive.PubSub},
      BoardLive.Replay,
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
end
