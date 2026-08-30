"""Read the PrizePicks account server-side: balances and placed entries.

    python -m prediction.pp_account            # one poll, into board.db
    python -m prediction.pp_account --show     # what is stored, no fetch

WHY THROUGH THE BROWSER AND NOT AN HTTP CLIENT
----------------------------------------------
The same reason the board scrape goes that way. DataDome blocks plain HTTP
clients even with TLS impersonation, and binds its cookie to the browser's TLS
fingerprint so the cookie cannot be replayed from a lightweight client. The
recipe that passes is a headed real-Chrome window on a persistent profile, and
`PrizePicksScraper` already is one -- so this reuses it rather than opening a
second front against the same bot check.

The account endpoints need no extra credentials: the in-page fetch sends the
profile's own cookies, so if that Chrome profile is signed in, these calls
work. If it is not, they return 401 and this says so rather than failing
obscurely.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
Nothing places, edits or cancels an entry. These are read-only GETs against
your own account -- the same requests the app makes when you open it. Automated
placement is a different thing with different consequences and is not something
this module should grow into by accident.

THE SLIP IS STILL NOT HERE
--------------------------
An unplaced slip never touches the network -- measured, 271 frames with a slip
open and not one carried it (docs/live_ui.md). /v1/entries returns entries you
have ALREADY PLACED. Nothing server-side can see a lineup you are still
building; that remains the browser extension's job.
"""

from __future__ import annotations

import argparse
import json
import sys

from batch_pickem.prizepicks import API_BASE, PrizePicksScraper, ScrapeError
from shared import accountstore

USERS_URL = f"{API_BASE}/users/current"
ENTRIES_URL = f"{API_BASE}/v1/entries"
MAX_PAGES = 20


class NotSignedIn(RuntimeError):
    pass


def _entries_pages(sc: PrizePicksScraper, per_page: int = 50) -> list[dict]:
    """Every entry the API will page through, newest first."""
    out: list[dict] = []
    url = f"{ENTRIES_URL}?per_page={per_page}"
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        if url in seen:
            break
        seen.add(url)
        payload = sc.get_json(url)
        data = payload.get("data") or []
        if not data:
            break
        out.extend(data)
        nxt = (payload.get("links") or {}).get("next")
        if not nxt:
            break
        url = nxt if nxt.startswith("http") else f"{API_BASE}/{nxt.lstrip('/')}"
    return out


# Candidate transaction endpoints, in the shape this API uses elsewhere.
# NONE of these has been observed: no captured traffic has ever included a
# transactions call, because the cashier page was never opened while the
# extension was running. They are tried in order and the first that returns a
# list wins; if none does, that is reported rather than guessed around.
#
# The reliable way to settle this is to open the cashier / transaction history
# page once in Chrome with the extension loaded and read the real URL out of
# data/pickem_capture -- the same way /users/current and /v1/entries were found.
_TXN_CANDIDATES = (
    f"{API_BASE}/transactions",
    f"{API_BASE}/v1/transactions",
    f"{API_BASE}/users/transactions",
    f"{API_BASE}/v1/users/transactions",
    f"{API_BASE}/wallet/transactions",
    f"{API_BASE}/v1/wallet/transactions",
    f"{API_BASE}/payments",
    f"{API_BASE}/v1/payments",
)


def find_transactions(sc: PrizePicksScraper) -> tuple[str | None, list[dict]]:
    """Try the candidate endpoints. Returns (url, rows) or (None, [])."""
    for url in _TXN_CANDIDATES:
        try:
            payload = sc.get_json(url)
        except ScrapeError:
            continue                    # 404/401 -- not this one
        data = payload.get("data")
        if isinstance(data, list):
            return url, data
    return None, []


