# What analyst has been wrong about

Appended by agents/grader.py when an ORACLE disagreed with the agent -- never when the agent disagreed with itself. Injected into its briefing, so it is read before the next run.

## 2026-09-29

**It said:** 2026-09-21 had 2,223 legs against 6,200-9,200 on neighbouring days, so the capture path failed.

**The check said:** MLB StatsAPI schedule for 2026-09-21: 3 games league wide. games table agrees (15 on 09-20, 3 on 09-21, 16 on 09-22).

**So:** A low day is a SLATE before it is a fault. Count rows in games for that date and compare legs-per-game before calling anything a failure; a capture failure shows up as legs-per-game collapsing, not as fewer games.

## 2026-09-29

**It said:** Demon and goblin have zero rows in v_edge, so there is no fair-probability or price check behind those hit rates anywhere in the archive.

**The check said:** v_edge is indeed 100 percent standard (650,007 rows). But v_calibration carries goblin (4 bands, 127 games) and demon (6 bands, 278 games).

**So:** The first half was right and the conclusion was too broad. v_edge is standard-only; v_calibration covers all three tiers. Name the view you checked rather than the archive as a whole.

## 2026-09-29

**It said:** A WNBA teammate pair showed a 1.66x correlation lift measured on 39 games.

**The check said:** graded_legs holds 34 distinct WNBA games in total, over the whole archive. Pooled across 2,102 teammate pairs the lift is 0.998x; not one pair reached 1.66x.

**So:** A sample size larger than the archive is impossible, and checking it is one query. Any lift quoted per-pair is selecting the maximum of a noise distribution -- split-half reliability r = 0.027.
