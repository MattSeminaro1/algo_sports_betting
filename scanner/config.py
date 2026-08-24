"""Configuration: reads secrets from env or a local config file (never committed).

Resolution order for the Odds API key:
  1. ODDS_API_KEY environment variable
  2. config.local.json  ->  {"odds_api_key": "..."}
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_CONFIG = ROOT / "config.local.json"


def _load_local() -> dict:
    if LOCAL_CONFIG.exists():
        try:
            return json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def get_odds_api_key() -> str | None:
    key = os.environ.get("ODDS_API_KEY")
    if key:
        return key.strip()
    return _load_local().get("odds_api_key")


def get_parlay_api_key() -> str | None:
    """ParlayAPI key: PARLAY_API_KEY env var, else config.local.json.

    Same resolution order as the Odds API key above.
    """
    key = os.environ.get("PARLAY_API_KEY")
    if key:
        return key.strip()
    return _load_local().get("parlay_api_key")


def require_odds_api_key() -> str:
    key = get_odds_api_key()
    if not key:
        raise RuntimeError(
            "No Odds API key found. Set ODDS_API_KEY, or create config.local.json "
            'with {"odds_api_key": "YOUR_KEY"}. Get a free key at '
            "https://the-odds-api.com/ (free tier = 500 requests/month)."
        )
    return key
