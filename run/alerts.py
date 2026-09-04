"""Evaluate the alert rules. Sends nothing unless explicitly enabled.

    python -m run.alerts                 # what WOULD fire. Default. Safe.
    python -m run.alerts --check         # is any rule good enough to enable?
    python -m run.alerts --history
    python -m run.alerts --send          # actually notify (needs the config flag)

THE DEFAULT IS A DRY RUN, AND IT RECORDS NOTHING
------------------------------------------------
If a dry run marked candidates as seen, every pending opportunity would be
deduplicated away and the first real run after enabling would be silent --
precisely when the feature has to work.

BEFORE ENABLING, RUN --check
----------------------------
It backtests each rule against the graded archive and refuses to recommend one
that has no track record or a losing one. An alert saying "place this bet" is
a recommendation with money behind it; this project's own measurements say
every entry shape currently returns -26% to -43%, so a push notification
carries an authority the number behind it has not earned.

TO ENABLE (only once --check says a rule is ready)
--------------------------------------------------
Add to config.local.json:

    "alerts_enabled": true,
    "alert_edge_prob": 0.58

and schedule this with --send. Until then it is a report you can read.
"""

from __future__ import annotations

import argparse
import sys

from shared import alerts


def _print_candidates(cands: list[dict], fresh: list[dict]) -> None:
    if not cands:
        print("  nothing meets any rule right now")
        return
    seen_keys = {(c["rule"], c["key"]) for c in fresh}
    for c in cands:
        new = (c["rule"], c["key"]) in seen_keys
        mark = "NEW " if new else "    "
        if c.get("error"):
            print(f"  !! {c['title']}: {c['detail']}", file=sys.stderr)
            continue
        print(f"  {mark}[{c['rule']}] {c['title']}")
        print(f"        {c['detail']}")


def cmd_check() -> int:
    print("Rule readiness -- backtested against the graded archive\n")
    ready_any = False
    for name, b in alerts.backtest().items():
        spec = alerts.RULES[name]
        print(f"  {name}: {spec['description']}")
        if b.get("legs"):
            print(f"    would have fired on {b['legs']:,} legs across "
                  f"{b['games']} game(s)")
            print(f"    those legs hit {b['hit_rate']:.1%}; a 3-pick needs "
                  f"{b['needed']:.2%}")
        verdict = "READY" if b.get("ready") else "NOT READY"
        print(f"    {verdict}: {b.get('why')}")
        print()
        ready_any = ready_any or bool(b.get("ready"))

    if not ready_any:
        print("No rule is ready. Alerts should stay off.")
        print("The archive needs more slates before a rule can earn a "
              "notification -- keep the daily jobs running and re-check.")
    else:
        print("At least one rule has a track record. To enable, add to "
              "config.local.json:")
        print('    "alerts_enabled": true')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="backtest the rules and say whether any is worth enabling")
    ap.add_argument("--history", action="store_true", help="what has fired before")
    ap.add_argument("--send", action="store_true",
                    help="actually notify (requires alerts_enabled in config)")
    ap.add_argument("--rule", help="limit to one rule")
    a = ap.parse_args()

    if a.check:
        return cmd_check()

    if a.history:
        h = alerts.history()
        if not h:
            print("nothing has ever fired")
        for r in h:
            import datetime
            when = datetime.datetime.fromtimestamp(r["fired_ts"])
            print(f"  {when:%Y-%m-%d %H:%M}  [{r['rule']}] {r['key']}")
        return 0

    on = alerts.enabled()
    cands = alerts.evaluate(a.rule)
    fresh = alerts.unseen(cands)

    print(f"alerts are {'ENABLED' if on else 'OFF'} "
          f"({len(cands)} candidate(s), {len(fresh)} not yet delivered)\n")
    _print_candidates(cands, fresh)

    if not a.send:
        print("\ndry run -- nothing sent, nothing recorded. "
              "Use --check to see whether any rule is worth enabling.")
        return 0

    if not on:
        print("\n--send given but alerts_enabled is not set in "
              "config.local.json. Refusing.", file=sys.stderr)
        return 1

    # Enabling is not enough on its own: a rule that has never proved itself
    # must not be the thing that wakes you up about money.
    ready = {n for n, b in alerts.backtest().items() if b.get("ready")}
    send = [c for c in fresh if c["rule"] in ready and not c.get("error")]
    skipped = [c for c in fresh if c["rule"] not in ready]
    if skipped:
        print(f"  {len(skipped)} candidate(s) suppressed: their rule has not "
              f"passed --check", file=sys.stderr)
    if not send:
        print("  nothing to send")
        return 0

    from shared import notify
    for c in send:
        notify.push(title=c["title"], body=c["detail"])
    alerts.record(send)
    print(f"  sent and recorded {len(send)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
