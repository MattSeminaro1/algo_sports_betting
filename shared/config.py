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


# ---------------------------------------------------------------------------
# AGENT KEYS. Same resolution order as every other key here -- environment
# first so a scheduled task or a container can supply it without touching the
# file, then config.local.json, which is gitignored.
#
# THESE ARE ALL OPTIONAL. Every caller must run without them: the agents are
# an addition to this repo, not a dependency of it, and `python -m run.doctor`
# or the 17:00 batch must never start failing because an agent key is absent.
# ---------------------------------------------------------------------------
def get_langfuse_keys() -> tuple[str | None, str | None, str]:
    """(public_key, secret_key, host) for Langfuse tracing.

    HOST DEFAULTS TO THE EU CLOUD AND THAT IS A TRAP. A US-region signup gets
    keys that look identical and authenticate against nothing: the failure is
    an auth error at flush time, inside the swallow-everything trace path, so
    the symptom is an empty dashboard rather than an error. This box is on
    `https://us.cloud.langfuse.com`; set `langfuse_host` to match wherever the
    project actually lives.
    """
    local = _load_local()
    public = os.environ.get("LANGFUSE_PUBLIC_KEY") or local.get("langfuse_public_key")
    secret = os.environ.get("LANGFUSE_SECRET_KEY") or local.get("langfuse_secret_key")
    host = (os.environ.get("LANGFUSE_HOST")
            or local.get("langfuse_host")
            or "https://cloud.langfuse.com")
    return (public.strip() if public else None,
            secret.strip() if secret else None,
            host.strip())


def get_agent_model() -> str:
    """LiteLLM model id for the `crew` backend ONLY.

    The analyst defaults to `--backend cli`, which drives the Claude Code
    install already on this box and needs neither this nor a key. This is the
    fallback path, so the default is the largest free allowance available:
    Codestral's Experiment tier, 1B tokens/month (Groq's 100K tokens/DAY is a
    handful of turns once a codebase is in context).
    """
    return (os.environ.get("AGENT_MODEL")
            or _load_local().get("agent_model")
            or "mistral/codestral-latest")


def get_agent_api_key() -> str | None:
    """Key for whatever get_agent_model() points at."""
    key = os.environ.get("AGENT_API_KEY") or os.environ.get("MISTRAL_API_KEY")
    if key:
        return key.strip()
    return _load_local().get("agent_api_key")
