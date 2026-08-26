"""Parse captured DKeX traffic into Envelopes.

Written against frames actually observed on 2026-08-26, not documentation.

SHAPE
-----
Prices live on `selections`. A `market` ("To Win" for one game) owns two or more
selections ("LA Angels", "CLE Guardians"), each carrying odds. Selections reach
us two ways, which is the same snapshot/delta split Kalshi uses:

  REST   sportsbook-nash.draftkings.com/sites/PREDICT/...  -> full current state
  WS     sportsbook-ws-us-tx.draftkings.com/websocket      -> add/change/remove

The WebSocket body nests as data.data.{add,change,remove}.selections, with
data.metadata.createdTime giving a real source timestamp.

USE trueOdds, NOT displayOdds
-----------------------------
`displayOdds.decimal` is rounded to two places for the UI. On a market whose
whole spread is 1 cent, rounding at 2dp is up to 0.3c of error -- a third of the
signal. `trueOdds` carries full precision (1.694915) and is the only field the
maths touches.

The american string uses a UNICODE MINUS (U+2212), not ASCII hyphen: "−144".
int() on that raises. Normalised here so nothing downstream trips over it.

ODDS, NOT CENTS
---------------
Unlike Kalshi's 0-100c contracts, DKeX quotes decimal odds. implied = 1/trueOdds
gives the probability, and the two sides of a market sum to slightly over 1.00 --
that excess IS the round-trip spread, measured at ~1c on MLB moneylines.
"""

from __future__ import annotations

import datetime
import json
from typing import Any, Iterator

from shared.envelope import QUOTE, Envelope, make

VENUE = "dkex"

# The price socket. Other DK sockets in the same page (geocomply pings,
# sportradar widgets, Datadog RUM) carry no market data and are ignored.
PRICE_WS_HOST = "sportsbook-ws-us-tx.draftkings.com"
PRICE_REST_HOST = "sportsbook-nash.draftkings.com"

UNICODE_MINUS = "−"


def normalize_american(s: Any) -> str | None:
    """'−144' (U+2212) -> '-144'. Returns None when absent."""
    if s is None:
        return None
    return str(s).replace(UNICODE_MINUS, "-").strip()


def _parse_iso(ts: Any) -> float | None:
    """DK's ISO timestamps -> epoch seconds, or None.

    They arrive with a trailing Z and sometimes 7 fractional digits, which
    datetime rejects before 3.11 and still dislikes; trimmed to 6.
    """
    if not ts or not isinstance(ts, str):
        return None
    t = ts.replace("Z", "+00:00")
    if "." in t:
        head, _, tail = t.partition(".")
        digits = "".join(c for c in tail if c.isdigit())[:6]
        rest = tail[len(digits):] if tail[len(digits):].startswith(("+", "-")) else "+00:00"
        t = f"{head}.{digits}{rest}"
    try:
        return datetime.datetime.fromisoformat(t).timestamp()
    except ValueError:
        return None


def selection_payload(sel: dict) -> dict | None:
    """One selection -> price payload, or None if it carries no usable price."""
    true_odds = sel.get("trueOdds")
    try:
        true_odds = float(true_odds)
    except (TypeError, ValueError):
        return None
    if true_odds <= 1.0:
        # Decimal odds are always > 1.0 (they include the stake). A value at or
        # below 1 means a suspended or malformed quote, not a certainty.
        return None

    disp = sel.get("displayOdds") or {}
    participants = sel.get("participants") or []
    return {
        "market_id": str(sel.get("marketId") or ""),
        "label": sel.get("label"),
        "outcome_type": sel.get("outcomeType"),
        "true_odds": true_odds,
        "implied": 1.0 / true_odds,
        "american": normalize_american(disp.get("american")),
        "points": sel.get("points"),
        "participant": (participants[0].get("name") if participants else None),
    }


def _walk_selections(obj: Any) -> Iterator[dict]:
    """Yield every selection dict anywhere in a nested structure.

    Deliberately structure-agnostic: DK nests selections at different depths in
    REST responses than in socket frames, and pinning exact paths would break
    the moment they reshape a response.
    """
    if isinstance(obj, dict):
        sels = obj.get("selections")
        if isinstance(sels, list):
            for s in sels:
                if isinstance(s, dict) and s.get("id"):
                    yield s
        for v in obj.values():
            if isinstance(v, (dict, list)):
                yield from _walk_selections(v)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                yield from _walk_selections(v)


