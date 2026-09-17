"""The PrizePicks account: balance over time, and every placed entry.

WHAT THIS IS FOR
----------------
Two of the planned pages. "Deposited vs withdrawn" is the balance series;
grading and bankroll come from the entries.

MONEY IS INTEGER CENTS, NEVER FLOAT
-----------------------------------
The API already speaks cents (`amount_bet_cents`, `amount_won_cents`) and the
columns keep it that way. A float dollar amount accumulates representation
error over a summed column, which is precisely the query this table exists to
answer -- and a bankroll that disagrees with the app by a cent is a bankroll
nobody trusts.

NO PERSONAL DATA, DELIBERATELY
------------------------------
`/users/current` returns email, legal name, date of birth, home address and
phone number alongside the balances. None of it is stored. The money and the
counts are what the pages need, and this database is read by a web UI that is
about to be served over the LAN -- putting a date of birth behind one bearer
token would be a bad trade for data no page displays.

THE SERIES STARTS WHEN LOGGING STARTS
-------------------------------------
`deposited_amount` is a lifetime CUMULATIVE total, not a history: the app knows
what you have deposited in total, not when. So the level is known from the
first poll, and the series is built forward from snapshots -- today's row is
the baseline, and every later row is a delta against it. History that was never
recorded cannot be recovered, which is the argument for starting now rather
than after the page is built.

Per-transaction history would need a cashier/transactions endpoint. It has not
appeared in any captured traffic, because that page was never opened while the
extension was running -- see the note in docs/storage_plan.md (deleted 2026-09-16; see git history).
"""

from __future__ import annotations

import datetime
import json
import re
import time

from shared import db, results
from shared.names import name_key

_SCHEMA = """
-- One row per poll. ts is the primary key, so polling twice in a second is a
-- no-op rather than a duplicate; nothing here moves that fast.
CREATE TABLE IF NOT EXISTS account_snapshots(
    ts                   REAL PRIMARY KEY,
    credit_cents         INTEGER,
    withdrawable_cents   INTEGER,
    deposited_cents      INTEGER,
    won_cents            INTEGER,
    promo_cents          INTEGER,
    n_entries            INTEGER,
    entries_won          INTEGER
);

CREATE TABLE IF NOT EXISTS entries(
    entry_id        TEXT PRIMARY KEY,
    code            TEXT,
    result          TEXT,
    game_mode       TEXT,
    sport           TEXT,
    parlay_count    INTEGER,
    amount_bet_cents    INTEGER,
    amount_won_cents    INTEGER,
    amount_to_win_cents INTEGER,
    created_at      TEXT,
    updated_at      TEXT,
    -- Epoch of created_at, for the date filters. Declared HERE as well as
    -- being back-filled by ensure_column below: the migration only runs
    -- against a database that already exists, so a schema that omitted this
    -- left every FRESH install without the column. Found by the first test run
    -- against a clean database.
    created_ts      REAL,
    settled         INTEGER,
    -- The payout ladder THIS entry was actually written against, e.g.
    -- [[6.0], [3.0, 0.0, 0.0], [1.5, 0.0, 0.0]] for a 3-pick. Stored because
    -- it is ground truth for the table the EV math assumes: POWER_MULT is a
    -- constant in this codebase and was already wrong once (5.5x where the app
    -- paid 6.0x). A backtest that prices entries with an assumed ladder when
    -- the real one is on the row is measuring the wrong thing.
    payout_ladder   TEXT,
    -- Flags the payload has always carried and nothing read. Each one changes
    -- how a row must be counted:
    --
    --   pick_protection   a different product with a different ladder. Mixing
    --                     protected entries into a payout audit compares two
    --                     things that were never the same bet.
    --   is_perfect_lineup no leg LOST. It stays true when a leg PUSHES, which
    --                     is how a 3-pick quoted at 6.0x pays 3.0x and still
    --                     reads as a win -- a push walks the entry down the
    --                     ladder, it does not refund it.
    --   promo_tag         the payout was subsidised, so its multiplier is not
    --                     evidence about the board.
    pick_protection   INTEGER,
    is_perfect_lineup INTEGER,
    promo_tag         INTEGER,
    -- When it first settled, versus updated_at which moves on any change. The
    -- difference is how long money sits tied up in a graded entry.
    first_settled_at  TEXT,
    cashed_out_at     TEXT,
    -- The prediction ids of this entry's legs, from relationships.predictions.
    -- The ledger sweep carries these for EVERY entry while entry_legs only has
    -- rows for the handful a signed-in scrape caught, so this is the linkage
    -- that makes "which legs was this entry" answerable later -- and it is the
    -- worklist for filling entry_legs in.
    leg_ids           TEXT,
    -- Where the row came from: 'entries' (/v1/entries) or 'ledger' (mined out
    -- of a member_transactions object). The ledger is far more complete but
    -- carries no leg detail, so a consumer needs to know which it has.
    source          TEXT,
    -- The whole entry as the API sent it. Same argument as quotestore: the
    -- normalised columns answer today's questions, and the raw JSON is what
    -- lets a question nobody has asked yet be answered without re-fetching
    -- history that may no longer be available.
    raw             TEXT,
    ingest_ts       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_entries_created ON entries(created_at);
CREATE INDEX IF NOT EXISTS ix_entries_result  ON entries(result);

-- Money moving in and out of the account, as opposed to money moving through
-- entries. Kept separate from `entries` because a deposit is not a bet: netting
-- them into one ledger is what makes a bankroll figure impossible to check
-- against the app.
CREATE TABLE IF NOT EXISTS transactions(
    txn_id       TEXT PRIMARY KEY,
    kind         TEXT,      -- deposit | withdrawal | other
    amount_cents INTEGER,   -- always POSITIVE; direction lives in `kind`
    status       TEXT,
    method       TEXT,
    created_at   TEXT,
    ts           REAL,      -- epoch, so range filters never parse a string
    raw          TEXT,
    ingest_ts    REAL NOT NULL,
    -- THE ACCOUNT BALANCE AT THIS ROW, as PrizePicks recorded it. Present on
    -- every payload and read by nothing until now.
    --
    -- This is the only true bankroll record there is. Everything else infers
    -- one: behavior.funding() counts deposits and concludes "no persistent
    -- bankroll", which is right but coarse. These 147 points show the actual
    -- shape -- deposit, bet to zero, deposit again -- and they RECONCILE: the
    -- balance falls by exactly the stake on every entry_placed.
    credit_at_time_cents INTEGER,
    -- Promo balance at the same instant. Zero on all 147 rows so far, which
    -- is what proves a gifted entry is NOT free money -- see wager_is_gift.
    promo_at_time_cents  INTEGER,
    -- PrizePicks' own finer type: entry_placed, entry_won, entry_refunded,
    -- entry_unsettled, cashout, deposit, withdrawal. `kind` collapses these
    -- into money-direction buckets, which loses the distinction between a
    -- refund and an unsettle.
    txn_type     TEXT,
    -- The wager's is_gift flag, carried up so it can be counted.
    --
    -- IT DOES NOT MEAN THE STAKE WAS FREE. The obvious reading -- a comped
    -- entry, so its winnings are not really the bettor's performance -- is
    -- wrong, and acting on it would have moved reported ROI from +22.1% to
    -- +4.4% on a mistake. Checked against the balance walk: a gifted entry
    -- placed on 2026-08-04 dropped credit by exactly its $10 stake, and the
    -- promo balance is 0 on every row. The money was the bettor's. Whatever
    -- the flag marks, it is not a funding source, so it MUST NOT be used to
    -- adjust ROI without new evidence.
    wager_is_gift INTEGER,
    -- Promotion attached to the wager, when there is one (18 rows so far).
    promotion_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_txn_ts ON transactions(ts);
CREATE INDEX IF NOT EXISTS ix_txn_kind ON transactions(kind);

-- One row per leg of an entry, resolved from the JSON:API `included` block at
-- write time.
--
-- Resolved on the way in rather than stored raw because `included` is shared
-- across every entry in a response: keeping it per-entry would store the same
-- player and score objects once per entry that references them, and re-walking
-- the graph on every page render is work that only has one answer.
--
-- `score` is the LIVE stat value and `is_final` says whether it can still
-- move. Together they are what makes an open lineup readable: a leg is hit,
-- missed, or still live, and only the still-live ones need pricing.
CREATE TABLE IF NOT EXISTS entry_legs(
    leg_id      TEXT PRIMARY KEY,     -- prediction id
    entry_id    TEXT NOT NULL,
    player      TEXT,
    player_key  TEXT,
    team        TEXT,
    league      TEXT,
    stat        TEXT,
    line        REAL,
    side        TEXT,                 -- over | under
    odds_type   TEXT,                 -- standard | demon | goblin
    result      TEXT,                 -- pending | won | lost
    score       REAL,
    is_final    INTEGER,
    start_time  TEXT,
    ingest_ts   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_legs_entry ON entry_legs(entry_id);
CREATE INDEX IF NOT EXISTS ix_legs_result ON entry_legs(result);
"""

