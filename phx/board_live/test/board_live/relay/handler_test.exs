defmodule BoardLive.Relay.HandlerTest do
  @moduledoc """
  End-to-end: a real :gun client (the same library BoardLive.ParlaySocket
  uses, here playing the extension's role instead) connects to a REAL
  Bandit listener running BoardLive.Relay.Plug/Handler, sends the exact
  JSON shapes prediction/pickem_extension/relay.js sends, and asserts on
  the resulting files and BoardLive.Relay.Stats counters -- not a unit
  test of the handler's internals, a proof the whole wire actually works.

  `async: false`: BoardLive.Relay.Stats is a named singleton (mirroring
  every other Lake/Archive GenServer this session started directly in a
  test), so only one test file may run it at a time.
  """
  use ExUnit.Case, async: false

  setup do
    tmp =
      Path.join(System.tmp_dir!(), "board_live_relay_test_#{System.unique_integer([:positive])}")

    File.mkdir_p!(tmp)
    original_root = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)
    db_path = create_scratch_board_db(tmp)

    {:ok, stats_pid} = BoardLive.Relay.Stats.start_link([])
    port = 20_000 + :erlang.phash2(self(), 5000)

    {:ok, bandit_pid} =
      Bandit.start_link(plug: BoardLive.Relay.Plug, port: port, ip: {127, 0, 0, 1})

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original_root)
      # Found running the full suite (flaky, not every run): the scratch
      # board.db's SQLite connection from create_scratch_board_db/1 is
      # already closed by the time we get here, but the NIF resource
      # behind it isn't necessarily reclaimed yet -- same class of issue
      # BoardLive.SqliteTest's own leak-proof test hit and fixed the same
      # way. An explicit collect makes the file genuinely free to delete
      # on Windows instead of leaving it to however fast GC happens to
      # run on a given pass.
      :erlang.garbage_collect()
      File.rm_rf!(tmp)
      # A connection's own :terminate/2 (BoardLive.Relay.Handler) or Bandit
      # itself may already be tearing these down concurrently with this
      # callback (e.g. right after :gun.close/1) -- stopping an
      # already-exited process is a harmless race, not a real failure, so
      # it's caught rather than left to fail the test on cleanup alone.
      try do
        GenServer.stop(stats_pid)
      catch
        :exit, _ -> :ok
      end

      try do
        Supervisor.stop(bandit_pid)
      catch
        :exit, _ -> :ok
      end
    end)

    %{tmp: tmp, port: port, db_path: db_path}
  end

  defp create_scratch_board_db(tmp) do
    dir = Path.join(tmp, "data")
    File.mkdir_p!(dir)
    db_path = Path.join(dir, "board.db")
    {:ok, conn} = Exqlite.Sqlite3.open(db_path)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE board(
        projection_id TEXT PRIMARY KEY, player TEXT, player_key TEXT, team TEXT,
        league TEXT, stat TEXT, stat_key TEXT, line REAL, tier TEXT, status TEXT,
        start_time TEXT, is_promo INTEGER, source TEXT, updated REAL,
        player_id TEXT, game_id TEXT, wager_sides TEXT, flash_line REAL
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE account_snapshots(
        ts REAL PRIMARY KEY, credit_cents INTEGER, withdrawable_cents INTEGER,
        deposited_cents INTEGER, won_cents INTEGER, promo_cents INTEGER,
        n_entries INTEGER, entries_won INTEGER
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE entries(
        entry_id TEXT PRIMARY KEY, code TEXT, result TEXT, game_mode TEXT, sport TEXT,
        parlay_count INTEGER, amount_bet_cents INTEGER, amount_won_cents INTEGER,
        amount_to_win_cents INTEGER, created_at TEXT, updated_at TEXT, settled INTEGER,
        payout_ladder TEXT, pick_protection INTEGER, is_perfect_lineup INTEGER,
        promo_tag INTEGER, first_settled_at TEXT, cashed_out_at TEXT, leg_ids TEXT,
        source TEXT, raw TEXT, ingest_ts REAL, created_ts REAL
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE transactions(
        txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER, status TEXT,
        method TEXT, created_at TEXT, ts REAL, raw TEXT, ingest_ts REAL NOT NULL
      )
      """)

    Exqlite.Sqlite3.close(conn)
    db_path
  end

  defp connect(port) do
    {:ok, conn} = :gun.open(~c"127.0.0.1", port, %{transport: :tcp, protocols: [:http]})
    {:ok, :http} = :gun.await_up(conn)
    stream_ref = :gun.ws_upgrade(conn, "/")

    receive do
      {:gun_upgrade, ^conn, ^stream_ref, ["websocket"], _headers} -> :ok
    after
      2000 -> flunk("websocket upgrade timed out")
    end

    {conn, stream_ref}
  end

  defp send_frame({conn, stream_ref}, map) do
    :gun.ws_send(conn, stream_ref, {:text, JSON.encode!(map)})
  end

  # GenServer.call/2 forces the Stats GenServer's mailbox to have processed
  # everything sent before this call returns -- but the frame's own bump
  # is sent from the Handler's OWN process (a different sender than the
  # test process), so that ordering guarantee doesn't reach across it.
  # A short bounded poll is honest about that instead of pretending a
  # single flush call proves delivery.
  defp wait_until(fun, tries \\ 50) do
    cond do
      fun.() ->
        :ok

      tries <= 0 ->
        flunk("condition never became true")

      true ->
        Process.sleep(20)
        wait_until(fun, tries - 1)
    end
  end

  test "a heartbeat frame is counted and the client shows as connected", %{port: port} do
    conn = connect(port)
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{clients: 0}).clients == 1 end)

    send_frame(conn, %{kind: "hook_installed", url: "https://app.prizepicks.com/", wsHooked: true})

    wait_until(fn -> BoardLive.Relay.Stats.stats().heartbeats == 1 end)

    stats = BoardLive.Relay.Stats.stats()
    assert stats.heartbeats == 1
    assert stats.clients == 1
    assert stats.frames == 1

    :gun.close(elem(conn, 0))
  end

  test "a dom_slip frame is written to slip_latest.json and the dated jsonl", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)

    slip = %{
      kind: "dom_slip",
      n_side_tokens: 3,
      multiplier: 6.0,
      legs: [%{player: "Aaron Judge", stat: "Home Runs"}]
    }

    send_frame(conn, slip)
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{slips: 0}).slips == 1 end)

    latest_path = Path.join([tmp, "data/pickem_slips", "slip_latest.json"])
    wait_until(fn -> File.exists?(latest_path) end)

    decoded = latest_path |> File.read!() |> JSON.decode!()
    assert decoded["n_side_tokens"] == 3
    assert decoded["multiplier"] == 6.0

    date = Date.utc_today() |> Date.to_iso8601(:basic)
    dated_path = Path.join([tmp, "data/pickem_slips", "slips_#{date}.jsonl"])
    assert File.exists?(dated_path)
    [line] = dated_path |> File.read!() |> String.split("\n", trim: true)
    assert JSON.decode!(line)["kind"] == "dom_slip"

    :gun.close(elem(conn, 0))
  end

  test "an API-host frame is counted as api_frame and written to the raw capture", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)

    send_frame(conn, %{
      kind: "fetch",
      url: "https://api.prizepicks.com/projections?x=1",
      data: JSON.encode!(%{data: []})
    })

    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)
    assert BoardLive.Relay.Stats.stats().api_frames == 1

    capture_dir = Path.join(tmp, "data/pickem_capture")
    wait_until(fn -> File.dir?(capture_dir) and File.ls!(capture_dir) != [] end)
    [capture_file] = File.ls!(capture_dir)
    line = capture_dir |> Path.join(capture_file) |> File.read!()
    assert line =~ "api.prizepicks.com"

    :gun.close(elem(conn, 0))
  end

  test "an oversized body is stubbed out of the raw capture rather than written verbatim", %{
    tmp: tmp,
    port: port
  } do
    conn = connect(port)
    big = String.duplicate("x", 300_000)

    send_frame(conn, %{kind: "fetch", url: "https://api.prizepicks.com/projections", data: big})

    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

    capture_dir = Path.join(tmp, "data/pickem_capture")
    wait_until(fn -> File.dir?(capture_dir) and File.ls!(capture_dir) != [] end)
    [capture_file] = File.ls!(capture_dir)

    decoded =
      capture_dir |> Path.join(capture_file) |> File.read!() |> String.trim() |> JSON.decode!()

    assert decoded["data"] == ""
    assert decoded["body_omitted_bytes"] == 300_000

    :gun.close(elem(conn, 0))
  end

  test "an unparseable frame doesn't crash the connection", %{port: port} do
    {gun_pid, stream_ref} = connect(port)
    :gun.ws_send(gun_pid, stream_ref, {:text, "not json{{{"})
    conn = {gun_pid, stream_ref}
    wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{frames: 0}).frames == 1 end)

    stats = BoardLive.Relay.Stats.stats()
    assert stats.frames == 1
    assert Map.get(stats.by_kind, "unparseable") == 1

    :gun.close(elem(conn, 0))
  end

  describe "board/account writes" do
    test "a /projections frame upserts into board.db's board table", %{
      port: port,
      db_path: db_path
    } do
      conn = connect(port)

      body =
        JSON.encode!(%{
          "data" => [
            %{
              "id" => "p1",
              "attributes" => %{"line_score" => 0.5, "stat_type" => "Home Runs"},
              "relationships" => %{
                "new_player" => %{"data" => %{"type" => "new_player", "id" => "np1"}}
              }
            }
          ],
          "included" => [
            %{
              "type" => "new_player",
              "id" => "np1",
              "attributes" => %{"display_name" => "Aaron Judge", "team" => "NYY"}
            }
          ]
        })

      send_frame(conn, %{kind: "fetch", url: "https://api.prizepicks.com/projections", data: body})

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

      wait_until(fn ->
        BoardLive.Sqlite.query(db_path, "SELECT * FROM board", [], ~w(player)a) != []
      end)

      [row] =
        BoardLive.Sqlite.query(
          db_path,
          "SELECT player, source FROM board",
          [],
          ~w(player source)a
        )

      assert row.player == "Aaron Judge"
      assert row.source == "live"

      :gun.close(elem(conn, 0))
    end

    test "a /users/current frame writes an account_snapshots row", %{port: port, db_path: db_path} do
      conn = connect(port)

      body =
        JSON.encode!(%{
          "data" => %{"attributes" => %{"credit" => 100.0, "number_of_entries" => 5}}
        })

      send_frame(conn, %{
        kind: "fetch",
        url: "https://api.prizepicks.com/users/current",
        data: body
      })

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

      wait_until(fn ->
        BoardLive.Sqlite.query(db_path, "SELECT * FROM account_snapshots", [], ~w(ts)a) != []
      end)

      [row] =
        BoardLive.Sqlite.query(
          db_path,
          "SELECT credit_cents, n_entries FROM account_snapshots",
          [],
          ~w(credit_cents n_entries)a
        )

      assert row.credit_cents == 10000
      assert row.n_entries == 5

      :gun.close(elem(conn, 0))
    end

    test "a /v1/entries frame writes an entries row", %{port: port, db_path: db_path} do
      conn = connect(port)

      body =
        JSON.encode!(%{
          "data" => [
            %{
              "id" => "e1",
              "attributes" => %{
                "uuid" => "e1",
                "result" => "won",
                "amount_bet_cents" => 2000,
                "amount_won_cents" => 6000
              }
            }
          ]
        })

      send_frame(conn, %{kind: "fetch", url: "https://api.prizepicks.com/v1/entries", data: body})

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

      wait_until(fn ->
        BoardLive.Sqlite.query(db_path, "SELECT * FROM entries", [], ~w(entry_id)a) != []
      end)

      [row] =
        BoardLive.Sqlite.query(
          db_path,
          "SELECT entry_id, result, settled FROM entries",
          [],
          ~w(entry_id result settled)a
        )

      assert row.entry_id == "e1"
      assert row.result == "won"
      assert row.settled == 1

      :gun.close(elem(conn, 0))
    end

    test "a /member_transactions-shaped frame (list at top level) writes a deposit row", %{
      port: port,
      db_path: db_path
    } do
      conn = connect(port)

      # The real, never-URL-confirmed shape: a LIST at the top level, each
      # item wrapping its own row under "data" -- see
      # BoardLive.Relay.Transactions' moduledoc for why this can't just
      # match a URL the way /projections or /v1/entries can.
      body =
        JSON.encode!([
          %{
            "data" => %{
              "id" => "t1",
              "attributes" => %{
                "transaction_type" => "deposit",
                "amount_cents" => 5000,
                "created_at" => "2026-09-14T20:00:00.000-04:00"
              }
            }
          }
        ])

      send_frame(conn, %{
        kind: "fetch",
        url: "https://api.prizepicks.com/member_transactions?month=September&year=2026",
        data: body
      })

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

      wait_until(fn ->
        BoardLive.Sqlite.query(db_path, "SELECT * FROM transactions", [], ~w(txn_id)a) != []
      end)

      [row] =
        BoardLive.Sqlite.query(
          db_path,
          "SELECT txn_id, kind, amount_cents FROM transactions",
          [],
          ~w(txn_id kind amount_cents)a
        )

      assert row.txn_id == "t1"
      assert row.kind == "deposit"
      assert row.amount_cents == 5000

      :gun.close(elem(conn, 0))
    end

    test "a ledger-shaped frame under an UNRECOGNIZED url still writes via the body heuristic",
         %{port: port, db_path: db_path} do
      conn = connect(port)

      # A URL with none of TXN_HINTS' keywords -- must still be recognized
      # by looks_like_ledger?/1 (an amount key plus a direction word),
      # matching the never-observed-endpoint reality this heuristic
      # exists for.
      body =
        JSON.encode!(%{
          "data" => [
            %{
              "id" => "t2",
              "attributes" => %{
                "transaction_type" => "withdrawal",
                "amount_cents" => 3000,
                "created_at" => "2026-09-14T20:00:00.000-04:00"
              }
            }
          ]
        })

      send_frame(conn, %{
        kind: "fetch",
        url: "https://api.prizepicks.com/v2/unknown_endpoint_never_seen_before",
        data: body
      })

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)

      wait_until(fn ->
        BoardLive.Sqlite.query(db_path, "SELECT * FROM transactions", [], ~w(txn_id)a) != []
      end)

      [row] =
        BoardLive.Sqlite.query(
          db_path,
          "SELECT txn_id, kind, amount_cents FROM transactions",
          [],
          ~w(txn_id kind amount_cents)a
        )

      assert row.txn_id == "t2"
      assert row.kind == "withdrawal"

      :gun.close(elem(conn, 0))
    end

    test "a malformed API body doesn't crash the connection", %{port: port} do
      conn = connect(port)

      send_frame(conn, %{
        kind: "fetch",
        url: "https://api.prizepicks.com/projections",
        data: "not json{{{"
      })

      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{api_frames: 0}).api_frames == 1 end)
      # Still alive and responsive after the bad body -- a second, valid
      # frame proves the connection wasn't killed by the failure above.
      send_frame(conn, %{kind: "hook_installed"})
      wait_until(fn -> (BoardLive.Relay.Stats.stats() || %{heartbeats: 0}).heartbeats >= 1 end)

      :gun.close(elem(conn, 0))
    end
  end
end
