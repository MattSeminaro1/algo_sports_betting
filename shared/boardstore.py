"""The PrizePicks board in SQLite, shared by the bridge and the UI.

Replaces board_live.jsonl, which the bridge rewrote WHOLESALE on every
/projections frame the page made -- all 13,974 rows, because a handful moved.
Measured: 63ms and 4.3MB per write, which at two refreshes a minute is half a
gigabyte an hour of writing on a machine whose disk has hit zero twice.

An upsert writes only what changed: 9ms for a realistic 5% refresh, and the
file is half the size. Reads matter more still -- pricing does a player/stat
lookup per leg per side every three seconds, which was a full 4.3MB parse
whenever the file changed:

    parse whole jsonl        68.1 ms
    indexed sqlite query      0.277 ms      246x

WHY SQLITE AND NOT SOMETHING BIGGER
-----------------------------------
Write rate is 34 rows/s; SQLite does 849,000/s here. The as-of query that
guards against lookahead bias runs in 0.018ms against a million rows. A
time-series server would add a daemon, its own disk footprint and an ops burden
to solve a throughput problem that does not exist.

Not Parquet, for the reason shared/eventlog.py already records: it writes its
metadata footer on close, so a killed collector corrupts the whole file. WAL
mode loses at most the open transaction.

ONE TABLE, TWO SOURCES
----------------------
The scraped board and the live board carry the same projection_id, so they
share a table and a `source` column rather than being merged at read time by
two file parses. A live row naturally supersedes a scraped one because it is
written later.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from shared import db, leagues
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = db.DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS board(
    projection_id TEXT PRIMARY KEY,
    player        TEXT,
    player_key    TEXT,
    team          TEXT,
    league        TEXT,
    stat          TEXT,
    stat_key      TEXT,
    line          REAL,
    tier          TEXT,
    status        TEXT,
    start_time    TEXT,
    is_promo      INTEGER,
    source        TEXT,
    updated       REAL,
    -- Resolved once, here, so every downstream join is exact. NULL is allowed
    -- and normal: an ambiguous player, or a game whose schedule has not been
    -- synced yet. A NULL is a row that will not be graded; a WRONG id is a row
    -- graded against someone else, which nothing downstream could detect.
    -- New columns go at the END so db.ensure_column and CREATE TABLE agree on
    -- ordering for the positional INSERT below.
    player_id     TEXT,
    game_id       TEXT,
    -- Which sides the board allowed: 'over', 'under_or_over', or NULL when the
    -- payload omitted it. Without this, `over_hit` on a graded leg is the rate
    -- the OVER landed, which equals the rate YOUR BET landed only when the
    -- over was takeable. Demons split into two unrelated populations on it --
    -- over-only demons hit 9.1% and both-sides demons 27.7% -- so the tier's
    -- headline rate described neither half of itself.
    wager_sides   TEXT,
    -- The discounted line a flash sale offered, when one did. `is_promo` says
    -- a discount EXISTED; it does not say what it was, and the difference is
    -- everything: a flash is priced off the gap between `line` and this.
    --
    -- Without it there is no flash history at all, so the probability a flash
    -- leg hits can never be measured and daily.py falls back to
    -- FLASH_DEFAULT_PROB -- a hardcoded 0.75 that the reported EV is then
    -- arithmetic on. On 2026-09-08 the Alcaraz tennis flash (23.5 -> 16.5) was
    -- published at "+42% EV" derived entirely from that constant.
    --
    -- Flashes are rare and single-use, so the sample only ever grows by being
    -- captured as it happens. Nothing recovers the ones already missed.
    flash_line    REAL
);
-- Every lookup is by player and stat; the line then picks among the rows,
-- which is why it is the third column rather than a separate index.
CREATE INDEX IF NOT EXISTS ix_board_lookup ON board(player_key, stat_key, line);
CREATE INDEX IF NOT EXISTS ix_board_player ON board(player_key);
CREATE INDEX IF NOT EXISTS ix_board_updated ON board(updated);
"""

db.register(_SCHEMA)
# Live tables predate these columns; the schema above only describes a fresh
# database. See db.ensure_column.
db.ensure_column("board", "player_id", "TEXT")
db.ensure_column("board", "game_id", "TEXT")
db.ensure_column("board", "wager_sides", "TEXT")
db.ensure_column("board", "flash_line", "REAL")
db.connect().execute(
    "CREATE INDEX IF NOT EXISTS ix_board_ids ON board(player_id, game_id)")

