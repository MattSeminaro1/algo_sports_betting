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
extension was running -- see the note in docs/storage_plan.md.
"""

from __future__ import annotations

import datetime
import json
import time

from shared import db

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
    settled         INTEGER,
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
    ingest_ts    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_txn_ts ON transactions(ts);
CREATE INDEX IF NOT EXISTS ix_txn_kind ON transactions(kind);
"""

db.register(_SCHEMA)
# `entries` predates the performance page's date filtering. Its created_at is an
# offset-aware ISO string; SQLite can parse it, but a filter that re-parses text
# on every row is both slower and one format change away from silently matching
# nothing. The epoch is computed once, on write.
db.ensure_column("entries", "created_ts", "REAL")

# Result values that mean the entry is finished and the money has moved.
_SETTLED = {"won", "lost", "loss", "refunded", "cancelled", "canceled", "void"}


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


def record_entries(entries: list[dict], now: float | None = None) -> int:
    """Upsert entries from /v1/entries `data`. Returns rows written."""
    now = time.time() if now is None else now
    vals = []
    for e in entries:
        a = e.get("attributes") or {}
        eid = a.get("uuid") or e.get("id")
        if not eid:
            continue
        result = (a.get("result") or "").lower() or None
        mult = a.get("payout_multipliers")
        vals.append((
            str(eid), a.get("code"), result, a.get("game_mode"), a.get("sport"),
            _int(a.get("parlay_count")),
            _int(a.get("amount_bet_cents")),
            _int(a.get("amount_won_cents")),
            _int(a.get("amount_to_win_cents")),
            a.get("created_at"), a.get("updated_at"),
            1 if result in _SETTLED else 0,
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
                   amount_to_win_cents,created_at,updated_at,settled,raw,
                   ingest_ts,created_ts)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(entry_id) DO UPDATE SET
                 result=excluded.result,
                 amount_won_cents=excluded.amount_won_cents,
                 updated_at=excluded.updated_at,
                 settled=excluded.settled,
                 raw=excluded.raw,
                 ingest_ts=excluded.ingest_ts,
                 created_ts=excluded.created_ts""", vals)
        con.commit()
    return len(vals)


# What a transactions feed might call each direction. Mapped rather than stored
# verbatim so the page can total two columns without knowing the vendor's
# vocabulary -- and anything unrecognised becomes "other" and is shown, never
# silently folded into a total it does not belong in.
_DEPOSIT_WORDS = {"deposit", "deposits", "credit_purchase", "purchase", "funding"}
_WITHDRAW_WORDS = {"withdrawal", "withdraw", "withdrawals", "payout", "cashout",
                   "cash_out", "redemption"}


def classify(kind: str | None) -> str:
    k = (kind or "").strip().lower().replace("-", "_")
    if k in _DEPOSIT_WORDS:
        return "deposit"
    if k in _WITHDRAW_WORDS:
        return "withdrawal"
    return "other"


def record_transactions(rows: list[dict], now: float | None = None) -> int:
    """Upsert transactions.

    Shape-tolerant on purpose: the endpoint has not been observed yet, so this
    accepts the field names a JSON:API payload is likely to use and keeps the
    whole record in `raw` regardless. When the real shape is known, the
    normalisation tightens and `raw` lets every stored row be re-read.
    """
    now = time.time() if now is None else now
    vals = []
    for r in rows:
        a = r.get("attributes") if isinstance(r.get("attributes"), dict) else r
        tid = (r.get("id") or a.get("uuid") or a.get("id")
               or a.get("transaction_id"))
        if tid is None:
            continue
        cents = a.get("amount_cents")
        if cents is None:
            cents = _cents(a.get("amount"))
        created = (a.get("created_at") or a.get("processed_at")
                   or a.get("completed_at") or a.get("date"))
        kind = (a.get("kind") or a.get("type") or a.get("transaction_type")
                or r.get("type"))
        vals.append((str(tid), classify(kind),
                     abs(_int(cents)) if _int(cents) is not None else None,
                     a.get("status"), a.get("method") or a.get("payment_method"),
                     created, _epoch(created),
                     json.dumps(r, separators=(",", ":"), default=str), now))
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            """INSERT INTO transactions VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(txn_id) DO UPDATE SET
                 kind=excluded.kind, amount_cents=excluded.amount_cents,
                 status=excluded.status, created_at=excluded.created_at,
                 ts=excluded.ts, raw=excluded.raw,
                 ingest_ts=excluded.ingest_ts""", vals)
        con.commit()
    return len(vals)


# Defined once, server-side, so the label and the boundary cannot disagree --
# a page that computes its own cutoff will eventually round a day differently
# from the query it labels.
RANGES = ("7d", "30d", "90d", "ytd", "1y", "all")
RANGE_LABELS = {"7d": "last 7 days", "30d": "last 30 days",
                "90d": "last 90 days", "ytd": "this year",
                "1y": "last 12 months", "all": "all time"}


def range_start(rng: str, now: float | None = None) -> float | None:
    """Epoch cutoff for a named range. None means no lower bound.

    Trailing windows are exact multiples of a day rather than calendar months,
    because "last month" on the 31st has no unambiguous calendar answer. `ytd`
    is the one calendar boundary, and is local -- a year that started at 00:00
    UTC would begin on 31 December for anyone west of Greenwich.
    """
    now = time.time() if now is None else now
    if rng == "all":
        return None
    if rng == "ytd":
        d = datetime.datetime.fromtimestamp(now).astimezone()
        return d.replace(month=1, day=1, hour=0, minute=0, second=0,
                         microsecond=0).timestamp()
    days = {"7d": 7, "30d": 30, "90d": 90, "1y": 365}.get(rng)
    if days is None:
        return None
    return now - days * 86400.0


def performance(rng: str = "30d", now: float | None = None) -> dict:
    """Deposits, withdrawals and entry results over one window."""
    now = time.time() if now is None else now
    rng = rng if rng in RANGES else "30d"
    start = range_start(rng, now)
    con = db.connect()
    where, args = ("", []) if start is None else (" WHERE ts >= ?", [start])

    t = con.execute(
        f"""SELECT kind, COUNT(*) n, SUM(amount_cents) cents
            FROM transactions{where} GROUP BY kind""", args).fetchall()
    by_kind = {r["kind"]: {"n": r["n"], "cents": r["cents"] or 0} for r in t}
    dep = by_kind.get("deposit", {}).get("cents", 0)
    wdr = by_kind.get("withdrawal", {}).get("cents", 0)

    ewhere, eargs = (("", []) if start is None
                     else (" WHERE created_ts >= ?", [start]))
    e = con.execute(
        f"""SELECT COUNT(*) n, SUM(settled) n_settled,
                   SUM(amount_bet_cents) staked,
                   SUM(CASE WHEN settled=1 THEN amount_bet_cents ELSE 0 END) settled_stake,
                   SUM(CASE WHEN settled=0 THEN amount_bet_cents ELSE 0 END) open_stake,
                   SUM(CASE WHEN settled=1 THEN amount_won_cents ELSE 0 END) returned
            FROM entries{ewhere}""", eargs).fetchone()
    settled_stake = e["settled_stake"] or 0
    returned = e["returned"] or 0

    have_txns = con.execute("SELECT COUNT(*) n FROM transactions").fetchone()["n"]
    return {
        "range": rng, "label": RANGE_LABELS[rng],
        "start": start, "now": now,
        "deposits_cents": dep, "withdrawals_cents": wdr,
        # Money that has gone in and not come back out. Positive means the
        # account is still holding more than it has returned to you.
        "net_deposited_cents": dep - wdr,
        "n_deposits": by_kind.get("deposit", {}).get("n", 0),
        "n_withdrawals": by_kind.get("withdrawal", {}).get("n", 0),
        "other": by_kind.get("other"),
        "entries": e["n"], "settled": e["n_settled"] or 0,
        "staked_cents": e["staked"] or 0,
        "settled_stake_cents": settled_stake,
        "open_stake_cents": e["open_stake"] or 0,
        "returned_cents": returned,
        "net_cents": returned - settled_stake,
        "roi": (returned - settled_stake) / settled_stake if settled_stake else None,
        # The page must be able to tell "you deposited nothing this month" from
        # "no transaction data exists at all". They render identically as zero.
        "transactions_available": bool(have_txns),
    }


def transactions(rng: str = "30d", limit: int = 200) -> list[dict]:
    start = range_start(rng)
    con = db.connect()
    if start is None:
        rows = con.execute(
            "SELECT * FROM transactions ORDER BY ts DESC LIMIT ?",
            (limit,)).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM transactions WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
            (start, limit)).fetchall()
    return [{k: r[k] for k in r.keys() if k != "raw"} for r in rows]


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
    e = con.execute(
        """SELECT COUNT(*) n,
                  SUM(settled) n_settled,
                  SUM(amount_bet_cents) staked_cents,
                  SUM(CASE WHEN settled=1 THEN amount_bet_cents ELSE 0 END) settled_stake_cents,
                  SUM(CASE WHEN settled=0 THEN amount_bet_cents ELSE 0 END) open_stake_cents,
                  SUM(CASE WHEN settled=1 THEN amount_won_cents ELSE 0 END) returned_cents
           FROM entries""").fetchone()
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
