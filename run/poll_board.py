"""Every 10 minutes: the PrizePicks board off ParlayAPI, matched, and remembered.

    python -m run.poll_board             # what `algo - poll board` runs
    python -m run.poll_board --no-match  # board + history only
    python -m run.poll_board --full      # sweep every configured sport now

THIS REPLACES THE SCRAPER AS THE BOARD'S SOURCE. PrizePicks' own pages sit
behind DataDome, which blocked this network on 2026-10-13; ParlayAPI already
collects PrizePicks as a bookmaker (with tiers) every 1-5 minutes, so polling
it every 10 is as fresh as the source and touches PrizePicks not at all.

ONE POLL, IN ORDER:

  1. board    batch_pickem.parlay_board.fetch -> board_latest.jsonl/.csv, and
              store() into board.db as source 'parlayapi': BoardLive.Board
              reloads it every 5 minutes, so the live app and its shortlist run
              on it; pp_line_history gets one row per line opened, moved, returned or
              pulled; materialize_graded grades it after the games like any
              other board row.
  2. match    batch_pickem.match.run_all_parlay(fallback=True) -- whose
              result also stamps this poll's pp_line_history rows with
              book_line / book_p_over (pplinestore.annotate) ->
              matched_latest.jsonl, line-shift prices included. `fallback`
              asks the books the free market listing names when the daily
              three quote nothing for a league -- NHL went 0 -> 1,369 matched
              props on 2026-10-15 (novig / fanduel / bovada), WNBA 0 -> 233.
              The 17:00 report does NOT pass it, so its plays are unchanged.
  3. closing  run.snapshot_lines -> closing_lines. Run every poll rather than
              once at 17:10, the last write before first pitch is a real
              closing line instead of a 17:00 one.

WHICH SPORTS. Of the 23 sport keys parlay_board knows, ~10 carry PrizePicks
rows on a given day, and each key costs 3 credits whether or not it has any.
So a poll asks only the keys that had rows on the last FULL sweep, and a full
sweep runs once an hour (or with --full). State lives in
data/poll_board_state.json; losing it just means the next poll is a full one.

COST, measured 2026-10-14: a full sweep 69 credits, an active-sports poll ~30,
a match ~45 (9 per league with board rows), plus ~12 per league that needs the
fallback books (2026-10-15). At 6 polls an hour that is roughly 13-14k credits
a day, ~400k a month against 1,000,000.

Raw responses are kept on the hourly sweep only (data/raw/parlay_pp_board_*):
a snapshot every ten minutes is ~1 GB a day uncompressed, and every change in
between is already in pp_line_history.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "poll_board_state.json"
FULL_SWEEP_EVERY_S = 3600


def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def plan(state: dict, now: float, force_full: bool = False) -> tuple[list[str], bool]:
    """(sport keys to poll, is this a full sweep). Pure, so testable."""
    from batch_pickem.parlay_board import DEFAULT_SPORTS

    active = [s for s in state.get("active_sports") or [] if s in DEFAULT_SPORTS]
    stale = now - float(state.get("last_full_ts") or 0) >= FULL_SWEEP_EVERY_S
    if force_full or stale or not active:
        return list(DEFAULT_SPORTS), True
    return active, False


def run(do_match: bool = True, force_full: bool = False) -> dict:
    from batch_pickem import parlay_board
    from shared import runlog
    from shared.feeds.parlayapi import ParlayClient

    state = _load_state()
    now = time.time()
    sports, full = plan(state, now, force_full)
    out: dict = {"full": int(full), "sports": len(sports)}
    with runlog.track("poll_board") as rec:
        client = ParlayClient()
        rows, raw = parlay_board.fetch(client, sports)
        out["rows"] = len(rows)
        if full:
            state["active_sports"] = sorted(
                sk for sk, got in raw.items() if got)
            state["last_full_ts"] = now
        if not rows:
            # An empty poll must not mark the whole board removed: an outage
            # at ParlayAPI looks exactly like this, and every live line would
            # vanish from the app and then "reopen" on the next good poll.
            rec.fail("poll returned no rows; board.db left as it was")
            _save_state(state)
            rec.update(**out)
            return out
        stored = parlay_board.store(rows, list(raw))
        history_ts = stored.pop("history_ts", None)
        out.update(stored)
        # THE UNION, not this poll: any single pull misses 15-25% of the
        # board (parlay_board.PULL_AFTER_S), so the matcher and the 17:00
        # report read every line seen inside the window.
        board = parlay_board.live_rows()
        parlay_board.save(board, raw if full else None)
        out["live_rows"] = len(board)
        out["tiers"] = dict(Counter(r["tier"] for r in board))

        if do_match:
            from batch_pickem.match import run_all_parlay
            # fallback: price leagues the daily books do not carry (NHL, WNBA)
            matched = run_all_parlay(fallback=True)
            out["matched"] = len(matched)
            out["shifted"] = sum(1 for m in matched
                                 if m.shift_prob_over is not None)
            # Where the books stood at each open/move/return this poll logged.
            from shared import pplinestore
            out["history_priced"] = (pplinestore.annotate(history_ts, matched)
                                     if history_ts is not None else 0)
            from run import snapshot_lines
            snap = snapshot_lines.run(verbose=False)
            out["closing_written"] = snap.get("written", 0)

        out["credits_remaining"] = client.quota.remaining
        _save_state(state)
        rec.update(**{k: v for k, v in out.items() if not isinstance(v, dict)})
    print(json.dumps(out))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-match", action="store_true")
    ap.add_argument("--full", action="store_true")
    a = ap.parse_args()
    try:
        run(do_match=not a.no_match, force_full=a.full)
    except Exception as e:  # noqa: BLE001 -- runlog already recorded it
        print(f"poll_board failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
