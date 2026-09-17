defmodule BoardLiveWeb.TailscaleIdentity do
  @moduledoc """
  Who is on the other end, according to `tailscale serve`.

  The app has no login of its own: it binds loopback and is reached off-box
  only through `tailscale serve`, which proxies to it and sets
  `Tailscale-User-Login` to the tailnet user making the request (stripping any
  copy the client sent, so a browser cannot forge it). That is enough to see
  the dashboard. It is NOT enough to queue work for the agent daemon, which
  commits to main and pushes unattended -- the Python UI kept that behind a
  paired-device token, and this keeps it behind a specific tailnet identity.

  This plug copies the header into the session on every browser request
  (and deletes it when absent, so a session cookie from a proxied visit
  cannot carry authority into a direct loopback one). DashboardLive reads it
  at mount. `authorized?/1` checks it against `:ops_allowed_logins`, set from
  the OPS_ALLOWED_LOGINS environment variable (config/runtime.exs). Empty
  list -- the default -- means nobody: fail closed.
  """
  @behaviour Plug
  import Plug.Conn

  @header "tailscale-user-login"
  @session_key "tailscale_login"

  def session_key, do: @session_key

  @impl true
  def init(opts), do: opts

  @impl true
  def call(conn, _opts) do
    case get_req_header(conn, @header) do
      [login | _] when login != "" -> put_session(conn, @session_key, login)
      _ -> delete_session(conn, @session_key)
    end
  end

  @doc "True only for a non-empty login listed in :ops_allowed_logins."
  def authorized?(login) when is_binary(login) and login != "" do
    login in Application.get_env(:board_live, :ops_allowed_logins, [])
  end

  def authorized?(_), do: false
end
