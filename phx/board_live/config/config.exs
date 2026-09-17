# This file is responsible for configuring your application
# and its dependencies with the aid of the Config module.
#
# This configuration file is loaded before any dependency and
# is restricted to this project.

# General application configuration
import Config

config :board_live,
  generators: [timestamp_type: :utc_datetime]

# The Python app's repo root -- this Phoenix project lives at <repo>/phx/board_live,
# so data/events (the event log run/stream.py writes) is three levels up.
# BoardLive.Replay reads real captured quotes from there instead of the live
# ParlayAPI socket, which is the whole point: zero risk to the production
# "algo - stream" collector or its one-subscription-per-key limit.
config :board_live, :repo_root, Path.expand("../../..", __DIR__)

# Tailnet logins allowed to queue agent-daemon work from the Control tab.
# Empty = nobody. Set at runtime from OPS_ALLOWED_LOGINS (config/runtime.exs).
config :board_live, :ops_allowed_logins, []

# Windows dev boxes can't symlink assets/node_modules without an elevated
# shell; harmless without colocated hooks, so just silence it here rather
# than in one env file at a time.
config :phoenix_live_view, :colocated_assets, disable_symlink_warning: true

# Configure the endpoint
config :board_live, BoardLiveWeb.Endpoint,
  url: [host: "localhost"],
  adapter: Bandit.PhoenixAdapter,
  render_errors: [
    formats: [html: BoardLiveWeb.ErrorHTML, json: BoardLiveWeb.ErrorJSON],
    layout: false
  ],
  pubsub_server: BoardLive.PubSub,
  live_view: [signing_salt: "GsGRk+G+"]

# Configure LiveView
config :phoenix_live_view,
  # the attribute set on all root tags. Used for Phoenix.LiveView.ColocatedCSS.
  root_tag_attribute: "phx-r"

# Configure esbuild (the version is required)
config :esbuild,
  version: "0.25.4",
  board_live: [
    args:
      ~w(js/app.js --bundle --target=es2022 --outdir=../priv/static/assets/js --external:/fonts/* --external:/images/* --alias:@=.),
    cd: Path.expand("../assets", __DIR__),
    env: %{"NODE_PATH" => [Path.expand("../deps", __DIR__), Mix.Project.build_path()]}
  ]

# Configure tailwind (the version is required)
config :tailwind,
  version: "4.3.0",
  board_live: [
    args: ~w(
      --input=assets/css/app.css
      --output=priv/static/assets/css/app.css
    ),
    cd: Path.expand("..", __DIR__),
    env: %{"NODE_PATH" => [Path.expand("../deps", __DIR__), Mix.Project.build_path()]}
  ]

# Configure Elixir's Logger
config :logger, :default_formatter,
  format: "$time $metadata[$level] $message\n",
  metadata: [:request_id]

# Use Jason for JSON parsing in Phoenix
config :phoenix, :json_library, Jason

# Import environment specific config. This must remain at the bottom
# of this file so it overrides the configuration defined above.
import_config "#{config_env()}.exs"
