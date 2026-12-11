"""The fast loop: is the live feed actually running, right now?

    python -m run.pulse             # check the feed, alert if stalled
    python -m run.pulse --dry-run   # print findings, send nothing

WHY THIS IS SEPARATE FROM run.watchdog. The watchdog's twelve checks are about
DAILY things -- settlement at 36h, the board at 26h, outcomes at 36h. Running
those every five minutes is pure cost: they cannot change that fast, and
check_credits makes a network call each time. But the live feed is the one
thing here whose failure is measured in minutes and is UNRECOVERABLE: a book's
quote on a game that has since started cannot be fetched back at any price.
Those two cadences do not belong in the same job.

So this is the feed check alone, run often, and it is only safe to run often
because shared.alertstate now suppresses repeats. Without that, five-minute
checks would mean 288 high-priority pushes a day and you would stop reading
them -- which is worse than not checking at all.

ALSO THE BOARD POLLER, since 2026-10-15. run.poll_board is the board's only
source while DataDome blocks the scrape, and the daily check_board waits 26
hours. watchdog.check_poller raises `poller_stale` after 45 minutes without a
finished poll, from the run log; it is in FEED_ISSUES so only this job raises
and clears it.

AND AUTO-DEPLOY, since 2026-10-15 (run.deploy.maybe_start). Once a commit to
phx/board_live has been quiet for 30 minutes it starts a detached
`run.deploy --if-stale`, which tests the code before the elevated task
restarts the service; while that deploy holds data/deploy.lock, the live-feed
check is skipped rather than paging a restart as an outage.

AND A ParlayAPI OUTAGE AS ONE ALERT, since 2026-10-20.
watchdog.check_parlayapi_down raises `parlayapi_down` after three consecutive
poll_board failures on ParlayAPI's side; while it is up, live_feed_stalled and
poller_stale are folded into it (still present, so neither re-sent nor
"resolved"). On 2026-10-18 a 9-hour outage paged live_feed_stalled every 30
minutes.

AND THE DAILY WATCHDOG, since 2026-10-15. A once-a-day job cannot report its
own missed day, and on 2026-10-14 a reboot made every daily task skip with no
alert. watchdog.check_watchdog_ran raises `watchdog_missed` when run.watchdog
has not started in 30 hours.

WHAT THIS DOES AND DOES NOT OWN, since 2026-09-15.

The judgement about whether the FEED is healthy lives in Elixir now
(BoardLive.Health), because that is where the data is: per-socket frame ages,
sub-second fresh, with no file to stat and no guessing. This job asks that
endpoint and does the one thing the app structurally cannot do for itself --
notice that it is not answering at all. A process cannot report its own
absence, so something outside has to look.

The dead man's switch is pinged by BoardLive.Health, NOT here. Putting it in
the app is not a stylistic choice: the ping must stop when the APP stops, and a
pinger living in this script would happily keep reporting "alive" while
board_live was dead, which is monitoring that lies in the reassuring direction.
"""

from __future__ import annotations

import argparse
import sys

from run import watchdog
from shared import alertstate, notify


def main() -> None:
    ap = argparse.ArgumentParser(description="fast live-feed check")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    from run import deploy

    # A deploy restarts board_live (~4 min dark); that is not the feed failing.
    live = None if deploy.deploying() else watchdog.check_live_feeds()
    # Every fast check, each owning its own issue in watchdog.FEED_ISSUES.
    findings = [f for f in (live, watchdog.check_poller(),
                            watchdog.check_watchdog_ran(),
                            watchdog.check_parlayapi_down())
                if f]
    # Still PRESENT (so not "resolved"), just not alerted on separately.
    present = {f["issue"] for f in findings}
    findings = watchdog.fold_outage(findings)
    print("feed: " + ("ok" if not findings
                      else "; ".join(f["title"] for f in findings)))
    # Auto-deploy: commits to phx/board_live, quiet 30 min, ship them.
    if not args.dry_run:
        print("deploy: " + deploy.maybe_start())
    if not args.dry_run:
        for r in alertstate.take_resolved(present=present,
                                          only=watchdog.FEED_ISSUES):
            if r["announce"]:
                notify.push(
                    f"Resolved: {r['issue']}",
                    f"Back to healthy after "
                    f"{r['lasted_s'] / 60:.0f} min.",
                    priority="low", tags="white_check_mark")
                print(f"  resolved: {r['issue']}")
    if not findings:
        return
    for finding in findings:
        send, why = alertstate.should_send(finding["issue"])
        print(f"  [{why}]")
        if send:
            if alertstate.is_escalated(finding["issue"]):
                finding = {**finding, "title": "STILL BROKEN: " + finding["title"]}
            watchdog.alert(finding, args.dry_run)
        if not args.dry_run:
            alertstate.record_seen(finding["issue"], send)
    raise SystemExit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