db.register(_SCHEMA)
# `entries` predates the performance page's date filtering. Its created_at is an
# offset-aware ISO string; SQLite can parse it, but a filter that re-parses text
# on every row is both slower and one format change away from silently matching
# nothing. The epoch is computed once, on write.
db.ensure_column("entries", "created_ts", "REAL")
db.ensure_column("entries", "payout_ladder", "TEXT")
db.ensure_column("entries", "source", "TEXT")
for _col, _type in (("credit_at_time_cents", "INTEGER"),
                    ("promo_at_time_cents", "INTEGER"),
                    ("txn_type", "TEXT"),
                    ("wager_is_gift", "INTEGER"),
                    ("promotion_id", "TEXT")):
    db.ensure_column("transactions", _col, _type)
for _col, _type in (("pick_protection", "INTEGER"),
                    ("is_perfect_lineup", "INTEGER"),
                    ("promo_tag", "INTEGER"),
                    ("first_settled_at", "TEXT"),
                    ("cashed_out_at", "TEXT"),
                    ("leg_ids", "TEXT")):
    db.ensure_column("entries", _col, _type)

# The result vocabulary lives in shared/results.py, which imports nothing and
# touches no database. Re-exported here for the callers that already say
# accountstore.VOID; results.py explains at length why the definition itself
# must not live in this module.
_SETTLED = set(results.spellings(results.SETTLED))
VOID = results.VOID
_VOID_SQL = results.sql_in("result", VOID)
_VOID_ARGS = list(results.spellings(VOID))


def _cents(v) -> int | None:
    """Dollars or cents from the API to integer cents.

    /users/current reports dollars as numbers; /v1/entries reports cents in
    *_cents fields. Callers say which by choosing the helper, so this one only
    has to survive a string or a None.
    """
    if v is None:
        return None
    try:
        return int(round(float(v) * 100))
    except (TypeError, ValueError):
        return None


def _int(v) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _epoch(iso) -> float | None:
    """Offset-aware ISO 8601 to epoch seconds.

    PrizePicks stamps entries like '2026-08-30T13:15:46.958-04:00'. The offset
    matters: dropping it would shift every timestamp by the local UTC offset,
    which silently moves entries across the boundary of a "last 30 days"
    filter. A naive string is assumed local rather than guessed at as UTC.
    """
    if not iso:
        return None
    s = str(iso).strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def record_account(attrs: dict, now: float | None = None) -> bool:
    """Store one balance snapshot from /users/current attributes.

    Takes the attributes dict rather than the whole response so the caller has
    to have unwrapped it, and so nothing accidental (the email, the address)
    can be passed through into a column.
    """
    now = time.time() if now is None else now
    row = (now,
           _cents(attrs.get("credit")),
           _cents(attrs.get("withdrawable_credit")),
           _cents(attrs.get("deposited_amount")),
           _cents(attrs.get("amount_won")),
           _cents(attrs.get("promo")),
           _int(attrs.get("number_of_entries")),
           _int(attrs.get("entries_won")))
    con = db.connect()
    with db.write_lock:
        con.execute(
            """INSERT INTO account_snapshots VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(ts) DO NOTHING""", row)
        con.commit()
    return True


def _index_included(included: list | None) -> dict:
    """(type, id) -> object, for resolving JSON:API relationships."""
    out = {}
    for x in included or []:
        if isinstance(x, dict) and x.get("type") and x.get("id") is not None:
            out[(x["type"], str(x["id"]))] = x
    return out


def _rel(obj: dict, name: str, idx: dict) -> dict | None:
    """Follow a to-one relationship into the included index."""
    ref = ((obj.get("relationships") or {}).get(name) or {}).get("data")
    if not isinstance(ref, dict):
        return None
    return idx.get((ref.get("type"), str(ref.get("id"))))


def resolve_legs(entry: dict, idx: dict) -> list[dict]:
    """Flatten one entry's predictions into leg rows.

    The graph is prediction -> {new_player, projection -> stat_type, score}.
    Everything the open-lineups view needs is on that path: who, what stat,
    what line, which side, where the stat currently stands, and whether it can
    still move.
    """
    refs = ((entry.get("relationships") or {}).get("predictions") or {}).get("data")
    legs = []
    for ref in refs or []:
        pred = idx.get((ref.get("type"), str(ref.get("id"))))
        if not pred:
            continue
        a = pred.get("attributes") or {}
        player = _rel(pred, "new_player", idx) or {}
        pa = player.get("attributes") or {}
        proj = _rel(pred, "projection", idx) or {}
        pra = proj.get("attributes") or {}
        stat = _rel(proj, "stat_type", idx) or {}
        score = _rel(pred, "score", idx) or {}
        sa = score.get("attributes") or {}
        legs.append({
            "leg_id": str(pred.get("id")),
            "player": pa.get("display_name") or pa.get("name"),
            "team": pa.get("team"),
            "league": pa.get("league") or pra.get("league"),
            "stat": (stat.get("attributes") or {}).get("name"),
            "line": a.get("line_score"),
            "side": (a.get("wager_type") or "").lower() or None,
            "odds_type": a.get("odds_type"),
            # effective_result carries overrides; prefer it over `result`.
            "result": (a.get("effective_result") or a.get("result") or "").lower()
                      or None,
            "score": sa.get("score"),
            "is_final": bool(sa.get("is_final")),
            "start_time": pra.get("start_time") or pra.get("board_time"),
        })
    return legs


