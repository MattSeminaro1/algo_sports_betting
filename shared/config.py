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


def get_kalshi_credentials() -> tuple[str | None, str | None]:
    """(key_id, private_key_pem) for Kalshi, or (None, None).

    Kalshi signs requests with an RSA key rather than sending a bearer token,
    so there are two parts: a key id that identifies the key, and the private
    key itself, which never leaves this machine.

    The private key lives in its OWN file rather than inside config.local.json:
    a PEM is multi-line, and JSON-escaping it invites the kind of whitespace
    corruption that surfaces as an opaque signature failure. `*.pem` and `*.key`
    are gitignored alongside config.local.json.

    Env vars win, so a deployment can inject credentials without a file:
      KALSHI_KEY_ID, and either KALSHI_PRIVATE_KEY (the PEM itself) or
      KALSHI_PRIVATE_KEY_PATH.
    """
    local = _load_local()
    key_id = os.environ.get("KALSHI_KEY_ID") or local.get("kalshi_key_id")

    pem = os.environ.get("KALSHI_PRIVATE_KEY")
    if not pem:
        path = (os.environ.get("KALSHI_PRIVATE_KEY_PATH")
                or local.get("kalshi_private_key_path"))
        if path:
            p = Path(path)
            if not p.is_absolute():
                p = ROOT / p
            if p.exists():
                pem = p.read_text(encoding="utf-8")
    return (key_id.strip() if key_id else None, pem)


def require_kalshi_credentials() -> tuple[str, str]:
    key_id, pem = get_kalshi_credentials()
    if not key_id or not pem:
        raise RuntimeError(
            "No Kalshi credentials. Add to config.local.json:\n"
            '  "kalshi_key_id": "<uuid from Kalshi account settings>",\n'
            '  "kalshi_private_key_path": "kalshi_private_key.pem"\n'
            "Generate a key pair at https://kalshi.com account settings -> API keys. "
            "Market data channels still require a signed connection handshake."
        )
    return key_id, pem


def require_odds_api_key() -> str:
    key = get_odds_api_key()
    if not key:
        raise RuntimeError(
            "No Odds API key found. Set ODDS_API_KEY, or create config.local.json "
            'with {"odds_api_key": "YOUR_KEY"}. Get a free key at '
            "https://the-odds-api.com/ (free tier = 500 requests/month)."
        )
    return key
