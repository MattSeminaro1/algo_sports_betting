defmodule BoardLive.Relay.Plug do
  @moduledoc """
  Upgrades every request on BoardLive.Relay's own Bandit listener to a
  BoardLive.Relay.Handler WebSocket connection -- there's exactly one
  purpose for this port, unlike BoardLiveWeb.Endpoint's router, so no
  path matching or other routes are needed.
  """
  @behaviour Plug

  @impl true
  def init(opts), do: opts

  @impl true
  def call(conn, _opts) do
    WebSockAdapter.upgrade(conn, BoardLive.Relay.Handler, [], timeout: 60_000)
  end
end
