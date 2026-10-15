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


def get_board_source() -> str:
    """Where batch_pickem.daily gets the PrizePicks board: "scrape" or "parlayapi".

    `board_source` in config.local.json; absent means "scrape". "parlayapi" is
    for when DataDome has blocked this network -- see batch_pickem/parlay_board.py.
    """
    v = str(_load_local().get("board_source") or "scrape").strip().lower()
    return v if v in ("scrape", "parlayapi") else "scrape"


def get_line_shift_legs() -> bool:
    """Whether corr_bets may use line-shifted legs (batch_pickem/line_shift.py).

    `line_shift_legs` in config.local.json; absent means False. Only a person
    sets this, after reading `python -m batch_pickem.line_shift --calibration`
    -- nothing in this repo turns a simulation's result into a bet on its own.
    """
    return _load_local().get("line_shift_legs") is True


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


# get_agent_model() AND get_agent_api_key() WERE HERE, REMOVED 2026-10-11.
#
# They configured the analyst's `--backend crew` path, which is gone with
# CrewAI: every agent now runs on the Claude Code CLI already installed on this
# box, under a subscription, so THERE IS NO MODEL API KEY ANYWHERE IN THIS
# REPO. agents/budget.py is the thing to read instead -- what is scarce is the
# session quota those runs share with the human who owns the box, not a bill.
#
# Worth recording rather than deleting silently: `agent_api_key` was never set
# for the whole life of that path, and `litellm` was never installed, so the
# backend it configured could not execute. Its absence never signalled
# anything, and a future reader finding the key in no config file should not
# read it as a setup step somebody forgot.
