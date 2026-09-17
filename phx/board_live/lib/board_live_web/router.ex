defmodule BoardLiveWeb.Router do
  use BoardLiveWeb, :router

  pipeline :browser do
    plug :accepts, ["html"]
    plug :fetch_session
    plug :fetch_live_flash
    plug :put_root_layout, html: {BoardLiveWeb.Layouts, :root}
    plug :protect_from_forgery
    plug :put_secure_browser_headers
    # Who tailscale serve says is asking; gates the Control tab's agent
    # instructions. See BoardLiveWeb.TailscaleIdentity.
    plug BoardLiveWeb.TailscaleIdentity
  end

  pipeline :api do
    plug :accepts, ["json"]
  end

  scope "/", BoardLiveWeb do
    pipe_through :browser

    live "/", DashboardLive
  end

  # The app reporting on ITSELF, for something outside to judge.
  #
  # Deliberately the only thing under /api. board_live holds the ground truth
  # nothing else can see -- per-sport socket state and, above all, how long it
  # has been since a frame arrived -- but it must not be the thing that decides
  # to alert: a process cannot report its own absence. So it reports, and
  # run/watchdog.py judges. That split is the same one watchdog.py's own
  # docstring argues for.
  #
  # No auth, and that is a considered choice rather than an oversight: the
  # endpoint binds loopback only (see config/runtime.exs), exposes no secrets
  # and no board data, and is reachable from off-box solely through
  # `tailscale serve`, which is already the authentication boundary for
  # everything else on this machine.
  scope "/api", BoardLiveWeb do
    pipe_through :api

    get "/health", HealthController, :index
  end

  # Enable LiveDashboard in development
  if Application.compile_env(:board_live, :dev_routes) do
    # If you want to use the LiveDashboard in production, you should put
    # it behind authentication and allow only admins to access it.
    # If your application does not have an admins-only section yet,
    # you can use Plug.BasicAuth to set up some basic authentication
    # as long as you are also using SSL (which you should anyway).
    import Phoenix.LiveDashboard.Router

    scope "/dev" do
      pipe_through :browser

      live_dashboard "/dashboard", metrics: BoardLiveWeb.Telemetry
    end
  end
end
