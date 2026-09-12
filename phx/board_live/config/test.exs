import Config

# We don't run a server during test. If one is required,
# you can enable the server option below.
config :board_live, BoardLiveWeb.Endpoint,
  http: [ip: {127, 0, 0, 1}, port: 4002],
  secret_key_base: "Dag3TozdhQfWLGOUyv+0v2OKrOWjd4DQ4DdxL+clojYZ+KfN7xR3LLf2v0akTnHd",
  server: false

# Never open real websockets in the test suite -- BoardLive.ParlaySocket
# connects to a real, capped, paid external endpoint. A test run doing that
# every time would be slow, flaky against network availability, and could
# burn a connection slot against the live cap for no reason a test needs.
# ParlayProtocol (the pure logic) is still fully tested; only the live
# socket itself is skipped here. Checked via Application.get_env, not
# Mix.env/0 -- Mix isn't available at runtime in a compiled release.
config :board_live, :start_parlay_stream, false

# Print only warnings and errors during test
config :logger, level: :warning

# Initialize plugs at runtime for faster test compilation
config :phoenix, :plug_init_mode, :runtime

# Enable helpful, but potentially expensive runtime checks
config :phoenix_live_view,
  enable_expensive_runtime_checks: true

# Sort query params output of verified routes for robust url comparisons
config :phoenix,
  sort_verified_routes_query_params: true
