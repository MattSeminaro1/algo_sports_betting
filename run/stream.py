"""Headless ParlayAPI collector: every quote, into the append-only event log.

    python -m run.stream                                  # default sports
    python -m run.stream --sports baseball_mlb,americanfootball_nfl
    python -m run.stream --hours 8
    python -m run.stream --list                            # what is in season

Deliberately NOT part of run.collect. That one wires Kalshi and the DKeX
browser bridge together and needs a Kalshi private key and an open Chrome tab;
this needs an API key and a disk. Keeping them apart is what lets this run on a
free-tier VM with nothing else installed.

WHY THIS EXISTS
---------------
`quotes` in board.db is CURRENT STATE: one row per (player, market, line, book),
upserted. Every price change overwrites the one before it, so the question every
backtest asks -- "what were the books saying at 18:42?" -- has no answer.

Streaming data is write-once-or-lose-forever. ParlayAPI's historical endpoints
carry game-level closing lines (a few thousand rows per season, moneyline and
totals); player-prop tick history is not among them at any price. An hour not
captured is an hour that can never be recovered.

IT LOGS THE DFS BOOKS TOO, ON PURPOSE
-------------------------------------
`pickem_ui` drops PrizePicks, Pick6 and anything flagged is_dfs_flat_payout
before a quote reaches the pricing store. That is right for PRICING -- valuing a
PrizePicks line against a PrizePicks line is circular -- but it is a pricing
decision, and applying it on the capture path throws away the other half of
every future backtest. The PrizePicks line at 18:42 is exactly what the book
price at 18:42 has to be compared against.

So: nothing is filtered here. Filtering belongs where the data is USED.

MEASURED, 2026-09-03 23:00 (MLB finished, NFL pre-slate): a 2-minute run logged
6,637 quotes across 22 books. `sleeper` -- a DFS pick'em -- came through at
2,421 rows, but `prizepicks` did not appear at all, and no row carried
is_dfs_flat_payout. So the hope that one stream carries both sides is NOT yet
proven: PrizePicks is an active source on /bookmakers with a props endpoint,
and it sent nothing at this hour. Re-check during a live slate before relying
on it; if PrizePicks stays absent, the board scrape remains the only source of
the line side and the two have to be joined by timestamp.

DO NOT HAND-RUN THIS WHILE THE SERVICE IS UP
--------------------------------------------
One subscription per (API key, sport). A second collector on the same key gets
close code 1013 "Current snapshot unavailable. Reconnect to reconcile." on
every sport the first one already holds, reconnects, and is refused again --
so it reports those sports as capturing nothing while the SERVICE is capturing
them perfectly well.

Measured 2026-09-07: a hand-run alongside `algo - stream` reported seven sports
"CAPTURED NOTHING", including baseball_mlb -- while the event log showed the
service banking 17,249 MLB prop rows in the same half hour. The reaping is also
slow: the server only notices a dead client on its ~30s heartbeat timeout, so
even back-to-back hand-runs contend with their own previous sockets.

To diagnose a sport for real: stop `algo - stream` first, or accept that every
1013 you see is your own other connection.

RUNS ANYWHERE
-------------
No browser, no DataDome, no residential IP, no PrizePicks session. A websocket
and a key. That makes it the one piece of this system that can sit on a
free-tier VM and keep banking history while the laptop is off.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import shutil
import sys
import time
from pathlib import Path

from batch_pickem.league_markets import LEAGUES as _LEAGUES
from prediction.parlay_ws import ParlayWS
from shared.bus import Bus
from shared.envelope import HEARTBEAT, QUOTE
from shared.eventlog import EventLog

ROOT = Path(__file__).resolve().parent.parent
BOARD_PATH = ROOT / "data" / "board_latest.jsonl"

# Fallback only, used when the board cannot be read. The live set is computed
# by sports_for_board() -- see below -- because a hardcoded four was streaming
# MLB and NFL while TENNIS (785 board rows), CS2 (400) and UFC sat uncaptured.
DEFAULT_SPORTS = ("baseball_mlb", "americanfootball_nfl",
                  "americanfootball_ncaaf", "basketball_nba")

# Board league (period suffix already stripped) -> ParlayAPI sport key.
#
# Probed against the live /sports catalogue on 2026-09-07: 402 active sports.
# A None is a league the FEED does not carry, recorded with its reason so the
# same probe is not run twice -- the same discipline league_markets.py keeps
# for leagues with no book reference.
# Capture is a superset of pricing: the seven priced leagues come FROM
# league_markets.LEAGUES rather than being restated here (this file would have
# been the third copy of that mapping), and the rest are leagues worth banking
# history for even though nothing can price them yet.
STREAM_SPORT_KEY: dict[str, str | None] = {
    lg: cfg["sport_key"] for lg, cfg in _LEAGUES.items() if cfg.get("sport_key")
}
STREAM_SPORT_KEY.update({
    # Roll-up keys ("all competitions"), which is what the board means by these
    # names. 189 upcoming tennis events against 39 per-tour keys.
    "TENNIS": "tennis",
    "UFC": "mma_ufc",
    "BOXING": "boxing_boxing",
    # UPPERCASE keys throughout: base_league() upper-cases, so the board's
    # "LoL" arrives here as "LOL" and a mixed-case key silently misses.
    "CS2": "esports_cs2",
    "LOL": "esports_lol",
    "VAL": "esports_valorant",
    "KBO": "baseball_korea_professional_baseball",
    "NPB": "baseball_npb",

    # --- resolved per competition, not by a single key: see SPLIT_LEAGUES ---
    "SOCCER": None,
    "FIBA": None,
    "CRICKET": None,

    # --- carried by the board, genuinely not streamable ---
    # No darts key of any kind in the 402-sport catalogue. Not a mapping gap.
    "DARTS": None,
})

# Leagues the BOARD treats as one and the FEED splits into competitions.
#
# The board says SOCCER; the feed has 297 active soccer_* keys and no roll-up.
# Mapping cannot bridge that, so these are resolved by EVIDENCE instead: probe
# each candidate competition's /events (0 credits), and keep the ones whose
# team names actually appear on our board. Measured 2026-09-07 -- the board's
# 97 distinct SOCCER team names matched 29 competitions, led by the Champions
# League (21 teams), the Saudi Pro League (11) and the UEFA Youth League (10).
#
# The value: SOCCER is 9,482 board rows, the single largest league we carry,
# and it was contributing nothing.
SPLIT_LEAGUES: dict[str, str] = {
    "SOCCER": "soccer",
    "TENNIS": "tennis",
    "LOL": "esports_league",
    "VAL": "esports_val",
    "CRICKET": "cricket",
    "FIBA": "basketball_fiba",
}

# One shared team name is a coincidence -- "barcelona" appears in a dozen
# competitions across three continents. Two is a competition.
MIN_TEAM_OVERLAP = 2
# Per split league, so one sprawling sport cannot consume the whole budget.
#
# Raised from 8 on evidence, not optimism: with the resync backoff fixed, 24
# sockets held for 30 minutes with ZERO disconnects and ZERO refusals, against
# 210 connects and 182 refusals before it. SOCCER matched 29 competitions and
# was only dialling 8 of them.
MAX_KEYS_PER_LEAGUE = 12
# Resolution costs ~300 free /events calls and the answer changes on the scale
# of a season, not an hour. Cached to disk so a restart does not re-probe.
RESOLVE_CACHE = ROOT / "data" / "stream_keys.json"
RESOLVE_TTL_S = 21_600.0        # 6h

# The cap is CONCURRENT connections, 100 on Business, and one socket is opened
# per sport. A board that suddenly lists a hundred competitions should not
# silently dial a hundred sockets against a shared limit, so this stays well
# under it -- but it is a budget, not the ceiling, and the ceiling has been
# measured: 24 sockets held 30 minutes with zero disconnects and zero
# refusals. Raised from 24 to spend the headroom on the competitions the
# resolver already found and could not fit.
#
# It is also self-correcting downward. If this proves too many, the sockets
# that carry nothing lose their slots to the bench (see _reallocate) and
# stream_refused.<sport> names anything actually being turned away.
MAX_STREAMS = 40

# How often to recompute the sport set while running. The task trigger is
# AtLogOn with no time limit, so in normal operation this process NEVER
# restarts -- "picked up on the next restart" meant "frozen for the machine's
# uptime", which is a week here. The board is rewritten by the 17:00 scrape and
# esports slates appear hours ahead, so a set chosen at logon goes stale the
# same day. Both calls the recompute makes cost 0 credits.
REFRESH_S = 3600.0

# A sport is stalled if it published NOTHING across a window in which it was
# closed this many times. Windowed, not cumulative: a genuinely quiet sport
# (boxing_boxing takes frames and has no props) plus three transient network
# errors spread over a week is not a fault, and cumulative counters could never
# flag a sport that published on day one and died on day two.
STALL_WINDOW_S = 900.0
STALL_CLOSES = 3

# Consecutive empty windows before a socket loses its slot to a candidate on
# the bench. Two, so a genuinely quiet half hour is not enough to lose a sport.
BARREN_WINDOWS = 2
# ...and how long a demoted sport is not re-dialled. Without this the hourly
# refresh hands it straight back and the slot churns instead of being used:
# _refresh recomputes from /events, which says NFL has 38 upcoming games even
# on a Tuesday when no props are moving.
DEMOTE_COOLDOWN_S = 7200.0

# One liveness envelope per venue per interval, even though heartbeats are not
# logged. venue_freshness reads the newest EVENT, so an idle-but-healthy
# collector wrote nothing and aged toward "late" on its own -- the alerting
# this supervision just turned on would fire overnight against a perfectly
# good connection. Cheap: a handful of rows an hour, not the gigabytes that
# logging every heartbeat would cost.
LIVENESS_S = 600.0

# How often an UNCHANGED quote is written down again. Long enough that the
# 72.9% of rows which repeat the previous price stop costing disk, short enough
# that "the price held at 18:42" is still answerable from the archive and a
# dead feed still looks different from a still market.
REPEAT_KEEPALIVE_S = 600.0
# Ceiling on the seen-quotes table. ~11k priced things are live at once; this
# is slack for a busy slate, and clearing costs one redundant row per key.
MAX_TRACKED_QUOTES = 200_000
# Stop writing below this much free disk. A collector that fills the disk takes
# the machine down with it, and on a 30GB free-tier VM that is a real ceiling
# rather than a theoretical one.
MIN_FREE_MB = 500.0

# How often real book quotes are flushed through to shared.quotestore, batched
# rather than written per tick. pickem_ui.py's own live-pricing flusher uses
# 5s because it is serving one sport an interactive session is watching right
# now; this collector holds up to MAX_STREAMS sports at once, so writing that
# often would turn every price change into a commit against the SAME database
# the bridge, the coverage job and everything else here shares the write lock
# with. 20s trades a little staleness for not fighting every other writer.
QUOTE_FLUSH_S = 20.0
# Same shape as MAX_TRACKED_QUOTES: a stuck flusher must not grow the buffer
# without bound. Losing it costs one flush cycle of quotes, not a leak.
MAX_BUFFERED_QUOTES = 200_000


class Streamer:
    def __init__(self, sports: list[str], log_heartbeats: bool = False):
        self.bus = Bus()
        # flush_every_write: a collector is killed rather than stopped -- VM
        # preemption, a laptop lid, Ctrl-C -- and an unflushed buffer is the
        # data you most wanted, from the minutes just before it died.
        self.log = EventLog(flush_every_write=True)
        self.sports = sports
        self.log_heartbeats = log_heartbeats
        self.started = time.time()
        self.written = 0
        self.dropped_disk = 0
        # Quotes identical to the last one written for the same priced thing.
        self.unchanged = 0
        # venue_id -> ((line, over, under), when it was last written)
        self._last_quote: dict[str, tuple] = {}
        # (player, market, line, book) -> the freshest real-book quote seen,
        # write-behind to shared.quotestore. Real books only -- DFS
        # flat-payout books (PrizePicks, Underdog, Sleeper...) carry no odds
        # to devig, and quotestore would refuse the one-sided row anyway.
        self._quote_dirty: dict[tuple, dict] = {}
        # Board players, and how many rows each sport captured for one. A
        # subscription can be busy and useless: soccer_uefa_champs_league
        # published 332 players of whom 28 were on the board (8%), while its
        # alias soccer_uefa_champions_league published 81 of whom 47 were (58%).
        # Team-name overlap chose between them and could not see that.
        self._board_players: set[str] = set()
        self.onboard: dict[str, int] = {}
        self.rows_for: dict[str, int] = {}
        # Rows that NAME a player, which is the only population the on-board
        # count can be a fraction of. Game lines -- h2h, spreads, totals --
        # carry no player and can never match one, so counting them in the
        # denominator punishes a sport for having many games: ncaaf read 0.9%
        # useful on 85,674 rows, most of which were never judgeable.
        self.player_rows_for: dict[str, int] = {}
        self.write_error: Exception | None = None
        self.by_venue: dict[str, int] = {}
        self.last_at: dict[str, float] = {}
        self.ws: list[ParlayWS] = []
        self.halted = False
        # sport -> its socket task, so the set can change while running.
        self._tasks: dict[str, asyncio.Task] = {}
        # Sockets dropped by a refresh. Kept only so report() can still account
        # for what they captured before the sport left the board.
        self.retired: list[ParlayWS] = []
        # sport -> (published, closes) at the last stall check. Starting at
        # (0, 0) makes the first window behave exactly like a cumulative count,
        # which is what a short hand-run wants; the watcher then rolls it.
        self._window: dict[str, tuple[int, int]] = {}
        # venue -> when a liveness envelope was last written for it.
        self._live_written: dict[str, float] = {}
        # Candidates waiting for a connection slot, best first.
        self.bench: list[str] = []
        # sport -> consecutive windows in which it published nothing.
        self._barren: dict[str, int] = {}
        # sport -> don't re-dial before this time. A demoted sport must not be
        # handed straight back by the next hourly refresh, or the two loops
        # fight and the slot churns instead of being used.
        self._cooldown: dict[str, float] = {}

    # ---- consumer ----

    async def _log_consumer(self) -> None:
        sub = self.bus.subscribe_all("eventlog")
        while True:
            env = await sub.get()
            if env.kind == HEARTBEAT and not self.log_heartbeats:
                # Liveness, not market data. Kept out of the log by default so
                # a quiet overnight slate does not write gigabytes of nothing.
                self.last_at[env.venue] = time.time()
                if not self._liveness_due(env.venue):
                    continue
            elif not self._worth_writing(env):
                self.unchanged += 1
                continue
            if self.halted:
                self.dropped_disk += 1
                continue
            try:
                self.log.append(env)
            except Exception as e:  # noqa: BLE001
                # An unguarded append killed THIS TASK, and nothing was
                # watching it: the sockets kept streaming, the status line
                # kept printing, and the process still exited 0 having stopped
                # writing. Halt deliberately instead, so the drop count and
                # the exit status both tell the truth.
                self.write_error = self.write_error or e
                self.halted = True
                self.dropped_disk += 1
                print(f"  !! event-log write failed, halting writes: {e!r}",
                      flush=True)
                continue
            self.written += 1
            self.by_venue[env.venue] = self.by_venue.get(env.venue, 0) + 1
            self.last_at[env.venue] = time.time()
            self._note_usefulness(env)
            self._note_book_quote(env)

    def _note_usefulness(self, env) -> None:
        """Was this row about a player we could actually bet?

        Rows captured is the wrong measure of a subscription's worth. The
        archive exists to answer "what were the books saying about THIS leg",
        and a competition full of players the board never lists answers nothing
        -- while still costing a connection that is the scarce resource here.

        Cheap by construction: one dict lookup per written row, against a set
        built once per board.
        """
        if env.kind != QUOTE:
            return
        p = env.payload or {}
        sport, player = p.get("sport"), p.get("player")
        if not sport:
            return
        self.rows_for[sport] = self.rows_for.get(sport, 0) + 1
        if not player:
            return          # a game line: real capture, not a player row
        self.player_rows_for[sport] = self.player_rows_for.get(sport, 0) + 1
        if not self._board_players:
            return
        from shared.names import name_key
        if name_key(player) in self._board_players:
            self.onboard[sport] = self.onboard.get(sport, 0) + 1

    def _note_book_quote(self, env) -> None:
        """Buffer a real book's quote for the periodic quotestore flush.

        This is the only place a live current-state price ever reaches
        board.db from this collector's 22-sport feed -- see QUOTE_FLUSH_S
        for why it is buffered rather than written per tick. The market key
        is normalised HERE, at capture, to the same canonical space
        map_stat_for() puts a PrizePicks stat into -- v_board_vs_books joins
        on it directly rather than re-deriving it at read time.
        """
        if env.kind != QUOTE:
            return
        p = env.payload or {}
        if p.get("is_dfs_flat_payout"):
            return
        player, book, line = p.get("player"), p.get("book"), p.get("line")
        if not player or not book or line is None:
            return
        from shared.feeds.parlayapi import normalize_market
        market = normalize_market(p.get("market") or "", line)
        if not market:
            return
        if len(self._quote_dirty) > MAX_BUFFERED_QUOTES:
            self._quote_dirty.clear()
        src = env.source_ts
        if src is not None and src >= env.ingest_ts:
            # Unstamped by the book -- envelope.make() defaults source_ts to
            # ingest_ts when the feed sent none, so an equal pair means
            # "unknown timing", not "zero latency". Same rule pickem_ui.py's
            # start_live() already applies to this same feed.
            src = None
        self._quote_dirty[(player, market, float(line), book)] = {
            "player": player, "market": market, "line": float(line),
            "book": book, "over_american": p.get("over_american"),
            "under_american": p.get("under_american"),
            "sport": p.get("sport"), "commence_time": p.get("commence_time"),
            "source_ts": src,
        }

    async def _quotes_flusher(self, every: float = QUOTE_FLUSH_S) -> None:
        """Write buffered book quotes through to quotestore, batched by sport.

        quotestore.upsert() takes one `sport` for the whole call; pickem_ui.py's
        own live-pricing flusher groups by sport for the same reason, so a
        buffer spanning every streamed sport is split the same way here
        rather than inventing a second convention for the one table both
        writers share.
        """
        from shared import quotestore

        while True:
            await asyncio.sleep(every)
            if not self._quote_dirty:
                continue
            batch, self._quote_dirty = self._quote_dirty, {}
            by_sport: dict[str | None, list[dict]] = {}
            for q in batch.values():
                by_sport.setdefault(q.get("sport"), []).append(q)
            try:
                for sport, rows in by_sport.items():
                    await asyncio.to_thread(quotestore.upsert, rows, sport)
            except Exception as e:  # noqa: BLE001 -- persistence must never stop capture
                print(f"  quote flush failed ({type(e).__name__}: "
                      f"{str(e)[:120]})", flush=True)

    def load_board_players(self) -> int:
        """Every player name the board lists, normalised for comparison."""
        from shared.names import name_key
        names: set[str] = set()
        path = BOARD_PATH
        if not path.exists():
            return 0
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        who = json.loads(line).get("player_display_name")
                    except Exception:  # noqa: BLE001
                        continue
                    if who:
                        names.add(name_key(who))
        except OSError:
            return 0
        self._board_players = names
        return len(names)

    def _board_age_h(self) -> float | None:
        """Age of the FILE load_board_players() trusts, not its content.

        _refresh() re-reads board_latest.jsonl every REFRESH_S and believes
        whatever is there -- it has no way to notice a scrape that has been
        failing for days, because the names on a stale file do not change
        just for being old. Without this, a sport reading 0% useful in
        stream_useful_pct and a board that went dark three days ago are
        indistinguishable: both look like a bad sport rather than a bad
        board underneath every sport at once.
        """
        if not BOARD_PATH.exists():
            return None
        return (time.time() - BOARD_PATH.stat().st_mtime) / 3600.0

    def _worth_writing(self, env, now: float | None = None) -> bool:
        """Is this quote NEW, or the same fact written down again?

        Measured 2026-09-07 over five minutes of live capture: 72,269 rows, of
        which 52,708 -- 72.9% -- were byte-identical to the previous quote for
        the same priced thing. Same line, same over price, same under price.
        The feed re-sends state on every snapshot, and every resync re-sends
        the whole book as `initial_state`.

        That was 7.9 of the collector's 10.8 GB/day carrying no information,
        against 49.5 GB free -- four days to the disk floor.

        THIS IS NOT THE FILTERING THIS MODULE REFUSES TO DO. Nothing is dropped
        for being the wrong SOURCE: every book, every market and every DFS site
        still lands. What is dropped is writing the same fact twice in a row,
        which no backtest can distinguish from writing it once.

        And not dropped forever: an unchanged quote is re-logged every
        REPEAT_KEEPALIVE_S, so "the price held at 18:42" stays answerable and a
        dead feed still looks different from a still market. That distinction
        is the whole reason the liveness heartbeat exists a few lines up.

        The BUS is untouched -- pickem_ui prices from it live and must see
        every frame. Only what reaches the disk is thinned.
        """
        if env.kind != QUOTE:
            return True
        now = time.time() if now is None else now
        p = env.payload or {}
        sig = (p.get("line"), p.get("over_american"), p.get("under_american"))
        prev = self._last_quote.get(env.venue_id)
        if prev is not None and prev[0] == sig and now - prev[1] < REPEAT_KEEPALIVE_S:
            return False
        # Bounded: a long-running collector across many slates would otherwise
        # grow this without limit. Clearing costs one redundant row per key.
        if len(self._last_quote) > MAX_TRACKED_QUOTES:
            self._last_quote.clear()
        self._last_quote[env.venue_id] = (sig, now)
        return True

    def _liveness_due(self, venue: str, now: float | None = None) -> bool:
        """Should this heartbeat be written despite heartbeats being off?

        One per venue per LIVENESS_S. Dropping every heartbeat meant an
        idle-but-healthy collector wrote no event at all, and venue_freshness
        judges a venue by its newest EVENT -- so the freshness alerting that
        supervision just switched on would fire overnight against eleven
        perfectly good sockets. This is the difference between "no prices are
        moving" and "nothing is connected", which is exactly what that check
        exists to tell apart.
        """
        now = time.time() if now is None else now
        if now - self._live_written.get(venue, 0.0) < LIVENESS_S:
            return False
        self._live_written[venue] = now
        return True

    async def _disk_guard(self, every: float = 60.0) -> None:
        """Stop writing before the disk is full, and say so.

        Checked rather than assumed: this is designed to run unattended for
        months on a small volume, and the failure mode of a full disk is the
        whole machine, not just this process.
        """
        while True:
            await asyncio.sleep(every)
            free_mb = shutil.disk_usage(ROOT).free / 1024 / 1024
            if free_mb < MIN_FREE_MB and not self.halted:
                self.halted = True
                print(f"!! {free_mb:.0f} MB free -- BELOW {MIN_FREE_MB:.0f} MB. "
                      f"Halting writes; the stream stays connected.", flush=True)
                self._notify(f"Stream halted: {free_mb:.0f} MB free",
                             "Writing stopped to protect the disk. Compact or "
                             "prune data/events, then restart.")
            elif free_mb >= MIN_FREE_MB * 1.5 and self.halted:
                self.halted = False
                print(f"disk recovered ({free_mb:.0f} MB); writing again",
                      flush=True)

    def _notify(self, title: str, body: str) -> None:
        try:
            from shared import notify
            notify.push(title, body, tags="floppy_disk", priority="high")
        except Exception:  # noqa: BLE001 -- alerting must never stop collection
            pass

    # ---- status ----

    def status_line(self) -> str:
        up = (time.time() - self.started) / 60.0
        rate = self.written / max(up * 60.0, 1.0)
        live = sum(1 for w in self.ws if getattr(w, "connected", False))
        resyncs = sum(getattr(w, "resyncs", 0) for w in self.ws)
        parts = [f"up {up:.0f}m", f"{live}/{len(self.ws)} connected",
                 f"{self.written:,} events", f"{rate:.1f}/s"]
        if resyncs:
            # Each one is a session the server rebuilt, and a gap in that sport
            # while it reconnected. `connected` cannot show them: the socket is
            # back long before this line prints.
            parts.append(f"{resyncs} resync(s)")
        if self.unchanged:
            parts.append(f"{100.0 * self.unchanged / max(self.written + self.unchanged, 1):.0f}% unchanged")
        free_gb = shutil.disk_usage(ROOT).free / 1024 / 1024 / 1024
        parts.append(f"{free_gb:.1f}GB free")
        if self.halted:
            parts.append("HALTED")
        return "  ".join(parts)

    async def _status(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            print(self.status_line(), flush=True)

    # ---- keeping the set current ----

    def _open(self, sport: str) -> None:
        w = ParlayWS(sport, bus=self.bus)
        self.ws.append(w)
        # ParlayWS.run() already reconnects with capped jittered backoff, so a
        # dropped socket heals without help from here.
        self._tasks[sport] = asyncio.create_task(w.run(), name=f"ws-{sport}")

    async def _close(self, sport: str) -> None:
        task = self._tasks.pop(sport, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        for w in list(self.ws):
            if w.sport == sport:
                self.ws.remove(w)
                self.retired.append(w)
        self._window.pop(sport, None)

    async def _refresh(self, every: float = REFRESH_S) -> None:
        """Recompute the sport set and add or drop sockets to match.

        The task runs AtLogOn with no time limit, so without this the set is
        frozen for the machine's uptime -- a week here. A sport with no
        upcoming events at logon (esports slates are announced hours ahead) was
        dropped and never reconsidered, and the 17:00 scrape's new board was
        never read.
        """
        while True:
            await asyncio.sleep(every)
            try:
                ranked = await asyncio.to_thread(sports_for_board, False)
            except Exception as e:  # noqa: BLE001 -- never kill the collector
                print(f"  refresh failed ({type(e).__name__}: {str(e)[:120]}); "
                      f"keeping the current {len(self._tasks)} stream(s)",
                      flush=True)
                continue
            if not ranked:
                continue
            # The 17:00 scrape rewrites the board, so the player set this
            # matches against goes stale exactly when the slate turns over.
            self.load_board_players()
            now = time.time()
            current = set(self._tasks)
            # A sport demoted for carrying nothing is not re-dialled while its
            # cooldown holds, but it stays on the bench so its season can start.
            eligible = [s for s in ranked
                        if self._cooldown.get(s, 0.0) <= now]
            for sport in list(self._cooldown):
                if self._cooldown[sport] <= now:
                    self._cooldown.pop(sport, None)

            keep = eligible[:MAX_STREAMS]
            self.bench = [s for s in eligible[MAX_STREAMS:] if s not in keep]

            for sport in sorted(current - set(ranked)):
                print(f"  - {sport} left the board", flush=True)
                await self._close(sport)
            for sport in keep:
                if sport not in self._tasks and len(self._tasks) < MAX_STREAMS:
                    print(f"  + {sport} came into season", flush=True)
                    self._open(sport)

    async def _reallocate(self, barren: list[str]) -> None:
        """Give a dead socket's slot to a candidate that might use it.

        Connections are the scarce resource -- the cap is per API key and the
        refusal is a whole-session 1013 -- so a subscription carrying nothing
        is not free, it is a competitor to one that would carry something.

        BARREN IS NOT THE SAME AS STALLED. A stalled socket is being closed; a
        barren one may be perfectly connected to a sport with no games on. Both
        are wasting a slot, which is what this cares about. Two consecutive
        empty windows, so a genuinely quiet half hour is not enough.
        """
        if not self.bench:
            return
        for sport in barren:
            self._barren[sport] = self._barren.get(sport, 0) + 1
        for sport in list(self._barren):
            if sport not in barren:
                self._barren.pop(sport, None)      # it produced; forgiven

        for sport, n in sorted(self._barren.items(), key=lambda kv: -kv[1]):
            if n < BARREN_WINDOWS or not self.bench:
                continue
            replacement = self.bench.pop(0)
            print(f"  ~ {sport} carried nothing for {n} windows; "
                  f"its slot goes to {replacement}", flush=True)
            await self._close(sport)
            self._barren.pop(sport, None)
            self._cooldown[sport] = time.time() + DEMOTE_COOLDOWN_S
            # To the back of the bench, not discarded: its season may start.
            self.bench.append(sport)
            self._open(replacement)

    async def _stall_watch(self, every: float = STALL_WINDOW_S) -> None:
        """Roll the stall window, and make the result visible off-process.

        report() prints to a stdout that, under Task Scheduler, goes nowhere --
        so a metric is the only way the stall shows up anywhere a human or the
        doctor will look.
        """
        while True:
            await asyncio.sleep(every)
            stalled = self.stalled
            if stalled:
                print(f"  !! capturing nothing: {', '.join(stalled)}",
                      flush=True)
            barren = [w.sport for w in self.ws
                      if w.published == self._window.get(w.sport, (0, 0))[0]]
            for w in self.ws:
                self._window[w.sport] = (w.published, sum(w.closes.values()))
            await self._reallocate(barren)
            self._record_window(stalled)

    def _record_window(self, stalled: list[str]) -> None:
        """One sweep of the collector's own health, at ONE timestamp.

        record() defaults ts to time.time() PER CALL, so 24 sockets wrote 72
        rows at 72 distinct stamps -- and the panel convention in this repo
        reads a family with `ts = (SELECT MAX(ts) ... WHERE name LIKE ...)`,
        which then returns exactly one sport. Measured: the sweep recorded 24
        sockets and the query could see one of them.

        tests/test_stream_health.py already warns about this shape for
        stream_age_h ("correct today, and silently drops venues the moment that
        stops being true"). The same rule binds any metric family.
        """
        try:
            from shared import metrics
            at = time.time()
            metrics.record("stream_stalled_sports", float(len(stalled)), ts=at)
            metrics.record("stream_sports", float(len(self.ws)), ts=at)
            metrics.record("stream_benched", float(len(self.bench)), ts=at)
            # ONE reading for the whole collector, not per sport: it is one
            # file. Read here so it lands beside the sports it explains --
            # useful_pct going to zero everywhere at once is this, not thirty
            # sports failing independently.
            board_age = self._board_age_h()
            if board_age is not None:
                metrics.record("stream_board_age_h", board_age, ts=at)
            # PER SPORT, not just the count. "9 of 24 stalled" cannot say
            # whether the nine are refused by a connection ceiling or are
            # simply sports with no games on, and those call for opposite
            # responses -- lower the cap, or spend the slot elsewhere.
            for w in self.ws:
                # GUARDED PER SOCKET, not once around the loop. With one try
                # outside it, the first socket that raised ended the sweep and
                # every sport after it silently lost its series -- while the
                # panel kept showing the last good value, green because
                # measurement had stopped rather than because anything was
                # healthy. shared/metrics.py carries this same comment for the
                # same reason; it is worth having twice.
                try:
                    metrics.record(f"stream_rows.{w.sport}",
                                   float(w.published), ts=at)
                    metrics.record(f"stream_closes.{w.sport}",
                                   float(sum(w.closes.values())), ts=at)
                    metrics.record(f"stream_refused.{w.sport}",
                                   float(getattr(w, "cap_hits", 0)), ts=at)
                    # Resyncs are SILENT by design: the server asks for a
                    # reconnect routinely and printing each one would bury the
                    # log. Silent and UNMEASURED are different things. If this
                    # climbs, the feed is churning sessions and each one costs
                    # a gap -- invisible in `connected`, because the socket is
                    # back long before the next status line.
                    metrics.record(f"stream_resyncs.{w.sport}",
                                   float(getattr(w, "resyncs", 0)), ts=at)
                    # The one that says whether the slot is EARNING its place.
                    # Rows captured is not it: a competition can be busy and
                    # carry nobody the board lists.
                    prows = self.player_rows_for.get(w.sport, 0)
                    on = self.onboard.get(w.sport, 0)
                    metrics.record(f"stream_onboard.{w.sport}", float(on),
                                   ts=at)
                    metrics.record(f"stream_player_rows.{w.sport}",
                                   float(prows), ts=at)
                    # Over PLAYER rows, not all rows -- see player_rows_for.
                    metrics.record(f"stream_useful_pct.{w.sport}",
                                   100.0 * on / prows if prows else 0.0,
                                   ts=at)
                except Exception:  # noqa: BLE001
                    continue
            # Same 36h as boardstore.prune(), and for the same reason: nothing
            # else calls this, so a table that used to hold only what one
            # on-demand pricing session cared about would otherwise grow by
            # every book quote this collector has EVER seen across every sport
            # it has streamed since the process started.
            from shared import quotestore
            quotestore.prune()
        except Exception:  # noqa: BLE001 -- metrics must never stop capture
            pass

    # ---- lifecycle ----

    async def run(self, seconds: float | None = None,
                  status_every: float = 300.0) -> None:
        tasks = [asyncio.create_task(self._log_consumer(), name="eventlog"),
                 asyncio.create_task(self._disk_guard(), name="disk"),
                 asyncio.create_task(self._stall_watch(), name="stall"),
                 asyncio.create_task(self._quotes_flusher(), name="quotes"),
                 asyncio.create_task(self._status(status_every), name="status")]
        # Only worth re-deriving the set for an unbounded session; a --hours
        # run is short enough that the set it started with is the set it ends
        # with, and a refresh would just spend probes.
        if seconds is None:
            tasks.append(asyncio.create_task(self._refresh(), name="refresh"))
        for s in self.sports:
            self._open(s)

        n = self.load_board_players()
        print(f"  {n:,} board players to match captured rows against",
              flush=True)

        print(f"streaming {len(self.sports)} sport(s) -> "
              f"{(ROOT / 'data' / 'events')}", flush=True)
        print(f"  {', '.join(self.sports)}", flush=True)
        print("  logging EVERY source including PrizePicks/DFS -- the circular "
              "filter belongs at use, not at capture", flush=True)

        try:
            if seconds:
                await asyncio.sleep(seconds)
            else:
                await asyncio.Future()
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            for t in [*tasks, *self._tasks.values()]:
                t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, *self._tasks.values(),
                                     return_exceptions=True)
            self.log.close()

    @property
    def stalled(self) -> list[str]:
        """Sports that kept being CLOSED and captured nothing.

        Distinct from a quiet sport, which stays connected and simply has no
        props to send -- boxing_boxing does exactly that. This is the socket
        that reconnects forever and banks zero rows, which `connected` cannot
        show because it samples the moment rather than the history.

        Measured 2026-09-07: sports cycling on close 1013 "Current snapshot
        unavailable" published zero rows in 90 seconds while the run printed
        11/11 connected and exited 0.

        ONE SUBSCRIBER PER KEY, so this is only meaningful for the supervised
        collector. A hand-run alongside the service is refused every sport the
        service already holds and will report most of them stalled -- see the
        module docstring. That is what a first reading of these counters got
        wrong: baseball_mlb was reported as capturing nothing while the service
        was banking 17,249 MLB prop rows in the same half hour.

        WINDOWED, not cumulative. `_window` holds each sport's counts at the
        last check and starts at (0, 0), so a short hand-run reads exactly like
        a lifetime count while a long-lived service is judged on the last
        window only. Cumulative counts were wrong in both directions over a
        week: a quiet sport plus three transient network errors eventually
        looked stalled, and a sport that published on day one could never be
        flagged after dying on day two, because `published` never returns to 0.
        """
        out = []
        for w in self.ws:
            pub0, closes0 = self._window.get(w.sport, (0, 0))
            if (w.published == pub0
                    and sum(w.closes.values()) - closes0 >= STALL_CLOSES):
                out.append(w.sport)
        return sorted(out)

    @property
    def failed(self) -> bool:
        """Did this session fail to do the one thing it exists to do?

        A collector that dropped events, or stopped writing, has failed even
        though every socket stayed up and the status line kept printing. This
        module runs UNATTENDED -- the hand-run one got an exit status first,
        which is backwards: nobody is watching this one's stdout.

        Capturing NOTHING is the same kind of failure and was not covered: a
        run where every sport stalled wrote no history at all and still exited
        0. A run where only some stalled is degraded, not failed -- it says so
        loudly in report() and keeps the events it did get.
        """
        if self.ws and len(self.stalled) == len(self.ws):
            return True
        return bool(self.dropped_disk or self.halted or self.write_error)

    def report(self) -> None:
        mins = (time.time() - self.started) / 60.0
        print("\n" + "=" * 62)
        print(f"streamed {mins:.1f} minutes")
        print(f"  events logged : {self.written:,}")
        if self.unchanged:
            total = self.written + self.unchanged
            print(f"  unchanged     : {self.unchanged:,} "
                  f"({100.0 * self.unchanged / max(total, 1):.0f}% of quotes "
                  f"repeated a price already on disk)")
        if self.dropped_disk:
            print(f"  DROPPED (disk): {self.dropped_disk:,}")
        if self.write_error is not None:
            print(f"  WRITE FAILED  : {self.write_error!r}")
        for v, n in sorted(self.by_venue.items(), key=lambda x: -x[1]):
            print(f"    {v:<14} {n:,}")
        for w in [*self.ws, *self.retired]:
            closes = sum(w.closes.values())
            prows = self.player_rows_for.get(w.sport, 0)
            on = self.onboard.get(w.sport, 0)
            useful = f"  on-board {on:,}/{prows:,} player rows" if prows else ""
            line = (f"  {w.sport:<24} frames={w.frames:,} rows={w.rows:,} "
                    f"published={w.published:,}{useful}")
            if w in self.retired:
                line += "  [dropped: left the board]"
            if closes:
                codes = ", ".join(f"{k}x{n}" for k, n in sorted(
                    w.closes.items(), key=lambda kv: -kv[1]))
                line += f"  closed {closes}x ({codes})"
            print(line)
        if self.stalled:
            print(f"\n  !! CAPTURED NOTHING: {', '.join(self.stalled)}")
            print("     Reconnected repeatedly and published zero rows. This "
                  "is not a quiet sport --")
            print("     a quiet sport stays connected. Check the close code "
                  "above.")


class _Tee:
    """Write to the console AND the log file.

    WHY NOT A .cmd WRAPPER, which is how every other job here logs: Task
    Scheduler kills the process it launched, and a wrapper's python is a
    GRANDCHILD. Measured 2026-09-07 -- with run_stream.cmd as the action,
    `Stop-ScheduledTask` returned, the task went to Ready, and the collector
    kept running unsupervised; the doctor's orphan check caught it as
    "run.stream (2 proc) but 'algo - stream' is Ready". For the short one-shot
    jobs a wrapper is fine because they exit on their own. A SERVICE has to
    stay killable by the thing that started it, so the action is python
    directly and the logging moves in here.
    """

    def __init__(self, stream, path: Path):
        self.stream = stream
        path.parent.mkdir(parents=True, exist_ok=True)
        # Line buffered: a service that never exits never flushes a block
        # buffer, so the log would be permanently minutes behind the truth.
        self.fh = open(path, "a", encoding="utf-8", errors="replace",
                       buffering=1)

    def write(self, s):
        try:
            self.stream.write(s)
        except Exception:  # noqa: BLE001 -- no console under Task Scheduler
            pass
        self.fh.write(s)
        return len(s)

    def flush(self):
        with contextlib.suppress(Exception):
            self.stream.flush()
        with contextlib.suppress(Exception):
            self.fh.flush()

    def isatty(self):
        return False


def log_path() -> Path:
    """Monthly, not daily: one process runs for weeks, a per-day file would be
    cut wherever the service happened to restart, and the sequence worth
    reading -- a socket going quiet, then losing its slot -- spans days."""
    return (ROOT / "data" / "logs" /
            f"stream_{datetime.datetime.now():%Y-%m}.log")


LOCK_PATH = ROOT / "data" / "stream.lock"
# Far past any content the file will ever hold, so the lock never overlaps the
# bytes a reader wants. See acquire_single_instance.
_LOCK_BYTE = 4096


class AlreadyStreaming(RuntimeError):
    pass


def acquire_single_instance():
    """Refuse to be the second collector on this API key.

    TWO COLLECTORS DESTROY EACH OTHER. The refusal is per key and covers the
    whole session -- close 1013, "Current snapshot unavailable" -- so a second
    process does not split the work, it takes turns being rejected with the
    first. Measured 2026-09-07: a hand-run alongside the service reported seven
    sports "CAPTURED NOTHING", baseball_mlb among them, while the service was
    banking 17,249 MLB prop rows in the same half hour.

    The scheduler cannot prevent that, because the second collector is usually
    not a second TASK instance -- it is someone running the module by hand to
    see what is wrong, which is the natural response to a capture problem and
    makes the problem worse. A process that must be unique enforces it itself.

    (Two `python.exe` entries for this module in the process list are NORMAL:
    the venv's python.exe is a launcher stub and the real interpreter is its
    child. That pair is one collector, and mistaking it for two sent this on a
    detour.)

    An OS-level file lock, not a PID file: the kernel releases it when this
    process dies however it dies, so a killed collector -- which is how a
    service always ends -- leaves nothing stale behind to clear by hand.
    """
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_PATH, "r+" if LOCK_PATH.exists() else "w+")  # noqa: SIM115
    try:
        if os.name == "nt":
            import msvcrt
            # A SENTINEL BYTE PAST THE CONTENT, not byte 0. Windows byte-range
            # locks block reads of the locked bytes, so locking the start makes
            # the file's own "who holds this" line unreadable -- including to
            # the second collector, which needs it to say who won.
            fh.seek(_LOCK_BYTE)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            fh.seek(0)
            who = fh.read(200).strip() or "an unknown process"
        except OSError:
            who = "an unknown process"
        fh.close()
        raise AlreadyStreaming(
            f"another collector already holds {LOCK_PATH.name} ({who}). "
            f"Two collectors on one API key refuse each other with 1013; "
            f"this one is exiting so the running one keeps capturing.") from None
    fh.seek(0)
    fh.truncate()
    fh.write(f"pid={os.getpid()} "
             f"started={datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n")
    fh.flush()
    return fh


def board_leagues() -> dict[str, int]:
    """Base leagues on the current board, with row counts.

    Period variants collapse into their base sport: NFL1H, NFLSZN and NFL are
    one connection, not three.
    """
    from shared.leagues import base_league
    counts: dict[str, int] = {}
    path = ROOT / "data" / "board_latest.jsonl"
    if not path.exists():
        return counts
    # errors="replace", and the open itself guarded. The per-line try caught
    # json.loads but NOT the decode, which happens in the iterator: a torn
    # write or one bad byte raised UnicodeDecodeError straight out of here. On
    # Windows the open can also lose to the 17:00 scrape holding the file.
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    lg = base_league(json.loads(line).get("league"))
                except Exception:  # noqa: BLE001 -- one bad line is not the board
                    continue
                if lg:
                    counts[lg] = counts.get(lg, 0) + 1
    except OSError as e:
        print(f"could not read the board ({e}); "
              f"the caller will fall back", flush=True)
        return {}
    return counts


def sports_for_board(verbose: bool = True) -> list[str]:
    """Every sport key the board has rows for AND the feed has events for.

    Computed, not hardcoded. Both calls it makes -- /sports and
    /sports/{key}/events -- cost 0 credits, so asking is free and the answer
    tracks the season instead of going stale in a tuple.

    A key with no upcoming events is dropped rather than dialled: the socket
    would connect and carry nothing, and it would still hold a slot against
    the concurrent cap. That is how LoL and Valorant fall out today -- both are
    on the board, both are real keys, and both had 0 events at 2026-09-07.

    NEVER RAISES, AND NEVER RETURNS EMPTY
    -------------------------------------
    It is the first thing the collector does, the task trigger is AtLogOn, and
    the task is registered RestartCount 3 / RestartInterval 1 minute. So a DNS
    lookup that loses the race with the network stack coming up -- or a missing
    key, or a board that maps to nothing -- would exhaust the restarts inside
    four minutes and leave the task Ready until the next logon. For a collector
    whose whole premise is that an hour not captured is gone forever, failing
    to start is the worst available outcome; dialling the default four is a bad
    day, not a lost one.
    """
    try:
        return _sports_for_board(verbose)
    except Exception as e:  # noqa: BLE001 -- see the docstring: never fatal
        print(f"could not compute the sport set ({type(e).__name__}: "
              f"{str(e)[:160]}); falling back to the default set", flush=True)
        return list(DEFAULT_SPORTS)


def board_team_names() -> dict[str, set[str]]:
    """Base league -> the normalised team names it carries on the board.

    `player_team` and `description` are the two fields a board row uses for
    the side and the opponent; both are needed, because a competition is only
    recognised by the teams playing in it.
    """
    from shared.names import normalize_name

    from shared.leagues import base_league
    out: dict[str, set[str]] = {}
    path = ROOT / "data" / "board_latest.jsonl"
    if not path.exists():
        return out
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                lg = base_league(r.get("league"))
                if not lg:
                    continue
                bucket = out.setdefault(lg, set())
                for f in ("player_team", "player_team_name", "description"):
                    name = normalize_name(str(r.get(f) or ""))
                    if name:
                        bucket.add(name)
    except OSError:
        return {}
    return out


def _competition_teams(client, key: str) -> set[str]:
    """Normalised team names with an upcoming event in one competition."""
    from shared.names import normalize_name
    names = set()
    for e in client.list_events(key):
        for f in ("home_team", "away_team"):
            n = normalize_name(str(e.get(f) or ""))
            if n:
                names.add(n)
    return names


def resolve_split_league(client, league: str, prefix: str,
                         wanted: set[str], active: set[str],
                         verbose: bool = True) -> list[str]:
    """Competitions under `prefix` whose teams are actually on our board.

    Probed, not mapped. Every call here costs 0 credits, which is what makes
    evidence cheaper than a hand-written table that would be wrong by the next
    transfer window.
    """
    import concurrent.futures as cf

    if not wanted:
        return []

    def probe(keys):
        out: list[tuple[int, str, set[str]]] = []
        with cf.ThreadPoolExecutor(max_workers=12) as ex:
            futures = {ex.submit(_competition_teams, client, k): k
                       for k in keys}
            for fut in cf.as_completed(futures):
                k = futures[fut]
                try:
                    teams = fut.result()
                except Exception:  # noqa: BLE001 -- one bad probe is not the league
                    continue
                hits = teams & wanted
                if len(hits) >= MIN_TEAM_OVERLAP:
                    out.append((len(hits), k, teams))
        return out

    near = sorted(k for k in active if k and k.startswith(prefix))
    found = probe(near)
    if not found:
        # THE PREFIX IS A HINT, NOT THE BOUNDARY, and this is where that bites:
        # CRICKET has three cricket_* keys and its board teams are in none of
        # them, so a prefix search concluded "not carried by the feed" on the
        # strength of a naming guess. Widen to the whole catalogue before
        # believing that. Every probe costs 0 credits, and this only runs for a
        # league the narrow search already failed, so it is paid once per
        # resolution and cached for six hours.
        rest = sorted(k for k in active if k and k not in set(near))
        if rest:
            if verbose:
                print(f"  {league}: nothing under {prefix!r}; searching all "
                      f"{len(rest)} active sports", flush=True)
            found = probe(rest)

    # ALIASES ARE REAL: the catalogue carries soccer_brazil_serie_a AND
    # soccer_brazil_campeonato, soccer_uefa_champions_league AND
    # soccer_uefa_champs_league, for the same fixtures. Two sockets on one
    # competition spends a scarce connection to log every quote twice.
    found.sort(key=lambda t: (-t[0], t[1]))
    chosen: list[str] = []
    taken: list[set[str]] = []
    for _, key, teams in found:
        if any(teams and other and
               len(teams & other) / len(teams | other) >= 0.8
               for other in taken):
            continue
        chosen.append(key)
        taken.append(teams)
        if len(chosen) >= MAX_KEYS_PER_LEAGUE:
            break
    if verbose and chosen:
        print(f"  {league}: {len(chosen)} competition(s) from {len(near)} "
              f"candidates -- {', '.join(chosen)}", flush=True)
    return chosen


def _load_resolution_cache() -> dict:
    try:
        blob = json.loads(RESOLVE_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- a missing or corrupt cache is a miss
        return {}
    if time.time() - float(blob.get("at") or 0) > RESOLVE_TTL_S:
        return {}
    return blob.get("leagues") or {}


def _save_resolution_cache(leagues: dict) -> None:
    try:
        RESOLVE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        RESOLVE_CACHE.write_text(
            json.dumps({"at": time.time(), "leagues": leagues}, indent=2),
            encoding="utf-8")
    except OSError:
        pass            # a cache that cannot be written is a slow start, not a fault


def _probe_catalogue():
    """The client, and the set of sport keys the feed lists as active.

    Split out so the failure this must survive -- no key, or DNS not up yet at
    logon -- can be exercised without a network.
    """
    from shared.feeds.parlayapi import ParlayClient
    c = ParlayClient()
    data, _ = c._get("/sports")
    rows = data if isinstance(data, list) else (data.get("data") or [])
    return c, {r.get("key") for r in rows if r.get("active")}


# PLAYER rows a subscription must have carried before "zero board players" is
# a verdict rather than a small sample. Measured 2026-09-08: tennis_atp carried
# 6,837 rows and matched nobody; soccer_uefa_youth_league_u19 carried 220 and
# is simply early in its window.
#
# Player rows, because a game line can never match a player: judging on total
# rows would have condemned soccer_england_efl_cup on 5,736 rows that were
# mostly h2h and spreads, and spared a prop-heavy competition with fewer.
MIN_ROWS_TO_JUDGE = 2_000


# How far back to look for evidence about a subscription. The collector's
# counters are per-PROCESS and cumulative within it, so the newest window after
# a restart is nearly empty -- reading only that threw away everything learned
# before the restart, and this loop restarts the collector constantly. Taking
# the high-water mark across a day survives that.
EVIDENCE_WINDOW_H = 24.0


def _high_water(prefix: str) -> dict[str, float]:
    """sport -> the largest value this metric family reached recently.

    MAX, not the latest and not a sum: the underlying counter is cumulative
    within a process and resets to zero on restart, so the peak is what that
    process managed to observe. Summing would double-count every window.
    """
    try:
        from shared import db as _db
        cutoff = time.time() - EVIDENCE_WINDOW_H * 3600
        rows = _db.connect().execute(
            "SELECT name, MAX(value) v FROM metrics WHERE name LIKE ? "
            "AND ts >= ? GROUP BY name", (prefix + ".%", cutoff)).fetchall()
    except Exception:  # noqa: BLE001 -- no history is not a verdict
        return {}
    return {r["name"].split(".", 1)[1]: r["v"] for r in rows}


def measured_volume() -> dict[str, float]:
    """sport -> ALL rows captured, at its recent high-water mark.

    Paired with measured_usefulness's player rows to separate two different
    kinds of worthless: a competition whose players we never bet, and one that
    carries no player prop at all.
    """
    return _high_water("stream_rows")


def measured_usefulness() -> dict[str, tuple[float, float]]:
    """sport -> (PLAYER rows captured, rows about a board player).

    Player rows, not all rows. A game line carries no player and can never
    match one, so judging a sport on its total would condemn whichever sports
    have the most fixtures -- ncaaf read 0.9% useful across 85,674 rows, most
    of them h2h and spreads that were never candidates.

    The collector records this about itself; reading it back is what lets the
    NEXT resolution be better than the last. Nothing at resolution time can
    tell soccer_saudi_arabia_pro_league from
    soccer_saudi_arabia_professional_league -- same fixtures, same team names,
    and one of them matched 432 board players while the other matched zero.
    Only having streamed both reveals that.
    """
    rows = _high_water("stream_player_rows")
    on = _high_water("stream_onboard")
    return {s: (n, on.get(s, 0.0)) for s, n in rows.items()}


def drop_proven_useless(keys: list[str], seen: dict, league: str = "",
                        verbose: bool = True,
                        volume: dict | None = None) -> list[str]:
    """Remove subscriptions measured to be worthless, in either of two ways.

    A connection is the scarce resource, so a competition that streams busily
    without ever helping price a leg is worse than an empty slot -- it is an
    empty slot that looks full.

      1. PLAYERS WE NEVER BET. It carried real player props and none of them
         named anyone on the board.
      2. NO PLAYER PROPS AT ALL. It carried plenty of rows and every one was a
         game line -- h2h, spreads, totals. Measured 2026-09-08: ten of
         thirty-three sockets were in this state, including every WTA 125K
         draw, both US Open keys and mma_ufc. The board bets player props, so
         a competition that quotes none cannot price a single leg of it.

    Conservative on purpose. Each rule needs MIN_ROWS_TO_JUDGE rows of its own
    kind before ruling, it only rules on EXACTLY zero -- a competition at 2% is
    thin, and thin is a judgement for a human -- and it never empties a league,
    because being wrong about everything at once is the one failure worth
    designing out.
    """
    volume = volume or {}
    keep, dropped = [], []
    for k in keys:
        prows, on = seen.get(k, (0.0, 0.0))
        allrows = volume.get(k, 0.0)
        if prows >= MIN_ROWS_TO_JUDGE and on == 0:
            dropped.append(f"{k} (no board players)")
        elif prows == 0 and allrows >= MIN_ROWS_TO_JUDGE:
            dropped.append(f"{k} (no player props)")
        else:
            keep.append(k)
    if not keep:
        return keys
    if dropped and verbose:
        print(f"  {league or 'streams'}: dropping {len(dropped)} measured "
              f"useless -- {', '.join(dropped)}", flush=True)
    return keep


def _has_events(client, key: str) -> bool:
    """Does this sport have anything scheduled? 0 credits, and never raises.

    A key can be `active` in the catalogue and have no fixture at all -- that
    is a property of the sport, not of the slate.
    """
    try:
        return bool(client.list_events(key))
    except Exception:  # noqa: BLE001 -- a failed probe is not a verdict
        return False


def _sports_for_board(verbose: bool = True) -> list[str]:
    counts = board_leagues()
    if not counts:
        if verbose:
            print("no board to read; falling back to the default sport set",
                  flush=True)
        return list(DEFAULT_SPORTS)

    c, active = _probe_catalogue()
    cache = _load_resolution_cache()
    seen = measured_usefulness()
    volume = measured_volume()
    resolved_now: dict[str, list[str]] = {}
    teams = None            # built lazily; only split leagues need it

    chosen: list[str] = []
    skipped: list[str] = []
    for lg, n in sorted(counts.items(), key=lambda x: -x[1]):
        # A league the feed splits into competitions is resolved by which of
        # them our board's teams actually play in, rather than by one key.
        if lg in SPLIT_LEAGUES:
            keys = cache.get(lg)
            if keys is None:
                if teams is None:
                    teams = board_team_names()
                keys = resolve_split_league(c, lg, SPLIT_LEAGUES[lg],
                                            teams.get(lg, set()), active,
                                            verbose)
                resolved_now[lg] = keys
            if keys:
                # What was learned by STREAMING them outranks what team-name
                # overlap guessed at resolution time.
                chosen.extend(drop_proven_useless(keys, seen, lg, verbose,
                                                  volume))
                continue
            # Resolution found nothing -- an off-season, or team names the feed
            # spells differently. Fall back to the roll-up key if the league has
            # one, so a failed resolve never LOSES coverage we already had.
            #
            # But hold it to the SAME bar as every other key: upcoming events,
            # not merely listed as active. `active` is a property of the sport
            # in the catalogue, not of whether anything is scheduled -- so
            # esports_lol was taking a connection while having no fixture to
            # send, which is precisely the waste the reallocation exists to
            # undo, dialled deliberately.
            fallback = STREAM_SPORT_KEY.get(lg)
            if fallback and fallback in active and _has_events(c, fallback):
                skipped.append(f"{lg} ({n:,} rows): no competition matched; "
                               f"falling back to {fallback}")
                chosen.append(fallback)
            elif fallback and fallback in active:
                skipped.append(f"{lg} ({n:,} rows): no competition matched, "
                               f"and {fallback} has no upcoming events")
            else:
                skipped.append(f"{lg} ({n:,} rows): no competition under "
                               f"{SPLIT_LEAGUES[lg]!r} matched a board team")
            continue

        key = STREAM_SPORT_KEY.get(lg)
        if key is None:
            skipped.append(f"{lg} ({n:,} rows): not carried by the feed"
                           if lg in STREAM_SPORT_KEY else
                           f"{lg} ({n:,} rows): unmapped")
            continue
        if key not in active:
            skipped.append(f"{lg} ({n:,} rows): {key} not active")
            continue
        try:
            events = len(c.list_events(key))
        except Exception as e:  # noqa: BLE001 -- a probe must not stop the run
            skipped.append(f"{lg} ({n:,} rows): {key} probe failed: {e}")
            continue
        if not events:
            skipped.append(f"{lg} ({n:,} rows): {key} has no upcoming events")
            continue
        chosen.append(key)

    if resolved_now:
        merged = dict(cache)
        merged.update(resolved_now)
        _save_resolution_cache(merged)

    # Deduplicate while preserving order: a competition can be reached from two
    # leagues (the tennis roll-up and a WTA event), and one socket per key.
    chosen = list(dict.fromkeys(chosen))

    if len(chosen) > MAX_STREAMS:
        skipped.append(f"{len(chosen) - MAX_STREAMS} beyond the cap of "
                       f"{MAX_STREAMS} held on the bench")

    if verbose:
        print(f"board has {len(counts)} base league(s); "
              f"{len(chosen)} candidate stream(s)", flush=True)
        for s in skipped:
            print(f"  skip {s}", flush=True)
    if not chosen:
        # A readable board that maps to nothing used to return [], and main()
        # turned that into SystemExit -- so an UNREADABLE board fell back to
        # four sports while a readable one killed the process. The asymmetry
        # was the bug.
        if verbose:
            print("nothing on the board maps to a live feed key; "
                  "falling back to the default set", flush=True)
        return list(DEFAULT_SPORTS)
    return chosen


def stream_plan(verbose: bool = True) -> tuple[list[str], list[str]]:
    """(what to dial now, what is waiting for a slot).

    Ranked by board rows, so the cap truncates the least valuable candidates.
    The overflow is kept rather than discarded because a socket that turns out
    to carry nothing should hand its slot to the next candidate -- see
    Streamer._stall_watch. Which keys those are cannot be decided in advance,
    and the reason is worth stating precisely, because the first example of it
    was wrong: the `tennis` roll-up published ZERO rows over twenty minutes
    while tennis_atp_us_open published 1,955, which looked like a property of
    the key. It was not -- `tennis` was sitting out a 120s backoff wrongly
    applied to a resync request, and both produce now.

    That is the argument FOR measuring rather than against it. A static rule
    would have encoded the mistake permanently; a measurement demotes a socket
    while it carries nothing and takes it back when it starts.
    """
    ranked = sports_for_board(verbose)
    return ranked[:MAX_STREAMS], ranked[MAX_STREAMS:]


def list_in_season() -> None:
    """Sports with events in the last 24h, so a stream has something to carry."""
    from shared.feeds.parlayapi import ParlayClient
    c = ParlayClient()
    data, _ = c._get("/sports")
    rows = data if isinstance(data, list) else (data.get("data") or [])
    active = [r for r in rows if r.get("active")]
    # Mark what `--sports auto` would ACTUALLY open today, not a static tuple.
    # The old marker pointed at DEFAULT_SPORTS, which is now only the fallback,
    # so the listing would have advertised a set the collector no longer uses.
    dialled, bench = stream_plan(verbose=False)
    chosen, waiting = set(dialled), set(bench)
    print(f"{len(active)} active of {len(rows)} sports")
    for r in sorted(active, key=lambda r: (r.get("group") or "", r.get("key"))):
        key = r.get("key")
        mark = " *" if key in chosen else (" ." if key in waiting else "  ")
        print(f" {mark} {key:<38} {r.get('title')}")
    print(f"\n * = {len(chosen)} stream(s) `--sports auto` opens right now"
          f"\n . = {len(waiting)} on the bench, waiting for a slot")


def main() -> int:
    ap = argparse.ArgumentParser(description="headless ParlayAPI event logger")
    ap.add_argument("--sports", default="auto",
                    help="comma-separated sport keys, or 'auto' (default) to "
                         "stream every league on the board that the feed has "
                         "upcoming events for")
    ap.add_argument("--hours", type=float, default=None,
                    help="stop after N hours (default: run until killed)")
    ap.add_argument("--status-every", type=float, default=300.0)
    ap.add_argument("--heartbeats", action="store_true",
                    help="log heartbeat frames too; off by default because a "
                         "quiet slate would write gigabytes of liveness")
    ap.add_argument("--list", action="store_true",
                    help="show which sports are in season and exit")
    ap.add_argument("--log", action="store_true",
                    help="also append everything to data/logs/stream_YYYY-MM"
                         ".log; the scheduled service passes this, because "
                         "Task Scheduler gives it no console")
    args = ap.parse_args()

    if args.list:
        list_in_season()
        return 0

    if args.log:
        sys.stdout = _Tee(sys.stdout, log_path())
        sys.stderr = sys.stdout
        print(f"\n{'=' * 64}\nRUN START "
              f"{datetime.datetime.now():%a %Y-%m-%d %H:%M:%S}", flush=True)

    # BEFORE any probing or dialling. A second collector that gets as far as
    # opening sockets has already started refusing the first one.
    try:
        lock = acquire_single_instance()
    except AlreadyStreaming as e:
        print(f"not starting: {e}", flush=True)
        # Exit 0: another collector IS capturing, which is the desired state.
        # Non-zero here would make the doctor report a healthy system as broken
        # and burn the task's three restarts fighting a process that is fine.
        return 0

    bench: list[str] = []
    if args.sports.strip().lower() == "auto":
        sports, bench = stream_plan()
    else:
        sports = [s.strip() for s in args.sports.split(",") if s.strip()]
    if not sports:
        raise SystemExit("no sports given")

    s = Streamer(sports, log_heartbeats=args.heartbeats)
    s.bench = bench
    try:
        asyncio.run(s.run(seconds=args.hours * 3600 if args.hours else None,
                          status_every=args.status_every))
    except (KeyboardInterrupt, asyncio.CancelledError):
        # Ctrl+C is the ordinary way to end an unbounded session, and on 3.11+
        # asyncio.Runner delivers it as a CANCELLATION of the main task rather
        # than as KeyboardInterrupt. Catching only the latter is how the same
        # exit status went missing in prediction/parlay_ws.py.
        pass
    finally:
        s.report()
        print(f"RUN END {datetime.datetime.now():%a %Y-%m-%d %H:%M:%S} "
              f"(failed={s.failed})", flush=True)
        with contextlib.suppress(Exception):
            lock.close()        # the OS frees it anyway; this is just tidy
    # The status is read from the Streamer, not returned through the coroutine,
    # so it survives every way the run can end.
    return 1 if s.failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
