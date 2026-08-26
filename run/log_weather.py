"""Log Kalshi weather markets, NWS forecasts, and settlements to the event log.

Answers one question over time: is NWS better calibrated than Kalshi's price?
That cannot be settled from a snapshot -- it needs forecasts paired with the
outcomes they predicted, accumulated across many days.

Writes into the same append-only log as every other feed, so the same replay
machinery reads it back.

    python -m run.log_weather                 # one pass, then exit
    python -m run.log_weather --hours 12      # poll until the window ends
    python -m run.log_weather --every 900     # poll interval, default 30 min

Cadence: NWS refreshes roughly hourly, so 30 minutes oversamples slightly and
is cheap. Both APIs are free -- no credit budget applies here, unlike ParlayAPI.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import time

from prediction.weather import (SERIES, forecast_envelopes, market_envelopes,
                                settlement_envelopes)
from shared.eventlog import EventLog


def one_pass(log: EventLog, series: list[str], with_settled: bool) -> dict:
    counts: collections.Counter = collections.Counter()

    for s in series:
        try:
            for env in market_envelopes(s):
                log.append(env)
                counts["markets"] += 1
                if env.payload.get("resolved_risk"):
                    counts["same_day"] += 1
        except Exception as e:
            print(f"  {s}: {type(e).__name__}: {str(e)[:70]}")
            counts["errors"] += 1

    try:
        for env in forecast_envelopes():
            log.append(env)
            counts["forecasts"] += 1
            counts["periods"] += len(env.payload.get("periods") or [])
    except Exception as e:
        print(f"  nws: {type(e).__name__}: {str(e)[:70]}")
        counts["errors"] += 1

    # Settlements move slowly, so they are fetched once per run rather than
    # on every poll -- re-logging the same resolved market adds nothing.
    if with_settled:
        for s in series:
            try:
                for env in settlement_envelopes(s):
                    log.append(env)
                    counts["settled"] += 1
            except Exception as e:
                print(f"  {s} settled: {type(e).__name__}: {str(e)[:60]}")

    return dict(counts)


def _main() -> None:
    ap = argparse.ArgumentParser(description="Log weather markets + forecasts")
    ap.add_argument("--hours", type=float, default=None,
                    help="keep polling for this long (default: single pass)")
    ap.add_argument("--every", type=float, default=1800.0,
                    help="seconds between polls (default 1800)")
    ap.add_argument("--series", nargs="*", default=None,
                    help=f"default: {' '.join(SERIES[:3])} ...")
    ap.add_argument("--no-settled", action="store_true")
    args = ap.parse_args()

    series = args.series or SERIES
    log = EventLog()
    deadline = time.time() + args.hours * 3600 if args.hours else None
    passes = 0

    try:
        while True:
            t0 = time.time()
            # Settlements only on the first pass of a session.
            got = one_pass(log, series, with_settled=not args.no_settled and passes == 0)
            passes += 1
            print(f"[{datetime.datetime.now():%H:%M:%S}] pass {passes}: "
                  + "  ".join(f"{k} {v}" for k, v in sorted(got.items()))
                  + f"   ({time.time() - t0:.0f}s)", flush=True)
            if deadline is None or time.time() >= deadline:
                break
            time.sleep(max(5.0, args.every - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        log.close()
        print(f"\n{log.written} events logged over {passes} pass(es)")
        print("replay with: shared.eventlog.replay(venues=['kalshi_weather','nws'])")


if __name__ == "__main__":
    _main()