def record_legs(entry_id: str, legs: list[dict], now: float | None = None) -> int:
    now = time.time() if now is None else now
    vals = []
    for l in legs:
        if not l.get("leg_id"):
            continue
        player = l.get("player") or ""
        vals.append((l["leg_id"], str(entry_id), player,
                     name_key(player) if player else None,
                     l.get("team"), l.get("league"), l.get("stat"),
                     float(l["line"]) if l.get("line") is not None else None,
                     l.get("side"), l.get("odds_type"), l.get("result"),
                     float(l["score"]) if l.get("score") is not None else None,
                     1 if l.get("is_final") else 0, l.get("start_time"), now))
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            """INSERT INTO entry_legs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(leg_id) DO UPDATE SET
                 result=excluded.result, score=excluded.score,
                 is_final=excluded.is_final, ingest_ts=excluded.ingest_ts""",
            vals)
        con.commit()
    return len(vals)


def _flag(v) -> int | None:
    """A tri-state: 1, 0, or 'the payload did not say'.

    Not `bool(v)`. A missing flag stored as 0 is indistinguishable from a flag
    the API explicitly set false, and the upsert COALESCEs on NULL -- so
    flattening the difference would let a source that omits the field pin it to
    false forever.
    """
    return None if v is None else (1 if v else 0)


def _leg_ids(entry: dict) -> str | None:
    """The prediction ids of an entry's legs, comma-joined.

    Order is preserved as sent. Stored as text rather than a join table because
    it is a worklist, not a dimension: entry_legs is where a leg becomes a row
    with a player and a line on it, and that needs a signed-in fetch these ids
    are the input to.
    """
    data = ((entry.get("relationships") or {}).get("predictions") or {}
            ).get("data")
    ids = [str(p["id"]) for p in (data or []) if isinstance(p, dict) and
           p.get("id")]
    return ",".join(ids) or None


def backfill_from_raw() -> int:
    """Fill the flag columns for entries stored before they existed.

    Everything here was already on disk inside `raw` -- this re-reads what was
    captured rather than re-fetching anything, so it works with no session and
    cannot be rate limited. Returns rows updated.
    """
    con = db.connect()
    rows = con.execute(
        """SELECT entry_id, raw FROM entries
           WHERE raw IS NOT NULL AND leg_ids IS NULL""").fetchall()
    vals = []
    for r in rows:
        try:
            e = json.loads(r["raw"])
        except (ValueError, TypeError):
            continue
        a = e.get("attributes") or {}
        vals.append((_flag(a.get("pick_protection")),
                     _flag(a.get("is_perfect_lineup")),
                     _flag(a.get("promo_tag")),
                     a.get("first_settled_at"), a.get("cashed_out_at"),
                     _leg_ids(e), r["entry_id"]))
    if not vals:
        return 0
    with db.write_lock:
        con.executemany(
            """UPDATE entries SET
                 pick_protection   = COALESCE(?, pick_protection),
                 is_perfect_lineup = COALESCE(?, is_perfect_lineup),
                 promo_tag         = COALESCE(?, promo_tag),
                 first_settled_at  = COALESCE(?, first_settled_at),
                 cashed_out_at     = COALESCE(?, cashed_out_at),
                 leg_ids           = COALESCE(?, leg_ids)
               WHERE entry_id = ?""", vals)
        con.commit()
    return len(vals)


def backfill_transaction_fields() -> int:
    """Fill the ledger columns from payloads already on disk.

    Like backfill_from_raw for entries: no session, no network, nothing that
    can be rate limited. Every field here was in `raw` the whole time.
    """
    con = db.connect()
    rows = con.execute(
        """SELECT txn_id, raw FROM transactions
           WHERE raw IS NOT NULL AND txn_type IS NULL""").fetchall()
    vals = []
    for r in rows:
        try:
            d = json.loads(r["raw"])
        except (ValueError, TypeError):
            continue
        a = d.get("attributes") or {}
        obj = ((a.get("object") or {}).get("data") or {})
        oa = obj.get("attributes") or {}
        promo = ((obj.get("relationships") or {}).get("promotion") or {})
        vals.append((
            _int(a.get("credit_at_time_cents")),
            _int(a.get("promo_at_time_cents")),
            a.get("transaction_type"),
            _flag(oa.get("is_gift")) if obj.get("type") == "new_wager" else None,
            ((promo.get("data") or {}).get("id")),
            r["txn_id"]))
    if not vals:
        return 0
    with db.write_lock:
        con.executemany(
            """UPDATE transactions SET
                 credit_at_time_cents = COALESCE(?, credit_at_time_cents),
                 promo_at_time_cents  = COALESCE(?, promo_at_time_cents),
                 txn_type             = COALESCE(?, txn_type),
                 wager_is_gift        = COALESCE(?, wager_is_gift),
                 promotion_id         = COALESCE(?, promotion_id)
               WHERE txn_id = ?""", vals)
        con.commit()
    return len(vals)


