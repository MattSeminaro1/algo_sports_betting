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

# BoardLive.Archive writes to the real data/events directory on every
# match -- and dashboard_live_test.exs's own tests broadcast synthetic
# matches to prove the LiveView wire works. Without this, running the test
# suite would write test fixtures into the project's real data directory.
config :board_live, :start_archive, false

# NO DEBOUNCE IN TESTS. The Recommendations tab recomputes its pool at most
# once every 5 seconds in production, because ranking ~1,200 props is real
# work and this page re-renders several times a second. A test broadcasts a
# match and renders on the next line, so any debounce at all makes the
# assertion depend on wall-clock timing -- the definition of a flake.
config :board_live, :rec_refresh_ms, 0

# BoardLive.Health makes real outbound HTTP requests to the dead man's switch
# on a timer. Left running, the test suite would ping it from CI and report a
# system as alive that is not running at all -- monitoring that lies in the
# reassuring direction. snapshot/0 stays fully testable; only the pinger stops.
config :board_live, :start_health_monitor, false

# BoardLive.Performance.Watcher polls the real data/board.db every second;
# tests start their own against a scratch database instead.
config :board_live, :start_performance_watcher, false

# The Performance tab's "Run check now" button starts a real Task Scheduler
# job that opens a headed Chrome against the real PrizePicks account. Tests
# that click it install a fake runner; this is the backstop for one that
# forgets -- a task name that cannot exist, so schtasks fails harmlessly.
config :board_live, :reconcile_task, "board_live test -- no such task"

# DashboardLive buffers stream updates and renders them 4x a second, so a
# broadcast is NOT visible in the next render/1. That throttle exists because
# 153 quotes/sec was 153 DOM patches/sec in the browser -- but a test asserting
# "this tick appears" should not have to wait 250ms or race a timer. Off here;
# the buffering path has its own explicit test that drives :flush_stream.
config :board_live, :buffer_stream_updates, false

# BoardLive.Notify would otherwise send a REAL ntfy push to a REAL phone:
# :repo_root points at the real repo here, so LocalConfig reads the real
# config.local.json and finds the real topic. A test that clicks "Push top 3"
# would notify the owner, and would still pass -- so the suite would never
# reveal it. Same reasoning as :start_health_monitor above.
config :board_live, :push_notifications, false

# BoardLive.Recommendations.Pusher subscribes to the match topic and persists
# its schedule to data/pusher_settings.json under the REAL repo root. Its
# callbacks are plain functions, tested directly rather than by running it.
config :board_live, :start_recommendation_pusher, false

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
