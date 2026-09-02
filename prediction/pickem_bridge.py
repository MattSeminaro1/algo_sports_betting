"""Local server the PrizePicks extension pushes into.

Three jobs, in order of how much they matter:

  1. CAPTURE what you actually place. The bet log has 10 settled entries and
     one with P&L recorded, against roughly 400 needed to detect a 20% edge.
     Manual logging is the binding constraint on ever knowing whether this
     works, and automatic capture removes it.
  2. Read the slip being built, so the overlay can price it before submission.
  3. Feed settlement later, so entries close themselves.

Same shape as dkex_bridge: the extension dials in, frames arrive as JSON, raw
frames are written verbatim before anything interprets them.

READ-ONLY TOWARD THE PAGE. Nothing here sends commands back. It observes the
slip you built and the entries you placed; it cannot build or submit either.

WHY RAW-FIRST, AGAIN
--------------------
Every parser written today against a guessed schema was wrong -- Kalshi's
sequence numbers were per-subscription not per-market, DKeX's deltas omitted
the fields the docs promised, and eight separate "signals" turned out to be
methodology artifacts. Capture first, interpret second, and keep the raw frames
so a parser fix is a re-read rather than a lost week of data.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import time
from pathlib import Path

from shared.bus import Bus
from shared.envelope import QUOTE, make

HOST = "127.0.0.1"
PORT = 8788                     # 8787 belongs to the DKeX bridge
VENUE = "prizepicks"

ROOT = Path(__file__).resolve().parent.parent
CAPTURE_DIR = ROOT / "data" / "pickem_capture"
SLIP_DIR = ROOT / "data" / "pickem_slips"
LIVE_DIR = ROOT / "data" / "pickem_live"

# Bodies above this are stubbed out of the raw capture. The board endpoints are
# the only ones that reach it, and their content is kept parsed elsewhere.
CAPTURE_BODY_MAX = 256 * 1024
# Hard ceiling on the raw capture per run. A debugging aid must never be able
# to fill a disk -- this one did.
CAPTURE_BUDGET = 64 * 1024 * 1024

# Account endpoints the app calls on its own. The bridge already SAW these --
# they sat in the raw capture, parsed by nothing -- which is why the
# Performance page had a lifetime deposit total from a hand-run poll and
# nothing since.
#
# Capturing them here is strictly better than polling for them:
#   * free -- no extra browser, no DataDome round trip, no credits
#   * no login of its own -- it rides your real Chrome session
#   * correctly timed -- these change when you open the app, place an entry or
#     move money, which is exactly when the app fetches them
#
# The cost is that it only updates while you are looking at PrizePicks. For
# settlement that lands overnight, see prediction/pp_account.py.
ACCOUNT_URL = "/users/current"
ENTRIES_URL = "/v1/entries"
# The transaction endpoint has never been observed, so matching it by URL means
# guessing a name. These hints are kept as the cheap first check --
TXN_HINTS = ("member_transactions", "transact", "wallet", "payment", "ledger",
             "cashier", "activity")
# -- but the reliable test is the BODY. A ledger row says what it is, whatever
# the route is called, so a list whose entries carry a direction word and an
# amount is treated as transactions even from an unrecognised URL. Guessing a
# URL is how the last eight candidates all missed.
TXN_KIND_WORDS = ("deposit", "withdraw", "cashout", "cash_out", "payout",
                  "purchase", "refund", "credit")
TXN_AMOUNT_KEYS = ("amount_cents", "amount", "amount_in_cents", "value_cents")


def _projection_rows(doc: dict) -> list[dict]:
    """Flatten a /projections JSON:API document into board rows.

    Same shape batch_pickem.parse produces from the scraped board, so callers
    can treat the live board and the snapshot identically: projection_id,
    player_display_name, league, stat_type, line_score, tier, start_time.
    """
    inc = {}
    for i in doc.get("included") or []:
        inc[(i.get("type"), str(i.get("id")))] = i.get("attributes") or {}

    rows = []
    for p in doc.get("data") or []:
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        pl_ref = (rel.get("new_player") or {}).get("data") or {}
        pl = inc.get(("new_player", str(pl_ref.get("id")))) or {}
        lg_ref = (rel.get("league") or {}).get("data") or {}
        lg = inc.get(("league", str(lg_ref.get("id")))) or {}
        line = a.get("line_score")
        if line is None:
            continue
        rows.append({
            "projection_id": str(p.get("id")),
            "player_display_name": pl.get("display_name") or pl.get("name"),
            "player_team": pl.get("team"),
            "league": lg.get("name") or a.get("league") or a.get("league_ppid"),
            "stat_type": a.get("stat_type"),
            "stat_display_name": a.get("stat_display_name"),
            "line_score": float(line),
            "tier": a.get("odds_type") or "standard",
            "odds_type": a.get("odds_type"),
            "status": a.get("status"),
            "start_time": a.get("start_time"),
            "is_promo": bool(a.get("is_promo")),
        })
    return rows

# PrizePicks' own API hosts. Everything else the page talks to -- analytics,
# session, CDN -- is noise for our purposes.
API_HOSTS = ("api.prizepicks.com", "api.prizepicks.net", "prizepicks.com/api")


def _looks_like_ledger(rows: list) -> bool:
    """True when a JSON:API `data` list looks like money moving in and out.

    Checked instead of trusting the URL, because the transaction endpoint has
    never been observed and eight guessed names all missed. A row carrying a
    direction word AND an amount is a ledger entry whatever the route is
    called.

    Deliberately strict: it must find BOTH, so it cannot match an entries list,
    which also has amounts -- `new_wager` rows carry no direction word.
    """
    if not isinstance(rows, list) or not rows:
        return False
    first = rows[0]
    if not isinstance(first, dict):
        return False
    attrs = first.get("attributes")
    if not isinstance(attrs, dict):
        attrs = first
    if not any(k in attrs for k in TXN_AMOUNT_KEYS):
        return False
    blob = " ".join(str(attrs.get(k, "")) for k in
                    ("type", "kind", "transaction_type", "category", "name"))
    blob = (blob + " " + str(first.get("type", ""))).lower()
    return any(w in blob for w in TXN_KIND_WORDS)


class PickemBridge:
    def __init__(self, bus: Bus | None = None, capture: bool = True):
        self.bus = bus
        self.capture = capture
        self.frames = 0
        self.api_frames = 0
        self.published = 0
        self.clients = 0
        self.heartbeats = 0
        self.slips = 0
        self._slip_fh = None
        self.board_rows = 0
        self.board_pushes = 0
        self.board_truncated = 0
        self.board_bad = 0
        self.account_rows = 0
        self.entry_rows = 0
        self.txn_rows = 0
        self.capture_bytes = 0
        self.capture_full = False
        self.by_kind: collections.Counter = collections.Counter()
        self.by_url: collections.Counter = collections.Counter()
        # Endpoints that look like they carry an entry/slip, surfaced so the
        # first capture session tells us where to point the parser.
        self.interesting: collections.Counter = collections.Counter()
        self._fh = None

    def _handle_file(self):
        if self._fh is None:
            CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
            path = CAPTURE_DIR / f"capture_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
            self._fh = path.open("a", encoding="utf-8")
            print(f"  capturing raw frames -> {path}")
        return self._fh

    def _write_capture(self, frame: dict) -> None:
        """Append a frame to the raw capture, WITHOUT the bulk payloads.

        Raising the body cap to 12MB so the live board would arrive intact had
        an unintended consequence: every /projections response -- fetched every
        few seconds, a couple of MB each -- was also being written verbatim
        here. Four hours of that filled the disk (418MB, and C: hit zero free).

        The board is already kept parsed in board_live.jsonl, so storing the raw
        copy bought nothing. Big bodies are replaced with a stub recording what
        was seen. Everything else is captured in full, which is the point of a
        raw log.

        A total budget then bounds the file regardless: capture is a debugging
        aid, and one must never be able to fill a disk.
        """
        f = dict(frame)
        body = f.get("data") or ""
        if len(body) > CAPTURE_BODY_MAX:
            f["data"] = ""
            f["body_omitted_bytes"] = len(body)
        line = json.dumps(f, separators=(",", ":")) + "\n"

        if self.capture_bytes + len(line) > CAPTURE_BUDGET:
            if not self.capture_full:
                self.capture_full = True
                print(f"  capture budget reached "
                      f"({CAPTURE_BUDGET // (1024*1024)}MB); still parsing "
                      f"live data, but no longer writing raw frames")
            return
        self._handle_file().write(line)
        self._fh.flush()
        self.capture_bytes += len(line)

    def _store_board(self, frame: dict) -> None:
        """Keep the LIVE board the page just fetched.

        board_latest.jsonl is a 17:00 snapshot; PrizePicks adds and moves lines
        all evening, so a leg added after the scrape resolved against nothing --
        which is exactly the "stat 'TB' matched none of the board's ['Walks']"
        failure. The page fetches the current board constantly and the hook
        already sees it; this just stops throwing it away.

        A truncated body is REJECTED rather than stored: half a board looks like
        a board with missing players, which is worse than no board at all.
        """
        if frame.get("truncated"):
            self.board_truncated += 1
            if self.board_truncated == 1:
                print(f"  /projections TRUNCATED at {len(frame.get('data') or '')}"
                      f" of {frame.get('full_bytes')} bytes -- reload the "
                      f"extension to pick up the raised cap")
            return
        body = frame.get("data") or ""
        if not body:
            return
        try:
            doc = json.loads(body)
        except json.JSONDecodeError:
            self.board_bad += 1
            return
        rows = _projection_rows(doc)
        if not rows:
            return
        # UPSERT, not a wholesale rewrite. This previously wrote every row it
        # had ever seen to board_live.jsonl on each /projections frame -- 63ms
        # and 4.3MB a time, half a gigabyte an hour, on a disk that has hit
        # zero twice. Only the rows that actually arrived are written now.
        from shared.boardstore import upsert

        self.board_rows += upsert(rows, source="live")
        self.board_pushes += 1

    def _store_account(self, frame: dict) -> int:
        """Route an account response into accountstore. Returns rows written.

        Never raises: this is a passenger on the capture path, and a schema
        change at PrizePicks must not take down slip capture, which is the
        thing you are actually looking at when it happens.
        """
        url = str(frame.get("url") or "")
        body = frame.get("data")
        if not body or not isinstance(body, str):
            return 0
        try:
            doc = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return 0
        try:
            from shared import accountstore
            # A LIST at the top level is /member_transactions, which wraps each
            # row in its own {"data": {...}} instead of the {"data": [...]} the
            # rest of this API uses. Handled first: doc.get() raises on a list,
            # and that exception silently dropped every transaction.
            if isinstance(doc, list):
                rows = accountstore.unwrap_transactions(doc)
                if not rows:
                    return 0
                n = accountstore.record_transactions(rows)
                self.txn_rows += n
                if n:
                    print(f"  transactions: {n} row(s) from "
                          f"{url.split('?')[0][:80]}")
                return n
            if not isinstance(doc, dict):
                return 0
            if ACCOUNT_URL in url:
                attrs = (doc.get("data") or {}).get("attributes") or {}
                if not attrs:
                    return 0
                accountstore.record_account(attrs)
                self.account_rows += 1
                return 1
            data = doc.get("data")
            if not isinstance(data, list) or not data:
                return 0
            if ENTRIES_URL in url:
                # `included` carries the legs: players, lines, sides and the
                # LIVE score per leg. Without it an entry is a total with no
                # visible contents, which is what the open-lineups view needs.
                n = accountstore.record_entries(data,
                                                included=doc.get("included"))
                self.entry_rows += n
                return n
            if any(h in url.lower() for h in TXN_HINTS) or _looks_like_ledger(data):
                n = accountstore.record_transactions(data)
                self.txn_rows += n
                if n:
                    # Worth saying out loud: this endpoint had never been seen,
                    # and finding it is what unblocks the deposits page.
                    print(f"  transactions endpoint found: "
                          f"{url.split('?')[0][:90]} ({n} rows)")
                return n
        except Exception as e:  # noqa: BLE001
            print(f"  account capture failed: {type(e).__name__}: {str(e)[:80]}")
        return 0

    def _write_slip(self, frame: dict) -> None:
        """Append a slip snapshot, and keep the newest one at a fixed path.

        The fixed path is what price_slip reads: "the slip on screen right now"
        needs no timestamp hunting, and a slip is superseded the moment it is
        edited.
        """
        SLIP_DIR.mkdir(parents=True, exist_ok=True)
        if self._slip_fh is None:
            path = SLIP_DIR / f"slips_{time.strftime('%Y%m%d')}.jsonl"
            self._slip_fh = path.open("a", encoding="utf-8")
        self._slip_fh.write(json.dumps(frame, separators=(",", ":")) + "\n")
        self._slip_fh.flush()
        (SLIP_DIR / "slip_latest.json").write_text(
            json.dumps(frame, indent=2), encoding="utf-8")

    def _classify(self, url: str, body: str) -> None:
        """Note endpoints whose payload smells like a slip or a placed entry.

        Deliberately keyword-based rather than schema-based: we do not know the
        schema yet, and that is the point of the session.
        """
        low = (body or "")[:4000].lower()
        for kw in ("entry", "wager", "slip", "lineup", "projection",
                   "payout", "multiplier", "settle"):
            if kw in low:
                self.interesting[f"{url.split('?')[0][:70]} :: {kw}"] += 1

    async def _serve(self, ws) -> None:
        self.clients += 1
        print(f"  extension connected; clients={self.clients}")
        try:
            async for raw in ws:
                self.frames += 1
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    frame = {"kind": "unparseable", "data": str(raw)[:2000]}

                kind = frame.get("kind", "?")
                self.by_kind[kind] += 1
                if kind == "dom_slip":
                    # The slip being built, read off the rendered page because
                    # it never crosses the network. Kept in its own file: it is
                    # a handful of frames among tens of thousands of streamed
                    # quotes, and it is the only one worth reading live.
                    self.slips += 1
                    self._write_slip(frame)
                    m = frame.get("multiplier")
                    print(f"  SLIP: {frame.get('n_side_tokens')} legs"
                          f"{f', {m}x displayed' if m else ''}")
                if kind == "hook_installed":
                    # Heartbeat, not page traffic. Counted separately so the
                    # report can tell "hook is alive but the page is quiet"
                    # apart from "nothing is capturing at all" -- those need
                    # completely different fixes and look identical otherwise.
                    self.heartbeats += 1
                    if self.heartbeats == 1:
                        print(f"  hook alive in the page: {frame.get('url', '')[:80]}"
                              f"  wsHooked={frame.get('wsHooked')}")
                url = str(frame.get("url") or "")
                if url:
                    self.by_url[url.split("?")[0][:80]] += 1
                if any(h in url for h in API_HOSTS):
                    self.api_frames += 1
                    self._classify(url, frame.get("data") or "")
                    if "/projections" in url:
                        self._store_board(frame)
                    else:
                        self._store_account(frame)

                if self.capture:
                    self._write_capture(frame)

                if self.bus is not None and any(h in url for h in API_HOSTS):
                    self.bus.publish(make(VENUE, QUOTE, url.split("?")[0][:120],
                                          {"kind": frame.get("kind"),
                                           "bytes": len(frame.get("data") or "")}))
                    self.published += 1
        except Exception as e:
            print(f"  connection error: {type(e).__name__}: {str(e)[:100]}")
        finally:
            self.clients -= 1
            print(f"  extension disconnected; {self.frames} frames")

    def report(self) -> None:
        traffic = self.frames - self.heartbeats
        print(f"\n--- {self.frames} frames ({traffic} page traffic, "
              f"{self.heartbeats} heartbeat), {self.api_frames} from PP APIs ---")
        if not self.frames:
            print("  NOTHING CAPTURED, and no heartbeat either. The hook is not")
            print("  running in the page. Usual cause: the tab was open before")
            print("  the extension was loaded -- content scripts do not inject")
            print("  into existing tabs. Reload the PrizePicks tab.")
            return
        if self.slips:
            print(f"  {self.slips} slip snapshot(s) read off the page -> "
                  f"{SLIP_DIR / 'slip_latest.json'}")
        if self.account_rows or self.entry_rows or self.txn_rows:
            print(f"  account: {self.account_rows} balance snapshot(s), "
                  f"{self.entry_rows} entry row(s), "
                  f"{self.txn_rows} transaction(s) -> Performance page")
        if self.board_rows:
            from shared.boardstore import DB_PATH, stats as board_stats
            s = board_stats()
            print(f"  live board: {self.board_rows} rows upserted over "
                  f"{self.board_pushes} push(es) -> {DB_PATH.name} "
                  f"({s['rows']} rows, {s['db_mb']} MB)")
        if self.board_truncated:
            print(f"  {self.board_truncated} /projections responses were "
                  f"TRUNCATED and discarded (reload the extension)")
        if self.heartbeats and not traffic:
            print("  Hook IS alive (heartbeats arriving) but the page sent no")
            print("  fetch/XHR/WebSocket traffic. The board was already loaded,")
            print("  or the app serves it from cache. Navigate between sports or")
            print("  build a slip to force real requests.")
        print("  by kind:")
        for k, n in self.by_kind.most_common():
            print(f"    {k:<18} {n}")
        print("  busiest endpoints:")
        for u, n in self.by_url.most_common(12):
            mark = " *" if any(h in u for h in API_HOSTS) else ""
            print(f"    {n:>5}  {u}{mark}")
        if self.interesting:
            print("\n  endpoints whose payload mentions entry/slip/payout:")
            for k, n in self.interesting.most_common(14):
                print(f"    {n:>5}  {k}")
        else:
            print("\n  No endpoint mentioned entry/slip/payout. Build a slip and")
            print("  place an entry while capturing, or the parser has nothing"
                  " to target.")

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
        if self._slip_fh:
            self._slip_fh.close()
            self._slip_fh = None


async def serve(bridge: PickemBridge, host: str = HOST, port: int = PORT,
                seconds: float | None = None) -> None:
    import websockets
    async with websockets.serve(bridge._serve, host, port, max_size=16 * 1024 * 1024):
        print(f"pickem bridge listening on ws://{host}:{port}")
        print("load the extension, then open https://app.prizepicks.com/")
        if seconds:
            await asyncio.sleep(seconds)
        else:
            print("Ctrl-C to stop.")
            await asyncio.Future()


def _main() -> None:
    ap = argparse.ArgumentParser(description="PrizePicks capture bridge")
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()
    b = PickemBridge(bus=Bus(), capture=True)
    try:
        asyncio.run(serve(b, port=args.port, seconds=args.seconds))
    except KeyboardInterrupt:
        pass
    finally:
        b.report()
        b.close()


if __name__ == "__main__":
    _main()
