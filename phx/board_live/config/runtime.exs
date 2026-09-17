import Config

# config/runtime.exs is executed for all environments, including
# during releases. It is executed after compilation and before the
# system starts, so it is typically used to load production configuration
# and secrets from environment variables or elsewhere. Do not define
# any compile-time configuration in here, as it won't be applied.
# The block below contains prod specific runtime configuration.

# ## Using releases
#
# If you use `mix release`, you need to explicitly enable the server
# by passing the PHX_SERVER=true when you start it:
#
#     PHX_SERVER=true bin/board_live start
#
# Alternatively, you can use `mix phx.gen.release` to generate a `bin/server`
# script that automatically sets the env var above.
if System.get_env("PHX_SERVER") do
  config :board_live, BoardLiveWeb.Endpoint, server: true
end

config :board_live, BoardLiveWeb.Endpoint,
  http: [port: String.to_integer(System.get_env("PORT", "4000"))]

# WHERE THE PYTHON REPO IS, overridable at runtime.
#
# config.exs sets :repo_root from `Path.expand("../../..", __DIR__)`, which is
# resolved AT COMPILE TIME. In `mix phx.server` that is the truth. In a
# RELEASE it is whatever the path happened to be on the machine that built it,
# baked into the .beam -- and this app's entire job is reading and writing
# files under that root (data/events, data/board.db). A release built in one
# directory and run from another would come up perfectly healthy while
# archiving into a path nobody reads.
#
# It happens to be correct here, because this box builds and runs in the same
# place. Setting it explicitly on the service is what stops that from being a
# coincidence.
if repo_root = System.get_env("REPO_ROOT") do
  config :board_live, :repo_root, repo_root
end

if config_env() == :dev do
  # Reload browser tabs when matching files change.
  config :board_live, BoardLiveWeb.Endpoint,
    live_reload: [
      web_console_logger: true,
      patterns: [
        # Static assets, except user uploads
        ~r"priv/static/(?!uploads/).*\.(js|css|png|jpeg|jpg|gif|svg)$"E,
        # Gettext translations
        ~r"priv/gettext/.*\.po$"E,
        # Router, Controllers, LiveViews and LiveComponents
        ~r"lib/board_live_web/router\.ex$"E,
        ~r"lib/board_live_web/(controllers|live|components)/.*\.(ex|heex)$"E
      ]
    ]
end

if config_env() == :prod do
  # The secret key base is used to sign/encrypt cookies and other secrets.
  # A default value is used in config/dev.exs and config/test.exs but you
  # want to use a different value for prod and you most likely don't want
  # to check this value into version control, so we use an environment
  # variable instead.
  secret_key_base =
    System.get_env("SECRET_KEY_BASE") ||
      raise """
      environment variable SECRET_KEY_BASE is missing.
      You can generate one by calling: mix phx.gen.secret
      """

  host = System.get_env("PHX_HOST") || "example.com"

  config :board_live, :dns_cluster_query, System.get_env("DNS_CLUSTER_QUERY")

  config :board_live, BoardLiveWeb.Endpoint,
    url: [host: host, port: 443, scheme: "https"],
    # LOOPBACK MUST BE ALLOWED, NOT JUST THE TAILNET NAME.
    #
    # check_origin defaults to "must match :url host", which here is the
    # tailscale hostname -- so opening the dashboard at http://127.0.0.1:4000
    # served the PAGE fine (plain HTTP 200) and then REJECTED the LiveView
    # websocket. The result is the worst kind of broken: a dashboard that
    # renders, looks alive, and never updates, while the browser retries the
    # socket in a loop. Measured on the night of 2026-09-16: 4,842 "Could not
    # check origin" errors and 4,835 matching :econnaborted terminations in
    # about an hour, from one local tab.
    #
    # An explicit list rather than `false`: this endpoint binds loopback and is
    # reached from outside only through `tailscale serve`, so these four are
    # every origin that can legitimately reach it, and turning the check off
    # entirely would discard a real protection for no extra reach.
    check_origin: [
      "https://#{host}",
      "http://#{host}",
      "http://127.0.0.1:#{System.get_env("PORT", "4000")}",
      "http://localhost:#{System.get_env("PORT", "4000")}"
    ],
    http: [
      # LOOPBACK, NOT ALL INTERFACES -- the generated default here was
      # `ip: {0, 0, 0, 0, 0, 0, 0, 0}`, and shipping that unchanged is how a
      # prod release would have QUIETLY WIDENED this box's exposure. Every
      # other service on this machine binds 127.0.0.1 and is reached over
      # `tailscale serve`, which terminates TLS on the tailnet and proxies to
      # loopback (install_tasks.ps1 says the same thing about the UI's bind).
      # Binding all interfaces would have put an unauthenticated dashboard on
      # the LAN, which is exactly the thing that arrangement exists to avoid.
      #
      # The dev bind is {127, 0, 0, 1} too, so this also keeps "what the
      # release does" and "what `mix phx.server` does" the same shape -- a
      # difference only in reachability would be found the hard way.
      ip: {127, 0, 0, 1}
    ],
    secret_key_base: secret_key_base

  # ## SSL Support
  #
  # To get SSL working, you will need to add the `https` key
  # to your endpoint configuration:
  #
  #     config :board_live, BoardLiveWeb.Endpoint,
  #       https: [
  #         ...,
  #         port: 443,
  #         cipher_suite: :strong,
  #         keyfile: System.get_env("SOME_APP_SSL_KEY_PATH"),
  #         certfile: System.get_env("SOME_APP_SSL_CERT_PATH")
  #       ]
  #
  # The `cipher_suite` is set to `:strong` to support only the
  # latest and more secure SSL ciphers. This means old browsers
  # and clients may not be supported. You can set it to
  # `:compatible` for wider support.
  #
  # `:keyfile` and `:certfile` expect an absolute path to the key
  # and cert in disk or a relative path inside priv, for example
  # "priv/ssl/server.key". For all supported SSL configuration
  # options, see https://plug.hexdocs.pm/Plug.SSL.html#configure/1
  #
  # We also recommend setting `force_ssl` in your config/prod.exs,
  # ensuring no data is ever sent via http, always redirecting to https:
  #
  #     config :board_live, BoardLiveWeb.Endpoint,
  #       force_ssl: [hsts: true]
  #
  # Check `Plug.SSL` for all available options in `force_ssl`.
end
