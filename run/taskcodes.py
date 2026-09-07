"""Windows Task Scheduler `Last Result` codes, in one place.

Two readers interpret this field -- `run.doctor.check_scheduled_tasks` and
`run.watchdog.check_task_ran` -- and they disagreed about it in both directions
at once: the doctor treated a killed task as success, while the watchdog
treated a *running* task as a failure. Fixing one and not the other is the
recurring shape of bugs in this repo, so the values live here and neither
module gets to hold its own opinion about what they mean.
"""

# Succeeded.
SUCCESS = 0

# 0x41301. Currently running. `LastTaskResult` really does report this for a
# task that is up right now -- every live service task sits on it -- so a check
# that flags "anything non-zero" cries wolf at healthy work.
RUNNING = 267009

# 0x41303. Registered, has not run yet.
NEVER_RAN = 267011

# 0x41306 SCHED_S_TASK_TERMINATED. Microsoft documents this as "terminated by
# the user", which is how it came to be read as success, and that reading is
# wrong in the way that matters unattended: the scheduler returns it for ANY
# stop, and the stop that happens when nobody is at the desk is
# ExecutionTimeLimit expiring. Every batch task here is registered with PT2H.
#
# On 2026-09-07 six jobs -- coverage audit, account batch, sync games, settle
# outcomes, digest, sample metrics -- hung from ~03:39 and were killed two
# hours after each start. Not one wrote a log line, and the doctor printed
# "10/10 registered". The registration is what proves the cause: the killed
# tasks are exactly the ones limited to PT2H, while the service tasks that were
# genuinely stopped carry no limit at all.
TERMINATED = 267014

# Results that are not a failure. TERMINATED is deliberately absent.
OK = frozenset({SUCCESS, RUNNING, NEVER_RAN})

# The exit code a job uses to say "I found something", as distinct from "I
# broke". Only the watchdog does this, and only with 1 -- see
# `_NONZERO_IS_A_REPORT`. Any OTHER non-zero result from such a job is still a
# failure, which is the distinction that was missing: excusing the job wholesale
# meant a watchdog killed at its own time limit reported green.
REPORT = 1


def describe(rc: int) -> str:
    """How to say `rc` to someone reading a health report.

    Not a number. "rc=267014" reads as a code the job chose to return and sends
    you looking in the job for a raise that is not there.
    """
    if rc == TERMINATED:
        # The cause is asserted no harder than the evidence supports: this code
        # is returned for any stop. A reboot mid-job and a hand-stop from the
        # Task Scheduler UI both land here too. And "it did nothing" would be
        # false -- settle_outcomes persists each game as it goes, so a job
        # killed at 2h has already written part of its work.
        return "killed mid-run (usually its 2h time limit; did not finish)"
    return f"rc={rc}"
