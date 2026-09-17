"""Analysis and unwired research code -- nothing scheduled imports this.

  perfstats.py    betting-record statistics (bootstrap ROI, null tests, verdict)
  behavior.py     staking / deposit behaviour analysis
  fairvalue.py    multi-book consensus and devig-method sensitivity
  correlation.py  empirical same-team correlation (MLB game logs)
  ev.py           flex-aware entry EV + Kelly sizing
  optimize.py     the unwired stage-3 entry optimizer (uses ev.py)

docs/FINDINGS.md cites perfstats, behavior and fairvalue as evidence;
tests/test_payout_reachability.py pins optimize/ev as deliberately unreached.
May import shared/ and batch_pickem/; nothing there may import this.
"""