# Connection handling, the PRAGMAs and the write lock moved to shared/db.py
# when quotes became the second table in this file. The reasoning that was here
# -- one connection per thread, WAL so readers never block the bridge's writes
# -- now lives there and is shared by every table.
_write_lock = db.write_lock


def _connect() -> sqlite3.Connection:
    return db.connect()


def _resolve_all(rows: list[dict]) -> dict:
    """{projection_id: (player_id, game_id)} for a batch, in two passes.

    TWO PASSES, AND THE ORDER MATTERS. A board row names the player's team with
    BOTH signals (player_team "MIA", player_team_name "Marlins") but names the
    opponent with only an abbreviation (`description` = "MIA"). So an
    abbreviation is findable only after some row has taught the crosswalk that
    pairing.

    Pass 1 resolves every player, which teaches every team on the slate. Pass 2
    then links games, by which point both sides of every matchup are known. Done
    in one pass instead, a Cubs row processed before any Marlins row could not
    find "MIA", and roughly half the board would go unlinked until the next
    scrape.

    Combo rows ("Justin Hagenman + Griffin Jax") resolve to no player: they
    name two people, so there is no single id they belong to.
    """
    from shared import identity

    players: dict[str, str | None] = {}
    for r in rows:
        pid = r.get("projection_id")
        player = r.get("player_display_name") or r.get("player")
        if pid is None or not player or r.get("player_combo"):
            continue
        players[str(pid)] = identity.resolve_player(
            "prizepicks", player, r.get("league"),
            team=r.get("player_team_name"), team_abbr=r.get("player_team"))

    out: dict[str, tuple] = {}
    for r in rows:
        pid = r.get("projection_id")
        if pid is None:
            continue
        pid = str(pid)
        game_id = None
        pp_game, opponent = r.get("game_id"), r.get("description")
        team = r.get("player_team") or r.get("team")
        start = r.get("start_time")
        league = r.get("league")

        # A SEASON TOTAL BELONGS TO NO GAME. NFLSZN and NBASZN survive
        # base_league() as NFL and NBA, so without this they would link to
        # whichever fixture happened to start at the right moment and carry a
        # season-long number into one game's worth of analysis.
        if leagues.is_season_league(league):
            out[pid] = (players.get(pid), None)
            continue

        # The opponent string often carries the MARKET as well ("ATL 1st
        # Half", "Team Liquid MAPS 1-2"), which matches no team. Applied to
        # every league, not just the period ones: esports carry map suffixes
        # while sitting under plain league names like CS2 and VAL, and only a
        # recognised trailing phrase is removed -- see leagues.base_opponent.
        opponent = leagues.base_opponent(opponent)

        if opponent and team and start:
            # PrizePicks puts a game_id on every projection, but boards scraped
            # before parse.py kept it have none, and not every league carries
            # one. The fallback is the matchup and start time with the two
            # teams SORTED -- both sides' rows then produce one key, so a Cubs
            # row and a Marlins row alias to the same game rather than two.
            key = str(pp_game) if pp_game else "{}/{}:{}".format(
                *sorted((str(team), str(opponent))), start)
            # THE BASE LEAGUE, because a period line is the SAME GAME.
            #
            # NFL1H, NFL1Q, WNBA1H and MLBLIVE are different MARKETS on a game
            # the schedule lists under NFL, WNBA and MLB -- run/sync_games.py
            # creates no game under a period name, so linking with the raw
            # league searched for games that cannot exist and every one of
            # those rows stayed unlinked. shared/leagues.py already drew this
            # distinction for streaming; the games dimension needs the same
            # one.
            game_id = identity.link_game(
                "prizepicks", key, leagues.base_league(league),
                start, team, opponent)
        out[pid] = (players.get(pid), game_id)
    return out


def _row_tuple(r: dict, source: str, ids: tuple = (None, None),
               observed_ts: float | None = None) -> tuple | None:
    """Flatten one board row. Returns None for rows we cannot key on."""
    pid = r.get("projection_id")
    player = r.get("player_display_name") or r.get("player")
    stat = r.get("stat_type")
    line = r.get("line_score")
    if pid is None or not player or not stat or line is None:
        return None
    return (
        str(pid), player, name_key(player),
        r.get("player_team") or r.get("team"),
        r.get("league"), stat, str(stat).strip().lower(), float(line),
        r.get("tier") or r.get("odds_type") or "standard",
        r.get("status"), r.get("start_time"),
        1 if r.get("is_promo") else 0, source,
        time.time() if observed_ts is None else float(observed_ts),
        ids[0], ids[1], _wager_sides(r), _flash_line(r),
    )


