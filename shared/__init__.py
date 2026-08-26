"""Shared functions -- used by BOTH batch_pickem/ and prediction/.

Nothing in here may import from batch_pickem/ or prediction/. The dependency
runs one way only:

    batch_pickem/  ->  shared/  <-  prediction/

If something here needs a pick'em concept (a payout table, a PrizePicks tier),
it belongs in batch_pickem/ instead. That rule is why ev.py stayed behind: it
imports payouts.PayoutTable, so despite the generic name it is pick'em logic.

Contents:
  config.py    API keys (ParlayAPI, Odds API) + local config
  devig.py     American odds <-> probability, vig removal
  names.py     player-name normalization and fuzzy matching
  quotes.py    BookLine: one book's two-sided quote at one point
  feeds/       live price sources (ParlayAPI, Odds API)
"""
