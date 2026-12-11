defmodule BoardLive.MixProject do
  use Mix.Project

  def project do
    [
      app: :board_live,
      version: "0.1.0",
      elixir: "~> 1.17",
      elixirc_paths: elixirc_paths(Mix.env()),
      start_permanent: Mix.env() == :prod,
      aliases: aliases(),
      deps: deps(),
      compilers: [:phoenix_live_view] ++ Mix.compilers(),
      listeners: [Phoenix.CodeReloader]
    ]
  end

  # Configuration for the OTP application.
  #
  # Type `mix help compile.app` for more information.
  def application do
    [
      mod: {BoardLive.Application, []},
      # :ssl explicitly -- ParlaySocket connects over wss:// (transport: :tls).
      # :inets for :httpc, which BoardLive.Health uses to ping the dead man's
      # switch. Both must be listed: a release only ships the applications it
      # is told about, so a missing one here is an app that boots fine in
      # `mix phx.server` and dies on the first call in production.
      extra_applications: [:logger, :runtime_tools, :ssl, :inets]
    ]
  end

  def cli do
    [
      preferred_envs: [precommit: :test]
    ]
  end

  # Specifies which paths to compile per environment.
  defp elixirc_paths(:test), do: ["lib", "test/support"]
  defp elixirc_paths(_), do: ["lib"]

  # Specifies your project dependencies.
  #
  # Type `mix help deps` for examples and options.
  defp deps do
    [
      {:phoenix, "~> 1.8.13"},
      {:phoenix_html, "~> 4.1"},
      {:phoenix_live_reload, "~> 1.2", only: :dev},
      {:phoenix_live_view, "~> 1.2.0"},
      {:lazy_html, ">= 0.1.0", only: :test},
      {:phoenix_live_dashboard, "~> 0.8.3"},
      {:esbuild, "~> 0.10", runtime: Mix.env() == :dev},
      {:tailwind, "~> 0.5", runtime: Mix.env() == :dev},
      {:heroicons,
       github: "tailwindlabs/heroicons",
       tag: "v2.2.0",
       sparse: "optimized",
       app: false,
       compile: false,
       depth: 1},
      {:daisyui,
       github: "saadeghi/daisyui",
       tag: "v5.5.20",
       sparse: "packages/bundle",
       app: false,
       compile: false,
       depth: 1},
      {:telemetry_metrics, "~> 1.0"},
      {:telemetry_poller, "~> 1.0"},
      {:gettext, "~> 1.0"},
      {:jason, "~> 1.2"},
      {:dns_cluster, "~> 0.2.0"},
      {:bandit, "~> 1.5"},
      # The real ParlayAPI live connection (BoardLive.ParlaySocket). websockex
      # was tried first but its own mix.exs uses charlist syntax Elixir 1.20
      # hard-rejects (not just warns on) -- unmaintained, doesn't compile.
      # :gun is what most current WS clients are built on anyway.
      {:gun, "~> 2.1"},
      # Read-only access to data/board.db (BoardLive.Performance) -- the same
      # SQLite database shared/accountstore.py already writes, same
      # read-what-Python-wrote principle as Board/Replay/History use for
      # their own files. WAL mode (which shared/db.py uses) explicitly
      # supports a second process reading concurrently with the writer.
      {:exqlite, "~> 0.40"}
    ]
  end

  # Aliases are shortcuts or tasks specific to the current project.
  # For example, to install project dependencies and perform other setup tasks, run:
  #
  #     $ mix setup
  #
  # See the documentation for `Mix` for more info on aliases.
  defp aliases do
    [
      setup: ["deps.get", "assets.setup", "assets.build"],
      "assets.setup": ["tailwind.install --if-missing", "esbuild.install --if-missing"],
      "assets.build": ["compile", "tailwind board_live", "esbuild board_live"],
      # "compile" FIRST, exactly as assets.build does. LiveView emits colocated
      # hooks and CSS into _build/<env>/phoenix-colocated during compilation,
      # and app.css imports them. Without it, the first prod build on a machine
      # fails with "Can't resolve 'phoenix-colocated/board_live/colocated.css'"
      # -- and only the first, because once _build/prod exists the stale copy
      # satisfies the import, so the bug hides the moment you retry.
      "assets.deploy": [
        "compile",
        "tailwind board_live --minify",
        "esbuild board_live --minify",
        "phx.digest"
      ],
      precommit: ["compile --warnings-as-errors", "deps.unlock --unused", "format", "test"]
    ]
  end
end
