"""Every read endpoint, served for real and checked for buried errors.

WHY THIS EXISTS
Two bugs shipped and sat for two iterations because the modules underneath
were tested and the PAGE was not. `_measured_block` called .get() on a
sqlite3.Row, raised, and served its own error fallback -- an empty tier list
and an `error` key nobody looked at. Every unit test still passed, because the
failure was in the assembly rather than in any part.

The endpoints swallow exceptions ON PURPOSE: a context block must never take a
page down. That is the right behaviour and it is exactly why a green suite
proved nothing. So this asserts on the SHAPE of the response -- no `error`
key, at any depth -- rather than on the absence of a traceback.

WHAT IS NOT HERE
Only side-effect-free reads. /api/refresh, /api/instruct, /api/ops and
/api/preflight act on the world, and /api/sport_markets spends ParlayAPI
credits; a smoke test that fires those is a smoke test nobody dares run.
"""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from batch_pickem import recommendations as recs
from prediction import pickem_ui as ui

# Read-only, no network, no credits. Each is a page the UI actually loads.
ROUTES = [
    "/api/health",
    "/api/performance?range=30d",
    "/api/account",
    "/api/lineups",
    "/api/live",
    "/api/recommendations",
]


@pytest.fixture(autouse=True)
def seeded():
    """Rows in every table these endpoints read.

    Not optional. On an empty database `_measured_block` iterates nothing, so
    the loop containing the sqlite3.Row bug never executes and the smoke test
    passes green on the very fault it exists to catch. A smoke test that only
    proves the empty case is a smoke test that proves almost nothing.
    """
    from shared import accountstore, db, outcomestore  # noqa: F401

    legs = []
    for i in range(60):
        for tier, sides, hit in (("standard", "under_or_over", i % 2 == 0),
                                 ("demon", "over", i % 11 == 0)):
            legs.append((f"{tier}{i}", f"mlb:2026-09-03:g{i}", f"pl{tier}{i}",
                         "hits", "MLB", f"P{i}", "NYY", "Hits", 0.5, tier,
                         1.0 if hit else 0.0, 1 if hit else 0,
                         "2026-09-03T23:00:00Z", "2026-09-03", sides))
    with db.write_lock:
        db.connect().executemany(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, league, player,
                 team, stat, line, tier, value, over_hit, is_push,
                 commence_time, game_date, wager_sides, board_seen_ts,
                 graded_ts)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,0,0)""", legs)
        db.connect().commit()

    accountstore.record_entries([{
        "id": f"e{i}", "type": "new_wager",
        "attributes": {"result": "won" if i % 3 else "lost", "parlay_count": 3,
                       "sport": "MLB", "game_mode": "prizepools",
                       "created_at": f"2026-08-{i % 28 + 1:02d}T13:00:00Z",
                       "amount_bet_cents": 1000,
                       "amount_won_cents": 6000 if i % 3 else 0,
                       "amount_to_win_cents": 6000,
                       "full_payout_multipliers": [[6.0], [3.0, 0, 0],
                                                   [1.5, 0, 0]]},
    } for i in range(30)])


@pytest.fixture()
def server(monkeypatch):
    """The real Handler on an ephemeral port, auth off.

    AUTH = None is the module's own "loopback, no token" state, so this is the
    same code path a local browser gets rather than a test-only branch.
    """
    monkeypatch.setattr(ui, "AUTH", None, raising=False)
    # Caches are module-level and would otherwise carry a block built against
    # a previous test's database.
    monkeypatch.setattr(recs, "_measured_cache", (None, 0.0))
    monkeypatch.setattr(recs, "_corr_cache", (None, 0.0))

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def get(base, path, timeout=120):
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def errors(node, path="") -> list[str]:
    """Every `error` key anywhere in the response, with its location.

    Depth matters: the bugs this catches do not surface at the top level. A
    context block reports its own failure in place and the page renders around
    it, which is correct for a browser and useless for a test that only reads
    the root.
    """
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            where = f"{path}.{k}" if path else k
            if k == "error" and v:
                found.append(f"{where} = {str(v)[:160]}")
            else:
                found += errors(v, where)
    elif isinstance(node, list):
        for i, v in enumerate(node[:20]):
            found += errors(v, f"{path}[{i}]")
    return found


@pytest.mark.parametrize("route", ROUTES)
def test_endpoint_returns_json_without_a_buried_error(server, route):
    status, body = get(server, route)
    assert status == 200
    found = errors(body)
    assert not found, f"{route} carries error(s): " + "; ".join(found)


def test_the_error_scan_would_actually_catch_one():
    """A test whose own detector is untested proves nothing.

    This is the exact shape the two shipped bugs produced: a nested block
    reporting its own failure while the response stays HTTP 200.
    """
    body = {"ok": 1, "measured": {"legs": 0, "tiers": [],
                                  "error": "AttributeError: 'sqlite3.Row' "
                                           "object has no attribute 'get'"}}
    found = errors(body)
    assert len(found) == 1
    assert found[0].startswith("measured.error")
    assert "sqlite3.Row" in found[0]


def test_an_empty_error_key_is_not_a_failure():
    """Blocks set error to None or "" on the happy path."""
    assert errors({"a": {"error": None}, "b": {"error": ""}}) == []


def test_a_stack_never_doubles_up_on_one_player():
    """`stacked` must mean distinct players on one team.

    The board carries several stats per hitter, so taking the first n-1 rows
    of a team could return two legs on one player. That is a same_player pair,
    and standard tier has no licence to price stat-pair detail -- so it is a
    shape the engine cannot value and therefore should not offer.
    """
    clears = [
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": "Hits", "prob": 0.55, "tier": "standard"},
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": "Total Bases", "prob": 0.54, "tier": "standard"},
        {"player": "B", "player_id": "p2", "team": "NYY", "league": "MLB",
         "stat": "Runs", "prob": 0.53, "tier": "standard"},
        {"player": "C", "player_id": "p3", "team": "BOS", "league": "MLB",
         "stat": "Hits", "prob": 0.52, "tier": "standard"},
    ]
    legs = recs._pick_stacked(clears, 3)
    ids = [x["player_id"] for x in legs]
    assert len(ids) == len(set(ids)), f"same player twice: {ids}"
    assert len(legs) == 3
    assert {x["team"] for x in legs} == {"NYY", "BOS"}


def test_a_team_without_enough_distinct_players_cannot_fill_a_stack():
    """Six legs across two players is not a four-stack."""
    clears = [
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": s, "prob": 0.55, "tier": "standard"}
        for s in ("Hits", "Total Bases", "Runs")
    ] + [
        {"player": "B", "player_id": "p2", "team": "NYY", "league": "MLB",
         "stat": s, "prob": 0.54, "tier": "standard"}
        for s in ("Hits", "Runs")
    ] + [
        {"player": "C", "player_id": "p3", "team": "BOS", "league": "MLB",
         "stat": "Hits", "prob": 0.52, "tier": "standard"},
    ]
    assert recs._pick_stacked(clears, 4) == []      # needs 3 distinct on a team
    assert len(recs._pick_stacked(clears, 3)) == 3  # 2 distinct + 1 elsewhere


def test_every_listed_route_is_actually_handled(server):
    """A typo'd route would 404 and the loop above would still pass on the
    remaining four, so the list is checked against the server."""
    for route in ROUTES:
        try:
            status, _ = get(server, route)
        except urllib.error.HTTPError as e:  # pragma: no cover - diagnostic
            pytest.fail(f"{route} -> HTTP {e.code}")
        assert status == 200, route