def _removed_ids(obj: Any) -> list[str]:
    """Selection ids the venue says are gone."""
    out: list[str] = []
    if isinstance(obj, dict):
        rem = obj.get("remove")
        if isinstance(rem, dict):
            for s in (rem.get("selections") or []):
                out.append(s.get("id") if isinstance(s, dict) else str(s))
        for v in obj.values():
            if isinstance(v, (dict, list)):
                out.extend(_removed_ids(v))
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                out.extend(_removed_ids(v))
    return [x for x in out if x]


def parse_frame(frame: dict) -> list[Envelope]:
    """A captured extension frame -> Envelopes (possibly none).

    Tolerant by design: an unrecognised or price-free frame yields [] rather
    than raising. Most of what the extension captures is not market data.
    """
    kind = frame.get("kind")
    url = str(frame.get("url") or "")
    if kind not in ("ws_recv", "fetch", "xhr"):
        return []
    if PRICE_WS_HOST not in url and PRICE_REST_HOST not in url:
        return []

    raw = frame.get("data")
    if not isinstance(raw, str) or len(raw) < 20:
        return []
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return []

    # Socket frames timestamp themselves; REST responses fall back to the
    # extension's capture time rather than inventing precision.
    source_ts = None
    if isinstance(obj, dict):
        meta = ((obj.get("data") or {}).get("metadata")
                if isinstance(obj.get("data"), dict) else None) or {}
        source_ts = _parse_iso(meta.get("createdTime") or meta.get("publishedTime"))
    if source_ts is None:
        ts_ms = frame.get("ts")
        source_ts = (ts_ms / 1000.0) if isinstance(ts_ms, (int, float)) else None

    out: list[Envelope] = []
    seen: set[str] = set()
    for sel in _walk_selections(obj):
        sid = str(sel.get("id"))
        if sid in seen:
            continue                       # same selection twice in one frame
        payload = selection_payload(sel)
        if payload is None:
            continue
        seen.add(sid)
        out.append(make(VENUE, QUOTE, sid, payload, source_ts=source_ts))

    for sid in _removed_ids(obj):
        if sid not in seen:
            out.append(make(VENUE, QUOTE, str(sid), {"removed": True},
                            source_ts=source_ts))
    return out


class DkexMarkets:
    """Current DKeX prices, assembled from selection updates.

    The analogue of BookStore: envelopes stay close to the wire, and the join
    back into two-sided markets lives here. Keying on selection id means a
    reprice OVERWRITES rather than accumulating -- the bug in the first pass
    over the capture, which paired a stale quote against a fresh one and
    produced an impossible 98% overround that looked like free money.
    """

    def __init__(self) -> None:
        self.selections: dict[str, dict] = {}
        self.updated: dict[str, float] = {}

    def apply(self, env: Envelope) -> None:
        if env.venue != VENUE:
            return
        if env.payload.get("removed"):
            self.selections.pop(env.venue_id, None)
            self.updated.pop(env.venue_id, None)
            return
        self.selections[env.venue_id] = env.payload
        self.updated[env.venue_id] = env.ingest_ts

    def markets(self) -> dict[str, list[dict]]:
        by_market: dict[str, list[dict]] = {}
        for p in self.selections.values():
            mid = p.get("market_id")
            if mid:
                by_market.setdefault(mid, []).append(p)
        return by_market

    def two_sided(self) -> list[tuple[str, list[dict], float]]:
        """(market_id, [both sides], overround) for genuine two-way markets.

        Restricted to complementary outcome pairs. A player's "1+ HR" and
        "2+ HR" both live under one market and are both Over-style, so summing
        them is meaningless -- that produced a nonsense -95c "spread" in the
        first analysis pass.
        """
        PAIRS = ({"Home", "Away"}, {"Over", "Under"}, {"Yes", "No"})
        out = []
        for mid, sels in self.markets().items():
            if len(sels) != 2:
                continue
            types = {s.get("outcome_type") for s in sels}
            if not any(types == p for p in PAIRS):
                continue
            total = sum(s["implied"] for s in sels)
            out.append((mid, sels, total - 1.0))
        return sorted(out, key=lambda x: x[2])

    def spread_cents(self) -> list[float]:
        return [round(o * 100, 2) for _, _, o in self.two_sided()]