def _flash_line(r: dict) -> float | None:
    """The discounted line, or None when this row is not a flash.

    Read defensively because a flash is exactly the row you cannot re-fetch:
    the payload has carried the field as a number and as a string, and a value
    equal to the ordinary line is not a discount at all.
    """
    raw = r.get("flash_sale_line_score")
    if raw is None or raw == "":
        return None
    try:
        flash = float(raw)
    except (TypeError, ValueError):
        return None
    try:
        base = float(r.get("line_score"))
    except (TypeError, ValueError):
        return flash
    return None if flash == base else flash


def _wager_sides(r: dict) -> str | None:
    """Normalise allowed_wager_types to a stable, comparable string.

    The payload sends a list whose ORDER is not guaranteed, and an unordered
    pair written two ways is two buckets holding half a sample each -- the
    mistake already made once with stat pairs and once with mixed-sport
    labels. Sorted and joined, so 'over,under' and 'under,over' are one value.
    """
    v = r.get("allowed_wager_types")
    if v is None:
        return None
    if isinstance(v, str):
        v = [p.strip() for p in v.split(",")]
    parts = sorted({str(p).strip() for p in v if str(p).strip()})
    return ",".join(parts) or None


def upsert(rows, source: str = "live", observed_ts: float | None = None) -> int:
    """Insert or update board rows. Returns how many were written.

    `observed_ts` is WHEN THIS BOARD WAS SEEN, defaulting to now. It exists for
    backfill: importing a snapshot captured last Tuesday must stamp it last
    Tuesday, because `updated` is what every lookahead guard compares against.
    Stamped with now, a historical board claims we knew Tuesday's lines today
    -- which reads as knowing them AFTER the games, so the whole import
    silently grades to nothing (or, with the guard removed, to everything).
    """
    rows = list(rows)
    try:
        ids = _resolve_all(rows)
    except Exception:  # noqa: BLE001
        # Identity is an enrichment, not a gate. A resolver fault must never
        # cost a board row: the row is what pricing runs on, and the link can
        # be made on any later scrape.
        ids = {}
    vals = [t for t in (_row_tuple(r, source,
                                   ids.get(str(r.get("projection_id")),
                                           (None, None)), observed_ts)
                        for r in rows) if t]
    if not vals:
        return 0
    con = _connect()
    with _write_lock:
        con.executemany(
            """INSERT INTO board VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(projection_id) DO UPDATE SET
                 -- COALESCE like the ids below: a scrape whose payload omitted
                 -- the field must not erase what an earlier one recorded.
                 wager_sides=COALESCE(excluded.wager_sides, board.wager_sides),
                 player=excluded.player, player_key=excluded.player_key,
                 team=excluded.team, league=excluded.league,
                 stat=excluded.stat, stat_key=excluded.stat_key,
                 line=excluded.line, tier=excluded.tier,
                 status=excluded.status, start_time=excluded.start_time,
                 is_promo=excluded.is_promo, source=excluded.source,
                 updated=excluded.updated,
                 -- COALESCE, not overwrite: a later scrape that could not
                 -- resolve (schedule not synced yet, resolver hiccup) must not
                 -- erase an id an earlier one established.
                 player_id=COALESCE(excluded.player_id, board.player_id),
                 game_id=COALESCE(excluded.game_id, board.game_id),
                 -- COALESCE for the same reason, and it matters more here:
                 -- a flash is withdrawn when it sells out, so the very next
                 -- scrape carries the ordinary line again. Overwriting would
                 -- erase the discount minutes after seeing it, which is the
                 -- only moment it was ever visible.
                 flash_line=COALESCE(excluded.flash_line, board.flash_line)""",
            vals)
        con.commit()
    return len(vals)


def rows_for(player: str, stat: str) -> list[sqlite3.Row]:
    """Every board row for one player and stat, any line."""
    return _connect().execute(
        "SELECT * FROM board WHERE player_key=? AND stat_key=?",
        (name_key(player), (stat or "").strip().lower())).fetchall()


def row_for(player: str, stat: str, line: float | None = None):
    """The board row behind a leg: exact line if present, else the NEAREST.

    Nearest rather than first, because the fallback fires whenever a live line
    has drifted -- most of the time in play -- and taking the first row handed a
    drifted full-game leg back a first-half row, mislabelling the league.
    """
    rows = rows_for(player, stat)
    if not rows:
        return None
    if line is None:
        return rows[0]
    return min(rows, key=lambda r: abs((r["line"] or 0.0) - line))


