> **Historical.** This describes the Python pick'em UI (`prediction/pickem_ui.py`), retired 2026-09-16. The only UI now is phx/board_live; see its Docs tab. Kept because code comments cite it.

# Storage and infrastructure: where this should go

Written 2026-08-30, while adding per-book odds to the live UI. That change is
what prompted this note: the odds could not come from the file that should have
had them, which turned out to be the clearest statement of the problem.

The end goal this is aimed at: the UI served to a phone (QR code to connect),
several pages — slip monitor, top correlations, top single bets, best bets to
place, deposited vs withdrawn — with the whole thing in Docker.

---

## Verdict

No new infrastructure. Finish the migration `shared/boardstore.py` started, and
finish it **before** Docker rather than after — containerising makes restarts
routine, and the current design charges 9 credits every restart.

Postgres, a time-series DB, Kafka: all wrong here. The write rate is 34 rows/s.
The `boardstore` docstring already measured SQLite at 849,000/s and made this
argument correctly. Nothing in the new plan changes that math.

---

## What is already right — leave it alone

* **`board.db`** — 24.7k rows, 6.4MB, indexed lookups at 0.277ms.
* **`data/events/`** — append-only JSONL partitioned by date/venue with a
  Parquet compaction path. The crash-safety reasoning in `shared/eventlog.py`
  is sound: Parquet writes its metadata footer on close, so a killed collector
  corrupts the whole file, while JSONL loses at most a partial final line.
* **`data/raw/*.json.gz`** — write-once archival at roughly 30x compression.

---

## The one real problem: derived data is stored and the raw is thrown away

`matched_latest.jsonl` is `board_live.jsonl` all over again — 2.9MB rewritten
wholesale, re-parsed per leg per render, mtime-cached to paper over it. But it
has a worse flaw than the file it resembles: **it medians the per-book prices
away before writing.**

That is why the per-book odds added on 2026-08-30 could not come from it, and
had to come from a separate in-memory store. A row like:

```json
{"books": ["bet365"], "book_line": 1.5, "fair_prob_over": 0.52,
 "n_books": 4, "dispersion": 0.014}
```

has destroyed the four American prices that produced it. With them gone you
cannot recompute dispersion differently, drop a book you have decided is stale,
backtest "what if I had only trusted bet365 and DraftKings", or answer "was
Fanatics consistently late?" All of those need the raw quote.

### The fix

One `quotes` table in the same DB, keyed `(player_key, market, line, book)`,
holding `over_american`, `under_american`, `source_ts`, `ingest_ts`. Store raw,
derive the median at read time — which is what `_live_book_detail()` in
`prediction/pickem_ui.py` already does. `matched_latest.jsonl` then stops
existing and the medians become a view over the table.

This is the same principle `shared/envelope.py` and `shared/eventlog.py` already
commit to for market data (`ingest_ts` vs `source_ts`; replay what the system
knew and when). The quote path never got it.

---

## Docker makes the restart cost visible

The live stream store is a plain dict in `pickem_ui.py`. It dies with the
process, and the next start pays `3 credits x 3 books x 1 league` = **9 credits**
to reseed from REST.

Under Docker restarts become constant — image rebuilds, compose up/down, crash
loops. At 1000 credits/month, ten restarts a day is 90 credits/day and the quota
is gone in eleven days.

If the stream writes into the same `quotes` table, a restart reads it back and
reseeds free. **This is the change that makes containerising safe**, and it is
the same change as above: one table, two writers.

---

## Docker specifics (Docker Desktop on Windows)

**Do not put `board.db` on a bind mount from `C:\`.** SQLite's locking over
Docker Desktop's Windows filesystem shim is unreliable, and it produces
`database is locked` errors and corruption that look random. Use a **named
volume** — real Linux ext4 inside the VM, where WAL and multi-process locking
behave properly.

Simplest topology that avoids the question entirely: one container running
bridge + UI (already two processes sharing a WAL DB on NTFS today, so it is a
straight lift), a named volume for `/data`, and a bind mount only for source to
get live reload.

Also worth a periodic `PRAGMA wal_checkpoint(TRUNCATE)`: `board.db-wal` was
6.7MB against a 6.4MB DB, which means it is not checkpointing. Two long-lived
reader connections will do that.

---

## The phone plan has a security problem worth naming now

Reaching the UI from a phone means binding `0.0.0.0` instead of `127.0.0.1`
(`prediction/pickem_ui.py`, `HOST`). That puts a page showing open positions,
edges, and — per the plan — **deposit and withdrawal history** on the LAN with
no authentication. Any device on that network, guest wifi included, can read it.
`/api/refresh_all` is a POST that spends credits, so anyone who can reach it can
drain them.

The cheap fix that fits the QR idea: generate a random token at startup, have
the QR encode `http://<lan-ip>:8789/?t=<token>`, set it as a cookie on first
hit, reject every other request. Scanning the code *is* the auth handshake — the
security falls out of the flow already wanted. For off-LAN access later,
Tailscale beats port-forwarding.

---

## The multi-page part

`pickem_ui.py` is ~1800 lines with 23KB of JavaScript inside a Python string.
Fine for one page; four will not fit.

No framework needed. Split the HTML/CSS/JS out to `prediction/static/` and serve
them, keeping the JSON API as it is. Every page named is a different query
against the same tables, which is the argument for consolidating storage in the
first place.

The deposits/withdrawals page is fully greenfield — nothing in the repo touches
transactions today. That data has to come from `hook.js` capturing PrizePicks'
transaction endpoints the way it already captures `/v1/entries`.

---

## Order of work

1. ~~**`quotes` table**~~ — DONE 2026-08-30 (`shared/quotestore.py`). Raw
   per-book prices; the live stream writes through a 5s flusher and a restart
   warms from SQLite for 0 credits. `matched_latest.jsonl` still backs the
   snapshot rung table and still needs retiring, which means changing
   `batch_pickem/price_slip.py` — the daily 5PM scan depends on it, so do that
   swap while watching a run.
2. ~~**Token auth + `--host`**~~ — DONE 2026-08-30 (`shared/lanauth.py`).
   Auth follows the bind address, so exposure cannot silently skip it.
3. **Containerise** — named volume, one container, restarts now free.
4. **Split the UI into static files**, then add pages one at a time.
5. **Transactions capture** — new hook route, new table.

---

## Smaller things noticed in passing

* `data/raw` was holding 68MB in two *uncompressed* boards
  (`pp_board_20260829` at 34.7MB, `pp_board_20260830` at 33.0MB) while every
  older one is gzipped to ~1.1MB. The compaction lags, and the `boardstore`
  docstring notes this machine's disk has hit zero twice.
* `data/mlb_cache/` is 684 files for 63MB. A pure derived cache, so low
  priority — but it will be the slowest thing in a bind mount.
* For the analytical pages later (correlations, deposits over time), DuckDB
  reads the eventlog's Parquet output directly and is much better at scans than
  SQLite. It is a poor concurrent-writer story, so it belongs on the read side
  only, never as the live store.
