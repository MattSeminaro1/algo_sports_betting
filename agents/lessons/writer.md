# What writer has been wrong about

Appended by agents/grader.py when an ORACLE disagreed with the agent -- never when the agent disagreed with itself. Injected into its briefing, so it is read before the next run.

## 2026-09-29

**It said:** run.stream and check_collector retired 2026-09-15.

**The check said:** git log --diff-filter=D -- run/stream.py: deleted 2026-09-14 in "retire run/stream.py -- and fix the false alarms it left running". Same commit removed check_collector.

**So:** Four of five factual claims in that pass were exact; this one was a day late. Read the commit date from git rather than inferring it from surrounding prose.
