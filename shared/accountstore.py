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
"""

db.register(_SCHEMA)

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
        ))
    if not vals:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            """INSERT INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(entry_id) DO UPDATE SET
                 result=excluded.result,
                 amount_won_cents=excluded.amount_won_cents,
                 updated_at=excluded.updated_at,
                 settled=excluded.settled,
                 raw=excluded.raw,
                 ingest_ts=excluded.ingest_ts""", vals)
        con.commit()
    return len(vals)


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