def stats_for(player: str, line: float | None = None) -> set[str]:
    """Stat names on the board for a player, optionally at one exact line."""
    con = _connect()
    if line is None:
        q = con.execute("SELECT DISTINCT stat FROM board WHERE player_key=?",
                        (name_key(player),))
    else:
        q = con.execute(
            "SELECT DISTINCT stat FROM board WHERE player_key=? AND line=?",
            (name_key(player), float(line)))
    return {r["stat"] for r in q.fetchall() if r["stat"]}


def import_jsonl(path: Path, source: str,
                 observed_ts: float | None = None) -> int:
    """Load a board file into the store. Used for the daily scrape output.

    Defaults `observed_ts` to the FILE'S MTIME rather than now: that is when
    the board was actually captured, and it is the only honest answer when
    replaying a snapshot from data/raw. Re-importing last week's board with
    today's timestamp would claim we saw those lines after the games they
    describe had already finished.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    if observed_ts is None:
        try:
            observed_ts = path.stat().st_mtime
        except OSError:
            observed_ts = None
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return upsert(rows, source, observed_ts=observed_ts)


def stats() -> dict:
    con = _connect()
    r = con.execute(
        """SELECT COUNT(*) n, COUNT(DISTINCT player_key) players,
                  MAX(updated) newest FROM board""").fetchone()
    by_src = {x["source"]: x["n"] for x in con.execute(
        "SELECT source, COUNT(*) n FROM board GROUP BY source").fetchall()}
    return {"rows": r["n"], "players": r["players"],
            "newest_age_s": (time.time() - r["newest"]) if r["newest"] else None,
            "by_source": by_src, "db_mb": db.db_mb()}


def live_age_h() -> float | None:
    """Hours since the LIVE BRIDGE (the browser extension) last wrote a row.

    Separate from `stats()['newest_age_s']`, which blends both sources and so
    cannot answer "is the bridge itself doing anything" once a scrape has
    also run recently. The bridge refreshes whatever the user happens to be
    browsing, continuously and for free, while the daily scrape refreshes
    everything once. Neither makes the other redundant -- a check that trusts
    only one of them pages you for a board the other has actually been
    keeping current. See run.watchdog.check_board.
    """
    row = _connect().execute(
        "SELECT MAX(updated) FROM board WHERE source = 'live'").fetchone()
    return (time.time() - row[0]) / 3600.0 if row and row[0] else None


def prune(max_age_s: float = 36 * 3600) -> int:
    """Drop rows nothing has refreshed in a while.

    Projections disappear from the board when a game finishes, and without this
    the table would accumulate every projection ever seen. 36h keeps a full
    slate plus the next day's early postings.

    EXCEPT A POLLER ROW NOT YET GRADED, kept up to UNGRADED_KEEP_S. A
    scraped row deleted early comes back from `run.backfill`, which replays
    data/raw; a 'parlayapi' row has nothing to replay it from. Such a row
    stops being refreshed at kickoff, and settlement runs the next morning --
    so on 2026-10-14, when a reboot skipped every daily task, one more missed
    morning would have pruned a slate before it was graded. Spared only once
    status is 'removed', which no live reader shows (BoardLive.Board and
    parlay_board.live_rows both skip it), and only while linked to a game.
    """
    now = time.time()
    con = _connect()
    graded = con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                         "AND name = 'graded_legs'").fetchone()
    spare = ("" if not graded else
             " AND NOT (source = 'parlayapi' AND status = 'removed' "
             "AND game_id IS NOT NULL AND updated >= ? AND projection_id "
             "NOT IN (SELECT projection_id FROM graded_legs))")
    args = (now - max_age_s,) + ((now - UNGRADED_KEEP_S,) if graded else ())
    with _write_lock:
        cur = con.execute("DELETE FROM board WHERE updated < ?" + spare, args)
        con.commit()
    return cur.rowcount


UNGRADED_KEEP_S = 7 * 86400


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    # One-shot migration / inspection.
    live = ROOT / "data" / "pickem_live" / "board_live.jsonl"
    snap = ROOT / "data" / "board_latest.jsonl"
    if "--import" in sys.argv:
        print(f"scrape  -> {import_jsonl(snap, 'scrape')} rows")
        print(f"live    -> {import_jsonl(live, 'live')} rows")
        print(f"pruned  -> {prune()} stale rows")
    print(json.dumps(stats(), indent=2))