def credit_series(limit: int = 500) -> list[dict]:
    """The account balance after each LEDGER row, oldest first.

    Named `credit_` and not `balance_` because balance_series() already exists
    further down this file and reads `account_snapshots` -- a different source
    (periodic polls of the balance) at a different grain (whenever the poller
    ran). Defining a second `balance_series` silently shadowed it: the later
    definition won, and this one returned snapshot columns under ledger names.

    The only bankroll record that is not an inference. behavior.funding()
    counts deposits and concludes there is no persistent bankroll, which is
    correct and coarse; this shows the shape -- deposit, bet down to zero,
    deposit again -- and the zero-touches are the part worth seeing.

    Reconciles: on every entry_placed the balance falls by exactly the stake,
    which is what established that a gifted entry costs real money.
    """
    rows = db.connect().execute(
        """SELECT created_at, ts, txn_type, kind, amount_cents,
                  credit_at_time_cents, promo_at_time_cents, wager_is_gift
           FROM transactions
           WHERE credit_at_time_cents IS NOT NULL AND ts IS NOT NULL
           ORDER BY ts DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def credit_stats() -> dict:
    """What the credit series says, in numbers a page can lead with."""
    pts = credit_series(limit=100000)
    if not pts:
        return {"n": 0}
    bal = [p["credit_at_time_cents"] for p in pts]
    zero = sum(1 for b in bal if b == 0)
    return {
        "n": len(pts), "current_cents": bal[-1],
        "peak_cents": max(bal), "trough_cents": min(bal),
        "mean_cents": sum(bal) / len(bal),
        "times_at_zero": zero,
        "share_at_zero": zero / len(bal),
        "first": pts[0]["created_at"], "last": pts[-1]["created_at"],
        # The number that says why there are 31 deposits: the account is not a
        # bankroll being managed, it is topped up to fund the next entry.
        "why": (f"balance hit exactly $0 on {zero} of {len(pts)} "
                f"transactions ({zero / len(pts):.0%})"),
    }


def missing_legs() -> list[dict]:
    """Entries whose legs are named in `leg_ids` but absent from entry_legs.

    This is the shape of the account gap, stated exactly rather than as a
    feeling that the scrape is behind: the ledger knows 152 legs exist and
    entry_legs has 23 of them, because only a signed-in fetch carries the
    player and the line.
    """
    out = []
    for r in db.connect().execute(
            """SELECT e.entry_id, e.created_at, e.result, e.parlay_count,
                      e.leg_ids,
                      (SELECT COUNT(*) FROM entry_legs l
                        WHERE l.entry_id = e.entry_id) AS have
               FROM entries e
               WHERE e.leg_ids IS NOT NULL
               ORDER BY e.created_at DESC"""):
        ids = [i for i in (r["leg_ids"] or "").split(",") if i]
        if len(ids) > (r["have"] or 0):
            out.append({"entry_id": r["entry_id"], "created_at": r["created_at"],
                        "result": r["result"], "parlay_count": r["parlay_count"],
                        "want": len(ids), "have": r["have"] or 0,
                        "leg_ids": ids})
    return out


def record_entries(entries: list[dict], now: float | None = None,
                   included: list | None = None, source: str = "entries") -> int:
    """Upsert entries from /v1/entries `data`. Returns rows written.

    `included` is the rest of the JSON:API document. Passing it also stores the
    resolved legs, which is what the open-lineups view reads.
    """
    now = time.time() if now is None else now
    vals = []
    for e in entries:
        a = e.get("attributes") or {}
        eid = a.get("uuid") or e.get("id")
        if not eid:
            continue
        result = (a.get("result") or "").lower() or None
        ladder = a.get("full_payout_multipliers") or a.get("payout_multipliers")
        vals.append((
            str(eid), a.get("code"), result, a.get("game_mode"), a.get("sport"),
            _int(a.get("parlay_count")),
            _int(a.get("amount_bet_cents")),
            _int(a.get("amount_won_cents")),
            _int(a.get("amount_to_win_cents")),
            a.get("created_at"), a.get("updated_at"),
            1 if result in _SETTLED else 0,
            json.dumps(ladder, separators=(",", ":")) if ladder else None,
            _flag(a.get("pick_protection")),
            _flag(a.get("is_perfect_lineup")),
            _flag(a.get("promo_tag")),
            a.get("first_settled_at"), a.get("cashed_out_at"),
            _leg_ids(e),
            source,
            json.dumps(e, separators=(",", ":"), default=str),
            now,
            _epoch(a.get("created_at")),
        ))
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            """INSERT INTO entries(entry_id,code,result,game_mode,sport,
                   parlay_count,amount_bet_cents,amount_won_cents,
                   amount_to_win_cents,created_at,updated_at,settled,
                   payout_ladder,pick_protection,is_perfect_lineup,promo_tag,
                   first_settled_at,cashed_out_at,leg_ids,
                   source,raw,ingest_ts,created_ts)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(entry_id) DO UPDATE SET
                 result=excluded.result,
                 amount_won_cents=excluded.amount_won_cents,
                 updated_at=excluded.updated_at,
                 settled=excluded.settled,
                 payout_ladder=COALESCE(excluded.payout_ladder,
                                        entries.payout_ladder),
                 -- COALESCE throughout: the two sources carry different
                 -- subsets of these, so a later sweep must be able to ADD a
                 -- field without a source that omits it erasing one.
                 pick_protection=COALESCE(excluded.pick_protection,
                                          entries.pick_protection),
                 is_perfect_lineup=COALESCE(excluded.is_perfect_lineup,
                                            entries.is_perfect_lineup),
                 promo_tag=COALESCE(excluded.promo_tag, entries.promo_tag),
                 first_settled_at=COALESCE(excluded.first_settled_at,
                                           entries.first_settled_at),
                 cashed_out_at=COALESCE(excluded.cashed_out_at,
                                        entries.cashed_out_at),
                 leg_ids=COALESCE(excluded.leg_ids, entries.leg_ids),
                 -- 'entries' wins over 'ledger': only that path carries legs,
                 -- so a later ledger sweep must not relabel a richer row.
                 source=CASE WHEN entries.source='entries' THEN entries.source
                             ELSE excluded.source END,
                 raw=excluded.raw,
                 ingest_ts=excluded.ingest_ts,
                 created_ts=excluded.created_ts""", vals)
        con.commit()

    if included is not None:
        idx = _index_included(included)
        for e in entries:
            a = e.get("attributes") or {}
            eid = a.get("uuid") or e.get("id")
            if eid:
                record_legs(str(eid), resolve_legs(e, idx), now)
    return len(vals)


# The real vocabulary, read off 185 captured /member_transactions rows rather
# than guessed. Guessing produced a live bug: "cashout" was in the withdrawal
# list, and it is not a withdrawal -- it is cashing a BET out early, which pays
# INTO the balance (+1187 in the capture). Counting it as money leaving the
# account would have overstated withdrawals and understated betting returns.
#
# The four categories exist because "deposited vs withdrawn" is a question
# about money crossing the account boundary, and most rows do not: an entry
# stake and its payout move money around INSIDE it. Folding those into either
# total is what makes a bankroll figure disagree with the app.
_MONEY_IN = {"deposit"}
_MONEY_OUT = {"withdrawal"}
_STAKE = {"entry_placed", "entry_unsettled"}
_RETURN = {"entry_won", "entry_refunded", "cashout"}

# Sign convention observed on every captured row: money leaving the balance is
# negative, money arriving is positive. Used to CHECK the mapping, never to
# replace it -- see `classify`.
_EXPECTED_SIGN = {"deposit": +1, "withdrawal": -1, "stake": -1, "return": +1}


def classify(kind: str | None) -> str:
    """One of deposit | withdrawal | stake | return | other.

    Exact matching on the vendor's own `transaction_type`, not substring
    sniffing: "cashout" contains "cash" and "out" and means the opposite of
    what that suggests. An unrecognised type becomes "other" and is surfaced
    with its count rather than folded into a total it may not belong in.
    """
    k = (kind or "").strip().lower().replace("-", "_")
    if k in _MONEY_IN:
        return "deposit"
    if k in _MONEY_OUT:
        return "withdrawal"
    if k in _STAKE:
        return "stake"
    if k in _RETURN:
        return "return"
    return "other"


def sign_disagrees(kind: str, amount_cents) -> bool:
    """True when the amount's sign contradicts the mapped direction.

    A withdrawal that arrives positive, or a deposit that arrives negative,
    means either the vocabulary changed or the row is something else wearing a
    familiar name. Reported rather than corrected: silently trusting one of two
    disagreeing signals is how a wrong total looks right.
    """
    want = _EXPECTED_SIGN.get(kind)
    if want is None or not isinstance(amount_cents, (int, float)) or amount_cents == 0:
        return False
    return (amount_cents > 0) != (want > 0)


def unwrap_transactions(doc) -> list[dict]:
    """Pull transaction objects out of whatever envelope they arrived in.

    /member_transactions returns a LIST of {"data": {...}} objects, not the
    {"data": [...]} that the rest of this API uses. That difference silently
    dropped every transaction: `doc.get("data")` raises on a list, the caller
    swallowed it, and the store stayed empty while the page said "no
    transaction history yet".
    """
    out = []
    if isinstance(doc, dict):
        doc = doc.get("data", doc)
    if isinstance(doc, dict):
        doc = [doc]
    for row in doc if isinstance(doc, list) else []:
        if not isinstance(row, dict):
            continue
        inner = row.get("data") if isinstance(row.get("data"), dict) else row
        if not isinstance(inner, dict):
            continue
        # Must be identifiable as a row. An empty dict is not a transaction,
        # and letting one through would insert a null-keyed record.
        if inner.get("attributes") is not None or inner.get("id") is not None:
            out.append(inner)
    return out


def _as_transaction_rows(rows) -> list[dict]:
    """Either envelope shape -> a flat list of JSON:API resource objects."""
    if rows and isinstance(rows, list) and isinstance(rows[0], dict)             and rows[0].get("attributes") is not None:
        return rows
    return unwrap_transactions(rows)


def _transaction_values(r: dict, now: float) -> tuple | None:
    """One resource object -> the column tuple record_transactions writes.

    Shared with reconcile_transactions so the check compares exactly what the
    write would store. A reconciler with its own copy of this normalization
    would eventually disagree with the writer and report a "mismatch" that is
    really two parsers drifting apart.
    """
    a = r.get("attributes") if isinstance(r.get("attributes"), dict) else r
    tid = (r.get("id") or a.get("id") or a.get("uuid")
           or a.get("transaction_id"))
    if tid is None:
        return None
    cents = a.get("amount_cents")
    if cents is None:
        cents = _cents(a.get("amount"))
    created = (a.get("created_at") or a.get("processed_at")
               or a.get("completed_at") or a.get("date"))
    # transaction_type first: it is the field this endpoint actually uses,
    # and `type` on the wrapper is the JSON:API resource name
    # ("member_transaction") for every row, which classifies nothing.
    kind = classify(a.get("transaction_type") or a.get("kind")
                    or a.get("type") or r.get("type"))
    # Stored POSITIVE with direction in `kind`; the feed's sign is a check,
    # not the source of truth.
    return (str(tid), kind,
            abs(_int(cents)) if _int(cents) is not None else None,
            a.get("status"), a.get("method") or a.get("payment_method"),
            created, _epoch(created),
            json.dumps(r, separators=(",", ":"), default=str), now)


def record_transactions(rows, now: float | None = None) -> int:
    """Upsert transactions. Accepts either envelope shape."""
    now = time.time() if now is None else now
    vals = [v for v in (_transaction_values(r, now)
                        for r in _as_transaction_rows(rows)) if v is not None]
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        # Columns NAMED, not positional. `INSERT INTO transactions VALUES(...)`
        # broke the moment the table gained the credit/txn_type columns, which
        # is a schema change failing eighteen tests that have nothing to do
        # with it. The new fields are filled by backfill_transaction_fields
        # from `raw`, so this insert deliberately does not carry them.
        con.executemany(
            """INSERT INTO transactions(
                 txn_id, kind, amount_cents, status, method, created_at, ts,
                 raw, ingest_ts)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(txn_id) DO UPDATE SET
                 kind=excluded.kind, amount_cents=excluded.amount_cents,
                 status=excluded.status, created_at=excluded.created_at,
                 ts=excluded.ts, raw=excluded.raw,
                 ingest_ts=excluded.ingest_ts""", vals)
        con.commit()
    return len(vals)


# The columns a reconciliation compares. `raw` and `ingest_ts` are left out on
# purpose: raw is re-serialized on every fetch (key order, a live field like a
# balance embedded in the wager) and ingest_ts is "when we last saw it", so
# both differ on every run and would report every row as changed.
_RECONCILE_COLS = ("kind", "amount_cents", "status", "created_at")


def reconcile_transactions(rows, month: str | None = None,
                           now: float | None = None) -> dict:
    """Compare what PrizePicks reports against what is stored, then fix it.

    The live capture (BoardLive.Relay) only sees the ledger pages the browser
    happens to fetch, and it can miss a row or store one before it settled
    (a withdrawal that is `pending` at capture and `completed` a day later).
    This is the check that says so out loud instead of trusting either path:

      missing    in the feed, not stored            -> inserted
      changed    stored, but kind/amount/status/created_at differ -> updated
      unchanged  identical
      extra      stored under `month` (the feed's own local-time YYYY-MM,
                 matched on created_at's text prefix), absent from the feed.
                 REPORTED, NEVER DELETED: a money record is not removed on
                 the strength of one page that may simply have been partial.

    Returns the counts plus a few example ids for each non-clean bucket, so a
    human can look one up without re-running anything.
    """
    now = time.time() if now is None else now
    vals = [v for v in (_transaction_values(r, now)
                        for r in _as_transaction_rows(rows)) if v is not None]
    feed = {v[0]: dict(zip(_RECONCILE_COLS, (v[1], v[2], v[3], v[5])))
            for v in vals}
    con = db.connect()
    stored = {}
    ids = list(feed)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in con.execute(
                f"SELECT txn_id, {', '.join(_RECONCILE_COLS)} FROM transactions "
                f"WHERE txn_id IN ({','.join('?' * len(chunk))})", chunk):
            stored[r["txn_id"]] = {c: r[c] for c in _RECONCILE_COLS}

    missing = [t for t in feed if t not in stored]
    changed = [t for t in feed if t in stored and stored[t] != feed[t]]
    extra = []
    if month:
        extra = [r["txn_id"] for r in con.execute(
            "SELECT txn_id FROM transactions WHERE substr(created_at, 1, 7) = ?",
            (month,)) if r["txn_id"] not in feed]

    written = record_transactions(rows) if vals else 0
    return {"fetched": len(feed), "missing": len(missing),
            "changed": len(changed),
            "unchanged": len(feed) - len(missing) - len(changed),
            "extra": len(extra), "written": written,
            "examples": {"missing": missing[:5], "changed": changed[:5],
                         "extra": extra[:5]}}


def lifetime_deposit_gap(account_deposited_cents: int | None) -> dict:
    """/users/current's lifetime deposited_amount against the ledger's sum.

    The one independent total there is: PrizePicks' own lifetime figure,
    reported by a different endpoint from the one the ledger walk reads. When
    the ledger sums to LESS, whole months are missing from the store -- which
    is exactly what a two-month daily walk cannot notice on its own (see
    ledger_coverage for the $780-against-$3,444.50 case this was).

    A positive gap is not automatically a fault: /member_transactions may
    simply not serve history that old. The caller walks deeper once and
    reports whatever gap survives that.
    """
    ledger = db.connect().execute(
        "SELECT COALESCE(SUM(amount_cents), 0) s FROM transactions "
        "WHERE kind = 'deposit'").fetchone()["s"]
    gap = (account_deposited_cents - ledger
           if account_deposited_cents is not None else None)
    return {"account_cents": account_deposited_cents,
            "ledger_cents": ledger, "gap_cents": gap}


# Defined once, server-side, so the label and the boundary cannot disagree --
# a page that computes its own cutoff will eventually round a day differently
# from the query it labels.
RANGES = ("7d", "30d", "90d", "ytd", "1y", "all")
RANGE_LABELS = {"7d": "last 7 days", "30d": "last 30 days",
                "90d": "last 90 days", "ytd": "this year",
                "1y": "last 12 months", "all": "all time"}


# A specific calendar month, "YYYY-MM". Unlike the trailing windows these have
# an UPPER bound too, which is why range_bounds exists alongside range_start.
_MONTH_KEY = re.compile(r"^(\d{4})-(\d{2})$")


def range_start(rng: str, now: float | None = None) -> float | None:
    """Epoch cutoff for a named range. None means no lower bound.

    Trailing windows are exact multiples of a day rather than calendar months,
    because "last month" on the 31st has no unambiguous calendar answer. `ytd`
    is the one calendar boundary, and is local -- a year that started at 00:00
    UTC would begin on 31 December for anyone west of Greenwich.
    """
    return range_bounds(rng, now)[0]


def range_bounds(rng: str,
                 now: float | None = None) -> tuple[float | None, float | None]:
    """(start, end) epochs for a range. None on either side means unbounded.

    Every window except a named month is open-ended at the top, because a
    trailing window ends at now by definition. A month is the one range that
    can be entirely in the past, so it needs a ceiling -- without one,
    "2026-08" would silently mean "August onwards".
    """
    now = time.time() if now is None else now

    m = _MONTH_KEY.match(rng or "")
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if not 1 <= mo <= 12:
            return None, None
        # NAIVE datetimes, converted by .timestamp(), which applies the local
        # offset in force ON THAT DATE. Stamping a fixed tzinfo taken from
        # today would apply today's offset to every month, so a month on the
        # far side of a daylight-saving change would start and end an hour
        # out -- and the month boundary is exactly where a misplaced hour
        # moves a transaction into the wrong bucket.
        start = datetime.datetime(y, mo, 1)
        end = (datetime.datetime(y + 1, 1, 1) if mo == 12
               else datetime.datetime(y, mo + 1, 1))
        return start.timestamp(), end.timestamp()

    if rng == "all":
        return None, None
    if rng == "ytd":
        d = datetime.datetime.fromtimestamp(now).astimezone()
        return d.replace(month=1, day=1, hour=0, minute=0, second=0,
                         microsecond=0).timestamp(), None
    days = {"7d": 7, "30d": 30, "90d": 90, "1y": 365}.get(rng)
    if days is None:
        return None, None
    return now - days * 86400.0, None


def months() -> list[dict]:
    """Every calendar month the account has data for, newest first.

    Derived from the data rather than listed, so the dropdown shows exactly
    what exists and grows on its own when an older month is fetched. Listing
    twelve months of 2026 up front would offer eleven that return nothing,
    which reads as the filter being broken rather than the ledger being short.
    """
    con = db.connect()
    seen: dict[str, dict] = {}
    for table, col in (("transactions", "created_at"),
                       ("entries", "created_at")):
        for r in con.execute(
                f"""SELECT strftime('%Y-%m', {col}) AS m, COUNT(*) AS n
                    FROM {table} WHERE {col} IS NOT NULL
                    GROUP BY m"""):
            if not r["m"]:
                continue
            d = seen.setdefault(r["m"], {"key": r["m"], "transactions": 0,
                                         "entries": 0})
            d["transactions" if table == "transactions" else "entries"] = r["n"]
    out = []
    for key in sorted(seen, reverse=True):
        d = seen[key]
        y, mo = key.split("-")
        d["label"] = (datetime.date(int(y), int(mo), 1).strftime("%B %Y"))
        out.append(d)
    return out


def is_valid_range(rng: str) -> bool:
    """A named window, or a month the data actually has."""
    return rng in RANGES or rng in {m["key"] for m in months()}


def _month_label(rng: str) -> str:
    m = _MONTH_KEY.match(rng or "")
    if not m:
        return rng
    return datetime.date(int(m.group(1)), int(m.group(2)), 1).strftime("%B %Y")


def performance(rng: str = "30d", now: float | None = None) -> dict:
    """Deposits, withdrawals and entry results over one window."""
    now = time.time() if now is None else now
    rng = rng if is_valid_range(rng) else "30d"
    start, end = range_bounds(rng, now)
    con = db.connect()

    def window(col):
        """Both bounds. A month is the only range with a ceiling, and omitting
        it would make '2026-08' mean 'August onwards'."""
        parts, args = [], []
        if start is not None:
            parts.append(f"{col} >= ?")
            args.append(start)
        if end is not None:
            parts.append(f"{col} < ?")
            args.append(end)
        return (" WHERE " + " AND ".join(parts)) if parts else "", args

    where, args = window("ts")
    t = con.execute(
        f"""SELECT kind, COUNT(*) n, SUM(amount_cents) cents
            FROM transactions{where} GROUP BY kind""", args).fetchall()
    by_kind = {r["kind"]: {"n": r["n"], "cents": r["cents"] or 0} for r in t}
    dep = by_kind.get("deposit", {}).get("cents", 0)
    wdr = by_kind.get("withdrawal", {}).get("cents", 0)
    # Stakes and returns move money INSIDE the account, so they are reported
    # separately and never folded into deposited/withdrawn. They are also the
    # more complete betting record: the ledger has every entry ever placed,
    # where the entries table only has what a capture happened to see.
    staked_txn = by_kind.get("stake", {}).get("cents", 0)
    returned_txn = by_kind.get("return", {}).get("cents", 0)

    # Voids out of both sides of ROI -- see the long note in pnl(). A refunded
    # entry carries amount_won_cents = 0 because the stake returns as its own
    # ledger row, so summing it here books a returned stake as a total loss.
    ewhere, eargs = window("created_ts")
    e = con.execute(
        f"""SELECT COUNT(*) n, SUM(settled) n_settled,
                   SUM(COALESCE(amount_bet_cents, 0)) staked,
                   SUM(CASE WHEN settled=1 AND NOT {_VOID_SQL}
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) settled_stake,
                   SUM(CASE WHEN settled=0
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) open_stake,
                   SUM(CASE WHEN settled=1 AND NOT {_VOID_SQL}
                            THEN COALESCE(amount_won_cents, 0) ELSE 0 END) returned,
                   SUM(CASE WHEN {_VOID_SQL} THEN 1 ELSE 0 END) voided,
                   SUM(CASE WHEN {_VOID_SQL}
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) voided_cents,
                   SUM(CASE WHEN settled=1 AND NOT {_VOID_SQL}
                            AND COALESCE(amount_bet_cents, 0)=0
                            THEN 1 ELSE 0 END) free
            FROM entries{ewhere}""",
        # VOID FIRST. SQLite binds `?` by position in the SQL TEXT, and these
        # marker sets are in the SELECT list, ahead of {ewhere}. Passing the
        # window args first bound the date bounds to the result-string
        # comparisons and every bounded range returned zero entries -- the
        # same positional-binding trap that broke two INSERTs here already.
        _VOID_ARGS * 5 + list(eargs)).fetchone()
    settled_stake = e["settled_stake"] or 0
    returned = e["returned"] or 0

    have_txns = con.execute("SELECT COUNT(*) n FROM transactions").fetchone()["n"]
    return {
        "range": rng, "label": RANGE_LABELS.get(rng) or _month_label(rng),
        "start": start, "end": end, "now": now,
        "deposits_cents": dep, "withdrawals_cents": wdr,
        # Money that has gone in and not come back out. Positive means the
        # account is still holding more than it has returned to you.
        "net_deposited_cents": dep - wdr,
        "n_deposits": by_kind.get("deposit", {}).get("n", 0),
        "n_withdrawals": by_kind.get("withdrawal", {}).get("n", 0),
        "other": by_kind.get("other"),
        # From the ledger rather than the entries table -- more complete, and
        # the number that reconciles against deposits and withdrawals.
        "ledger_staked_cents": staked_txn,
        "ledger_returned_cents": returned_txn,
        "ledger_net_cents": returned_txn - staked_txn,
        "ledger_roi": ((returned_txn - staked_txn) / staked_txn
                       if staked_txn else None),
        "entries": e["n"], "settled": e["n_settled"] or 0,
        "staked_cents": e["staked"] or 0,
        "settled_stake_cents": settled_stake,
        "open_stake_cents": e["open_stake"] or 0,
        "returned_cents": returned,
        "net_cents": returned - settled_stake,
        "roi": (returned - settled_stake) / settled_stake if settled_stake else None,
        # Excluded from ROI, reported so the money is not silently dropped.
        "voided": e["voided"] or 0,
        "voided_cents": e["voided_cents"] or 0,
        # Settled entries staked at zero: real, one of them, promo_tag true.
        # They add return with no denominator, so ROI is partly untaken risk.
        "free_entries": e["free"] or 0,
        # The page must be able to tell "you deposited nothing this month" from
        # "no transaction data exists at all". They render identically as zero.
        "transactions_available": bool(have_txns),
    }


def mine_wagers_from_ledger() -> dict:
    """Recover entries from the wagers embedded in transaction rows.

    /member_transactions carries the whole wager inside each row's `object`,
    and it is a far more complete record than /v1/entries: on the first run
    here, 58 distinct wagers against 7 entries. Better still, it carries both
    ends of the lifecycle -- a `stake` row holds the entry as placed, a
    `return` row holds it settled, with result, amount_won_cents and
    first_settled_at.

    Processed OLDEST FIRST so the settled copy lands after the pending one and
    wins the upsert. Doing it in arbitrary order would leave some entries
    frozen at 'pending' with a payout already recorded against them.

    No legs: the ledger's embedded wager references prediction ids but does not
    include them, so these rows are labelled source='ledger' and the entries
    path stays authoritative wherever it has seen the same entry.
    """
    con = db.connect()
    rows = con.execute(
        "SELECT raw FROM transactions WHERE ts IS NOT NULL ORDER BY ts ASC"
    ).fetchall()
    wagers, seen = [], set()
    for r in rows:
        try:
            a = (json.loads(r["raw"]).get("attributes") or {})
        except (json.JSONDecodeError, TypeError, AttributeError):
            continue
        obj = (a.get("object") or {}).get("data")
        if not isinstance(obj, dict) or obj.get("type") != "new_wager":
            continue
        if obj.get("id") is None:
            continue
        wagers.append(obj)
        seen.add(str(obj["id"]))
    if not wagers:
        return {"wagers": 0, "written": 0}
    written = record_entries(wagers, source="ledger")
    return {"wagers": len(wagers), "distinct": len(seen), "written": written}


MONEY_KINDS = ("deposit", "withdrawal")


def transactions(rng: str = "30d", limit: int = 200,
                 kinds: tuple = MONEY_KINDS) -> list[dict]:
    """Ledger rows in one window.

    Defaults to money crossing the account boundary, because that is what the
    deposited/withdrawn columns can display. Including stakes and returns put
    87 of 125 rows on screen with both columns empty -- a table that says
    nothing on two thirds of its lines reads as broken data rather than as
    rows it has no column for. Pass kinds=None for the whole ledger.
    """
    start, end = range_bounds(rng)
    where, args = [], []
    if start is not None:
        where.append("ts >= ?")
        args.append(start)
    # A month has a ceiling; without it the table would show every row from
    # the 1st onwards while the summary above it showed only that month.
    if end is not None:
        where.append("ts < ?")
        args.append(end)
    if kinds:
        where.append(f"kind IN ({','.join('?' * len(kinds))})")
        args.extend(kinds)
    sql = "SELECT * FROM transactions"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC LIMIT ?"
    args.append(limit)
    rows = db.connect().execute(sql, args).fetchall()
    return [{k: r[k] for k in r.keys() if k != "raw"} for r in rows]


def ledger_coverage() -> dict:
    """Which months the ledger actually holds.

    /member_transactions pages by MONTH (?month=September&year=2026), not by
    offset, so the store contains exactly the months that were fetched and
    nothing else. Without saying so, a total reads as lifetime when it is only
    the months someone happened to open -- which is how $780 of deposits sat
    next to a $3,444.50 lifetime figure from /users/current.
    """
    rows = db.connect().execute(
        """SELECT strftime('%Y-%m', created_at) m, COUNT(*) n
           FROM transactions WHERE created_at IS NOT NULL
           GROUP BY m ORDER BY m""").fetchall()
    months = [r["m"] for r in rows if r["m"]]
    return {"months": months,
            "first": months[0] if months else None,
            "last": months[-1] if months else None,
            "by_month": {r["m"]: r["n"] for r in rows if r["m"]}}


def leg_status(leg: dict) -> str:
    """'hit' | 'missed' | 'live' | 'unknown' for one leg.

    PrizePicks' own result is trusted when it has settled. Before that the
    live score decides, and the two sides are NOT symmetric:

      * An OVER is decided the moment the score passes the line -- 2 hits on a
        1.5 line cannot be taken back.
      * An UNDER is only decided when the game ends, however far below the line
        it sits, because the stat can still climb.

    Treating them the same is the mistake that would make an under look safe
    with three innings left.
    """
    r = (leg.get("result") or "").lower()
    if r in ("won", "win", "hit"):
        return "hit"
    if r in ("lost", "loss", "missed"):
        return "missed"

    score, line, side = leg.get("score"), leg.get("line"), leg.get("side")
    if score is None or line is None or not side:
        return "unknown"

    if leg.get("is_final"):
        if score == line:
            return "push"
        over = score > line
        return "hit" if (over == (side == "over")) else "missed"

    if side == "over":
        # Irreversible once cleared.
        return "hit" if score > line else "live"
    # under: still live until final, but already dead if it has gone past.
    return "missed" if score > line else "live"


def open_lineups(limit: int = 20, max_age_h: float = 36.0) -> list[dict]:
    """Entries still genuinely in play, newest first.

    `entries.settled` is NOT sufficient, and trusting it put finished lineups
    on screen. It comes from the entry-level `result`, which is whatever it was
    the last time a capture happened to see the entry -- an entry placed two
    days ago and never re-fetched still says "pending" forever.

    So openness is derived from the LEGS, which carry their own results and
    live scores:

      * any missed leg  -> the entry is lost, however the header reads
      * no live leg     -> every leg is decided, so there is nothing to watch
      * otherwise       -> open

    Plus an age bound, because an entry whose legs stopped updating is stale
    data rather than a live lineup, and showing it as live is the same error in
    slower motion.
    """
    con = db.connect()
    cutoff = time.time() - max_age_h * 3600
    rows = con.execute(
        """SELECT * FROM entries WHERE settled=0
             AND (created_ts IS NULL OR created_ts >= ?)
           ORDER BY COALESCE(created_ts, 0) DESC LIMIT ?""",
        (cutoff, limit * 4)).fetchall()
    out = []
    for e in rows:
        legs = [dict(l) for l in con.execute(
            "SELECT * FROM entry_legs WHERE entry_id=? ORDER BY rowid",
            (e["entry_id"],)).fetchall()]
        for l in legs:
            l["status"] = leg_status(l)
        if not legs:
            continue                       # nothing to show without legs
        if any(l["status"] == "missed" for l in legs):
            continue                       # lost, whatever the header says
        if not any(l["status"] == "live" for l in legs):
            continue                       # every leg decided; not in play
        out.append({
            "entry_id": e["entry_id"], "code": e["code"],
            "sport": e["sport"], "game_mode": e["game_mode"],
            "n_legs": e["parlay_count"],
            "amount_bet_cents": e["amount_bet_cents"],
            "amount_to_win_cents": e["amount_to_win_cents"],
            "created_at": e["created_at"],
            "legs": legs,
            "n_hit": sum(1 for l in legs if l["status"] == "hit"),
            "n_missed": sum(1 for l in legs if l["status"] == "missed"),
            "n_live": sum(1 for l in legs if l["status"] == "live"),
        })
        if len(out) >= limit:
            break
    return out


def balance_series(limit: int = 500) -> list[dict]:
    """Balance snapshots, oldest first, for the deposits page."""
    rows = db.connect().execute(
        "SELECT * FROM account_snapshots ORDER BY ts DESC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def pnl() -> dict:
    """Money in, money out, and what the entries say.

    Deliberately reports the account's own totals ALONGSIDE the sum over
    entries rather than picking one. They answer different questions -- the
    account knows deposits the entries cannot see, and the entries know a
    per-bet breakdown the account total flattens -- and when they disagree
    that disagreement is the finding, not something to average away.
    """
    con = db.connect()
    latest = con.execute(
        "SELECT * FROM account_snapshots ORDER BY ts DESC LIMIT 1").fetchone()
    # ROI is over SETTLED entries only, and the stake in the denominator has to
    # be the settled stake. Summing every entry's stake against only settled
    # returns reports a loss on money that is still live: three open $20
    # entries and nothing graded read as -100% ROI.
    #
    # A VOID IS NOT A LOSS, AND THIS QUERY USED TO SAY IT WAS
    # -------------------------------------------------------
    # PrizePicks refunds a voided entry as a SEPARATE ledger transaction, so
    # the entry row keeps its stake and carries amount_won_cents = 0. Summing
    # the entries table therefore books a returned stake as a total loss. On
    # this account that is 8 entries and $115, and it moved the number a long
    # way:
    #
    #     every settled entry      54 entries, $740 staked   ROI  +3.1%
    #     excluding the 8 voids    46 entries, $625 staked   ROI +22.1%
    #
    # Both were on /performance at once -- this function fed one card and
    # perfstats.summary() (which has always excluded voids) fed another, a
    # factor of seven apart with nothing on the page saying why. perfstats is
    # the correct treatment: a refunded entry is not a bet that lost, it is
    # not a bet. Excluded here too, and reported separately so the money is
    # still visible rather than quietly dropped.
    e = con.execute(
        f"""SELECT COUNT(*) n,
                   SUM(settled) n_settled,
                   SUM(COALESCE(amount_bet_cents, 0)) staked_cents,
                   SUM(CASE WHEN settled=1 AND NOT {_VOID_SQL}
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) settled_stake_cents,
                   SUM(CASE WHEN settled=0
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) open_stake_cents,
                   SUM(CASE WHEN settled=1 AND NOT {_VOID_SQL}
                            THEN COALESCE(amount_won_cents, 0) ELSE 0 END) returned_cents,
                   SUM(CASE WHEN {_VOID_SQL} THEN 1 ELSE 0 END) voided,
                   SUM(CASE WHEN {_VOID_SQL}
                            THEN COALESCE(amount_bet_cents, 0) ELSE 0 END) voided_cents
            FROM entries""", _VOID_ARGS * 4).fetchone()
    settled_stake = e["settled_stake_cents"] or 0
    returned = e["returned_cents"] or 0
    out = {
        "entries": e["n"], "settled": e["n_settled"] or 0,
        "staked_cents": e["staked_cents"] or 0,
        "settled_stake_cents": settled_stake,
        "open_stake_cents": e["open_stake_cents"] or 0,
        "returned_cents": returned,
        "net_cents": returned - settled_stake,
        "roi": (returned - settled_stake) / settled_stake if settled_stake else None,
        # Excluded from ROI above; carried so the page can say so.
        "voided": e["voided"] or 0,
        "voided_cents": e["voided_cents"] or 0,
    }
    if latest:
        out["account"] = {
            "as_of": latest["ts"],
            "credit_cents": latest["credit_cents"],
            "withdrawable_cents": latest["withdrawable_cents"],
            "deposited_cents": latest["deposited_cents"],
            "won_cents": latest["won_cents"],
        }
        dep = latest["deposited_cents"]
        cred = latest["credit_cents"]
        if dep is not None and cred is not None:
            # What the account is worth against what was put in. Withdrawals
            # are not visible yet -- without a transactions endpoint this
            # understates performance for anyone who has cashed out, and the
            # page must say so rather than present it as final.
            out["vs_deposited_cents"] = cred - dep
            out["withdrawals_known"] = False
    return out


def stats() -> dict:
    con = db.connect()
    s = con.execute("SELECT COUNT(*) n, MAX(ts) newest FROM account_snapshots").fetchone()
    e = con.execute("SELECT COUNT(*) n, MAX(ingest_ts) newest FROM entries").fetchone()
    return {"snapshots": s["n"],
            "snapshot_age_s": (time.time() - s["newest"]) if s["newest"] else None,
            "entries": e["n"],
            "entries_age_s": (time.time() - e["newest"]) if e["newest"] else None}


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps({"stats": stats(), "pnl": pnl()}, indent=2, default=str))