def poll(headless: bool = False, with_entries: bool = True) -> dict:
    """One pass: balances and entries into the store. Returns a summary."""
    res: dict = {}
    with PrizePicksScraper(headless=headless) as sc:
        sc.warm_up()
        try:
            me = sc.get_json(USERS_URL)
        except ScrapeError as e:
            if "HTTP 401" in str(e) or "HTTP 403" in str(e):
                raise NotSignedIn(
                    "the .browser_profile Chrome profile is not signed in to "
                    "PrizePicks. Run this once with the window open and log in "
                    "-- the profile is persistent, so it only has to happen "
                    "once.") from e
            raise
        attrs = (me.get("data") or {}).get("attributes") or {}
        if not attrs:
            raise NotSignedIn("/users/current returned no attributes; "
                              "the profile is probably signed out")
        accountstore.record_account(attrs)
        # Only the money and counts are echoed back. The response also carries
        # name, email, date of birth, address and phone; none of it is stored
        # and none of it is printed.
        res["account"] = {
            "credit": attrs.get("credit"),
            "withdrawable_credit": attrs.get("withdrawable_credit"),
            "deposited_amount": attrs.get("deposited_amount"),
            "amount_won": attrs.get("amount_won"),
            "number_of_entries": attrs.get("number_of_entries"),
            "entries_won": attrs.get("entries_won"),
        }
        if with_entries:
            entries = _entries_pages(sc)
            res["entries_fetched"] = len(entries)
            res["entries_written"] = accountstore.record_entries(entries)

        url, rows = find_transactions(sc)
        if url:
            res["transactions_url"] = url
            res["transactions_written"] = accountstore.record_transactions(rows)
        else:
            res["transactions_url"] = None
            res["transactions_note"] = (
                "no transactions endpoint found among the candidates. Open your "
                "cashier / transaction history page once in Chrome with the "
                "extension running, then check data/pickem_capture for the real "
                "URL -- that is how /users/current and /v1/entries were found.")
    return res


def login(wait_minutes: float = 5.0) -> bool:
    """Open the persistent profile at the login page and wait for a sign-in.

    Interactive and one-time. The profile is persistent, so the session sticks
    across runs and every later poll is unattended -- this is the same pairing
    shape as scanning the QR for the UI.

    Credentials are typed into Chrome by you. Nothing here reads, prompts for,
    stores or logs them; the only thing this function inspects is whether
    /users/current has started returning your account.
    """
    import time as _t

    from batch_pickem.prizepicks import APP_URL

    deadline = _t.time() + wait_minutes * 60
    with PrizePicksScraper(headless=False) as sc:
        sc.page.goto(APP_URL + "login", wait_until="domcontentloaded")
        print(f"Chrome is open on the PrizePicks login page.")
        print(f"Sign in there; this waits up to {wait_minutes:.0f} minutes and "
              f"exits as soon as it sees the session.")
        while _t.time() < deadline:
            _t.sleep(5)
            try:
                me = sc.get_json(USERS_URL)
            except ScrapeError:
                continue
            attrs = (me.get("data") or {}).get("attributes") or {}
            if attrs:
                # Username only. The response also carries legal name, email,
                # date of birth, address and phone; none of it is printed.
                print(f"signed in as {attrs.get('username')!r} — profile saved, "
                      f"future polls need no window")
                return True
        print("timed out waiting for a sign-in; nothing was changed")
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description="poll the PrizePicks account")
    ap.add_argument("--login", action="store_true",
                    help="one-time: open Chrome so you can sign in, then save "
                         "the session into the persistent profile")
    ap.add_argument("--headless", action="store_true",
                    help="headless draws a DataDome captcha and poisons the "
                         "trusted profile; it uses a throwaway one instead")
    ap.add_argument("--no-entries", action="store_true")
    ap.add_argument("--show", action="store_true",
                    help="print what is stored and exit, fetching nothing")
    args = ap.parse_args()

    if args.show:
        print(json.dumps({"stats": accountstore.stats(),
                          "pnl": accountstore.pnl()}, indent=2, default=str))
        return
    if args.login:
        raise SystemExit(0 if login() else 1)
    try:
        res = poll(headless=args.headless, with_entries=not args.no_entries)
    except NotSignedIn as e:
        print(f"NOT SIGNED IN: {e}")
        raise SystemExit(2) from e
    print(json.dumps(res, indent=2, default=str))
    print()
    print(json.dumps(accountstore.pnl(), indent=2, default=str))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