if __name__ == "__main__":
    # Frames in the exact shape captured from the live page.
    rest = {
        "kind": "fetch", "ts": 1787716800000,
        "url": f"https://{PRICE_REST_HOST}/sites/PREDICT/api/sportscontent/x",
        "data": json.dumps({"selections": [
            {"id": "S_HOME", "marketId": "M1", "label": "LA Angels",
             "outcomeType": "Home", "trueOdds": 1.694915,
             "displayOdds": {"american": "−144", "decimal": "1.69"},
             "participants": [{"name": "LA Angels"}]},
            {"id": "S_AWAY", "marketId": "M1", "label": "CLE Guardians",
             "outcomeType": "Away", "trueOdds": 2.380952,
             "displayOdds": {"american": "+138", "decimal": "2.38"},
             "participants": [{"name": "CLE Guardians"}]},
            {"id": "S_BAD", "marketId": "M1", "label": "suspended",
             "outcomeType": "Home", "trueOdds": 1.0},
        ]}),
    }
    envs = parse_frame(rest)
    assert len(envs) == 2, f"trueOdds<=1 must be dropped, got {len(envs)}"
    home = next(e for e in envs if e.payload["outcome_type"] == "Home")
    assert home.payload["american"] == "-144", home.payload["american"]
    assert abs(home.payload["implied"] - 0.59) < 0.001, home.payload["implied"]

    ws = {
        "kind": "ws_recv", "ts": 1787716801000,
        "url": f"wss://{PRICE_WS_HOST}/websocket",
        "data": json.dumps({"event": "update", "data": {
            "data": {"add": {"selections": []},
                     "change": {"selections": [
                         {"id": "S_HOME", "marketId": "M1", "label": "LA Angels",
                          "outcomeType": "Home", "trueOdds": 1.8,
                          "displayOdds": {"american": "−125"}}]},
                     "remove": {"selections": [{"id": "S_GONE"}]}},
            "metadata": {"createdTime": "2026-08-26T04:16:15.9750000Z"}}}),
    }
    envs2 = parse_frame(ws)
    assert len(envs2) == 2, [e.payload for e in envs2]
    changed = next(e for e in envs2 if e.venue_id == "S_HOME")
    assert changed.source_ts and changed.source_ts > 1_700_000_000, "7-digit fraction must parse"
    assert next(e for e in envs2 if e.venue_id == "S_GONE").payload == {"removed": True}

    # Noise the extension also captures must be ignored.
    assert parse_frame({"kind": "ws_recv", "url": "wss://us-east1.pingify.prod.geocomply.com/v2/ws",
                        "data": '{"x":1}'}) == []
    assert parse_frame({"kind": "fetch", "url": "https://browser-intake-datadoghq.com/api/v2/rum",
                        "data": '{"selections":[{"id":"nope","trueOdds":2.0}]}'}) == []

    # --- state: a reprice must OVERWRITE, not accumulate ---
    st = DkexMarkets()
    for e in envs:
        st.apply(e)
    ts = st.two_sided()
    # 1/1.694915 + 1/2.380952 = 1.0100 -> a 1.00c round-trip spread, which is
    # the real figure measured across MLB moneylines in the 2026-08-26 capture.
    assert len(ts) == 1 and abs(ts[0][2] - 0.0100) < 0.0005, ts[0][2]
    assert st.spread_cents() == [1.0], st.spread_cents()

    st.apply(changed)                     # S_HOME reprices 1.694915 -> 1.8
    assert len(st.selections) == 2, "reprice must replace, not add a third side"
    assert abs(st.two_sided()[0][2] - (1 / 1.8 + 1 / 2.380952 - 1)) < 1e-9

    # Milestone-style pairs are not two-sided and must be excluded.
    st2 = DkexMarkets()
    for sid, odds in (("A", 25.0), ("B", 100.0)):
        st2.apply(make(VENUE, QUOTE, sid, {"market_id": "HR", "outcome_type": "Over",
                                           "implied": 1 / odds, "true_odds": odds}))
    assert st2.two_sided() == [], "1+ HR vs 2+ HR is not a two-way market"

    print("dkex_parse self-tests passed")
    # Rebuild from the REST frame alone so the figure shown is the real one,
    # not the synthetic reprice applied above.
    fresh = DkexMarkets()
    for e in parse_frame(rest):
        fresh.apply(e)
    print(f"  parsed {len(envs)} selections; "
          f"LAA/CLE overround {fresh.spread_cents()[0]:.2f}c")
