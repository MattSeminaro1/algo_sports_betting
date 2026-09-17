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

# The agent daemon RUNS whatever lands in the real data/board.db jobs table
# -- unattended, committing and pushing. Tests must never reach it: point
# the queue and its log at paths that cannot exist. Tests that exercise
# BoardLive.Ops.Jobs set a scratch database explicitly.
config :board_live, :jobs_db_path, "board_live test -- no such db/board.db"
config :board_live, :agent_daemon_log_path, "board_live test -- no such log/agent_daemon.log"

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
