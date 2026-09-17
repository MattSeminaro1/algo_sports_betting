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
open and not one carried it (docs/live_ui.md, deleted 2026-09-16; see git history). /v1/entries returns entries you
have ALREADY PLACED. Nothing server-side can see a lineup you are still
building; that remains the browser extension's job.
"""

from __future__ import annotations

import argparse
import datetime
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


TXN_PAGE = "https://app.prizepicks.com/transaction-log"
TXN_URL = f"{API_BASE}/member_transactions"
_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def backfill_transactions(sc: PrizePicksScraper, months_back: int = 36,
                          stop_after_empty: int = 4) -> dict:
    """Walk the ledger backwards a month at a time.

    /member_transactions pages by MONTH -- ?month=September&year=2026 -- not by
    offset or cursor, so there is no "next page" to follow and the only way to
    reach older history is to ask for each month by name. Capturing what the
    app fetches gets exactly the months you opened, which is why the store held
    August and September against an account opened in 2023.

    Stops after `stop_after_empty` consecutive empty months rather than always
    walking the full range: an account has a start date, and hammering the
    endpoint for months that predate it is pointless load.

    PASS 0 TO NEVER STOP EARLY. The shortcut assumes betting history has no
    holes, and a gap is exactly what it cannot see past: bet in January and
    again in August, and a walk from September gives July, June, May, April
    empty -- four in a row -- and halts, having never asked about January.
    The daily job wants the shortcut; a one-off recovery of old history does
    not, which is what `--full` is for.
    """
    from shared import accountstore

    now = datetime.datetime.now()
    total, empty_run, months = 0, 0, []
    # Every month is RECONCILED, not just written: the feed is compared against
    # the store before the upsert, so the run can say what was actually wrong
    # (see accountstore.reconcile_transactions). Summed across the walk.
    check = {"missing": 0, "changed": 0, "extra": 0, "failed_months": [],
             "examples": {"missing": [], "changed": [], "extra": []}}
    y, m = now.year, now.month
    for _ in range(months_back):
        url = f"{TXN_URL}?month={_MONTHS[m - 1]}&year={y}"
        key = f"{y}-{m:02d}"
        try:
            doc = sc.get_json(url)
        except ScrapeError as e:
            print(f"  {_MONTHS[m-1]} {y}: {type(e).__name__} {str(e)[:60]}")
            # 404 IS THE END OF THE LEDGER, not a failed fetch. Measured
            # 2026-09-16 with a --full walk: every month back to 2025-01 answered
            # (empty or not), and 2024-12, -11, -10 all returned 404 -- the
            # endpoint does not serve anything older. Counting those as failed
            # months would mark every daily check "needs attention" forever, and
            # walking on past them is requests for nothing.
            if "HTTP 404" in str(e):
                check["history_ends"] = key
                break
            # A month that could not be fetched was not checked. Recorded, so
            # "0 discrepancies" can never be read off a walk that saw nothing.
            check["failed_months"].append(key)
            doc = None
        rows = accountstore.unwrap_transactions(doc) if doc is not None else []
        # An EMPTY page is still reconciled when the fetch succeeded, so stored
        # rows under a month the feed now reports as empty show up as `extra`.
        rep = (accountstore.reconcile_transactions(rows, month=key)
               if doc is not None else None)
        n = rep["written"] if rep else 0
        if rep:
            for k in ("missing", "changed", "extra"):
                check[k] += rep[k]
                check["examples"][k].extend(rep["examples"][k])
        total += n
        if rows:
            empty_run = 0
            months.append(key)
            print(f"  {_MONTHS[m-1]} {y}: {n} row(s)"
                  + (f" -- {rep['missing']} missing, {rep['changed']} changed"
                     if rep and (rep["missing"] or rep["changed"]) else ""))
        else:
            empty_run += 1
            if stop_after_empty and empty_run >= stop_after_empty:
                print(f"  {empty_run} empty months in a row; stopping "
                      f"(--full walks every month regardless)")
                break
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    for k in check["examples"]:
        check["examples"][k] = check["examples"][k][:5]
    return {"rows": total, "months": months, "check": check}


def discover_transactions(sc: PrizePicksScraper,
                          settle_ms: int = 6000) -> tuple[str | None, list[dict]]:
    """Open the transaction-log page and watch what it fetches.

    Guessing endpoint names was the wrong tool -- eight candidates all missed.
    The page itself knows the answer: whatever URL it calls to fill the table
    IS the endpoint. So navigate there, record every api.prizepicks.com
    response the app makes, and keep the one that comes back as a list.

    This is the same method that found /users/current and /v1/entries, just
    driven from here instead of waiting for the browser extension to happen to
    capture it.
    """
    seen: list[str] = []
    page = sc.page

    def on_response(resp):
        try:
            if "prizepicks.com" in resp.url and "/js/" not in resp.url:
                seen.append(resp.url)
        except Exception:  # noqa: BLE001 -- a listener must never raise
            pass

    page.on("response", on_response)
    try:
        page.goto(TXN_PAGE, wait_until="domcontentloaded")
        page.wait_for_timeout(settle_ms)
    except Exception as e:  # noqa: BLE001
        print(f"  navigation to the transaction log failed: "
              f"{type(e).__name__}: {str(e)[:90]}")
    finally:
        page.remove_listener("response", on_response)

    api = [u for u in dict.fromkeys(seen) if "api.prizepicks.com" in u]
    print(f"  page made {len(api)} API call(s):")
    for u in api:
        print(f"    {u[:110]}")

    # Re-fetch rather than reading the response bodies in the listener: bodies
    # can already be gone by the time we look, and an authenticated GET through
    # the page is the mechanism the rest of this module uses anyway.
    for u in api:
        if not any(w in u.lower() for w in
                   ("transact", "wallet", "payment", "ledger", "activity",
                    "deposit", "withdraw")):
            continue
        try:
            payload = sc.get_json(u)
        except ScrapeError:
            continue
        data = payload.get("data")
        if isinstance(data, list) and data:
            return u, data
    return None, []


def poll(headless: bool = False, with_entries: bool = True,
         months_back: int = 36, stop_after_empty: int = 4) -> dict:
    """One pass: balances, entries and the month-walked ledger."""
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
            # NOTE: _entries_pages returns only `data`, so legs are not stored
            # from this path -- the bridge is what captures `included`. Worth
            # fixing if this ever becomes the primary entry source.

        # The endpoint is known now -- /member_transactions, found by reading
        # the capture -- and it pages by MONTH, so a poll walks months rather
        # than fetching one and calling the history complete.
        res["transactions"] = backfill_transactions(
            sc, months_back=months_back, stop_after_empty=stop_after_empty)
        if not res["transactions"]["rows"]:
            res["transactions_note"] = (
                "no transaction rows returned. If this is a fresh session the "
                "profile may not be signed in; otherwise the month walk found "
                "nothing, which for an active account means the endpoint or "
                "its parameters have changed.")

    # Everything the payloads carried and older columns never read: flags,
    # settle times, and the leg-id linkage. Runs unconditionally and OUTSIDE
    # the signed-in block -- it re-reads `raw` off disk, so it works when the
    # session is dead, which is exactly when it is most useful.
    res["backfilled"] = accountstore.backfill_from_raw()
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


def discover(wait_minutes: float = 5.0) -> bool:
    """Sign in if needed, then find the transaction-log's data source.

    One window for both steps: discovery needs a signed-in session, and asking
    for a separate --login run first would mean opening Chrome twice for what
    is one sitting at the keyboard.
    """
    import time as _t

    from batch_pickem.prizepicks import APP_URL

    with PrizePicksScraper(headless=False) as sc:
        sc.warm_up()
        signed_in = False
        try:
            signed_in = bool((sc.get_json(USERS_URL).get("data") or {})
                             .get("attributes"))
        except ScrapeError:
            pass

        if not signed_in:
            sc.page.goto(APP_URL + "login", wait_until="domcontentloaded")
            print("Not signed in. Sign in in the Chrome window that just opened;")
            print(f"this waits up to {wait_minutes:.0f} minutes, then continues "
                  f"automatically.")
            deadline = _t.time() + wait_minutes * 60
            while _t.time() < deadline:
                _t.sleep(5)
                try:
                    if (sc.get_json(USERS_URL).get("data") or {}).get("attributes"):
                        signed_in = True
                        break
                except ScrapeError:
                    continue
            if not signed_in:
                print("timed out waiting for a sign-in; nothing was changed")
                return False
            print("signed in — profile saved")

        print(f"opening {TXN_PAGE} and watching what it fetches…")
        url, rows = discover_transactions(sc)
        if not url:
            print("\nNo API call on that page returned a list of transactions.")
            print("The call list above is the place to look; if the table is "
                  "rendered server-side there may be no JSON endpoint at all.")
            return False
        n = accountstore.record_transactions(rows)
        print(f"\nFOUND: {url}")
        print(f"stored {n} transaction(s)")
        print(json.dumps(accountstore.performance("all"), indent=2, default=str))
        return True


def _reconcile_lifetime(sc, attrs: dict, check: dict) -> dict:
    """The daily correctness check: are the stored money totals right?

    The two-month walk that runs before this already fixed any row in those
    months that was missing or stale (its `check`). What it cannot see is a
    whole OLDER month that never made it into the store. /users/current's
    lifetime deposited_amount is the independent total that can: if the
    ledger sums to less, walk every month back 36 and report whatever gap is
    left.

    EVERY month, not the early-stopping walk. That walk halts after four empty
    months in a row, and a gap in the store is exactly the case where betting
    history has a hole: on 2026-09-16 it walked Sep..Jun 2026, found May..Feb
    2026 empty, and stopped -- never reaching the whole of Jan-Jul 2025 behind
    a ten-month break. The note that used to sit here claimed "the endpoint
    does not serve older history"; that was never measured, it was this early
    stop. 36 requests, and only on days the totals disagree -- once the
    history is in, the gap closes and this branch stops running.

    `ok` means every month walked was fetched and nothing is left that this
    could not fix (no `extra` rows). `corrected` counts what this run changed.
    The lifetime gap is reported alongside, NOT folded into `ok`: a gap that
    survives a full 36-month walk is something the ledger genuinely cannot
    explain (history older than 36 months, or deposited_amount counting
    something the ledger does not), and marking every run failed for it
    would teach whoever reads the flag to ignore it.
    """
    from shared import accountstore

    out = {"months_checked": 2, "missing": check["missing"],
           "changed": check["changed"], "extra": check["extra"],
           "failed_months": list(check["failed_months"]),
           "examples": check["examples"], "deep_walk": False}
    gap = accountstore.lifetime_deposit_gap(
        accountstore._cents(attrs.get("deposited_amount")))
    if gap["gap_cents"] and gap["gap_cents"] > 0:
        print(f"  ledger deposits short of lifetime by "
              f"${gap['gap_cents'] / 100:,.2f}; walking further back")
        deep = backfill_transactions(sc, months_back=36, stop_after_empty=0)
        out["deep_walk"] = True
        out["months_checked"] = len(deep["months"])
        # missing/changed ADD: the deep walk re-covers the two months just
        # fixed, finds them clean, and contributes only older months. `extra`
        # is REPLACED: it is never fixed, so the re-walk would count the same
        # stored-but-absent rows a second time.
        for k in ("missing", "changed"):
            out[k] += deep["check"][k]
        out["extra"] = deep["check"]["extra"]
        out["failed_months"] = sorted(set(out["failed_months"])
                                      | set(deep["check"]["failed_months"]))
        # The newest month PrizePicks answered 404 for, if the walk reached
        # one: the ledger has nothing from here back, so any gap left is
        # deposits older than the ledger itself.
        out["history_ends"] = deep["check"].get("history_ends")
        gap = accountstore.lifetime_deposit_gap(gap["account_cents"])
    out["lifetime_deposits"] = gap
    out["corrected"] = out["missing"] + out["changed"]
    out["ok"] = not out["failed_months"] and not out["extra"]
    return out


def daily(headless: bool = False) -> dict:
    """The once-a-day job. Cheap on purpose.

    Walks only the CURRENT AND PREVIOUS month of the ledger. Older months are
    immutable -- a 2024-03 page will never change again -- so re-walking 36 of
    them daily is 34 requests to re-fetch identical bytes. Two is enough to
    catch anything that settled overnight, and makes the job cheap enough to
    run hourly if that ever matters.

    Every write upserts by id, so a missed day self-heals on the next run and
    re-running is harmless. Use --months for the one-off deep backfill.
    """
    from shared import accountstore, runlog

    # Tracked, because this job failed every morning for days and NOTHING
    # noticed. It exits 2 with NOT SIGNED IN, writes nothing, and the watchdog
    # was watching balance snapshots -- which the live bridge keeps fresh
    # without a session. A failure recorded here is visible on /health and in
    # the digest the next morning.
    with runlog.track("account_batch") as run:
        res: dict = {"mode": "daily"}
        signed_in = True
        failure: Exception | None = None
        try:
            with PrizePicksScraper(headless=headless) as sc:
                sc.warm_up()
                try:
                    me = sc.get_json(USERS_URL)
                except ScrapeError as e:
                    if "HTTP 401" in str(e) or "HTTP 403" in str(e):
                        raise NotSignedIn(
                            "the .browser_profile Chrome profile is not signed "
                            "in. Run `--login` once; the profile is persistent."
                        ) from e
                    raise
                attrs = (me.get("data") or {}).get("attributes") or {}
                if not attrs:
                    raise NotSignedIn("/users/current returned no attributes")
                accountstore.record_account(attrs)
                res["balance_cents"] = accountstore._cents(attrs.get("credit"))

                entries = _entries_pages(sc)
                res["entries_written"] = accountstore.record_entries(entries)
                res["ledger"] = backfill_transactions(sc, months_back=2,
                                                      stop_after_empty=2)
                res["reconcile"] = _reconcile_lifetime(
                    sc, attrs, res["ledger"]["check"])
        except Exception as e:  # noqa: BLE001 -- see below
            # MINING STILL RUNS, WHATEVER KILLED THE FETCH.
            #
            # It reads transactions.raw out of the local database and needs no
            # session at all, but it used to sit after the fetch inside this
            # block -- so an expired login stopped the ledger being mined,
            # which is where entry OUTCOMES come from. It cost real numbers:
            # eight wagers from 2026-09-02 to 09-04, including a settled $60
            # return on a $20 stake, were missing from /performance for days
            # because a cookie expired.
            #
            # Catching only NotSignedIn fixed one of the ways the fetch dies
            # and left the rest: the scraper CONSTRUCTOR raising (Chrome will
            # not launch, .browser_profile locked by another Chrome),
            # warm_up() failing the DataDome challenge -- which needed retries
            # added in c752d3e and is more common than an expired cookie -- a
            # non-401 ScrapeError, or a timeout inside the paging. Every one of
            # those still skipped the offline work.
            #
            # The principle is about the WORK, not about one exception: what
            # never needed a login must not be lost when the login path fails.
            # The exception is re-raised below, so nothing is swallowed.
            failure = e
            signed_in = not isinstance(e, NotSignedIn)
            res["fetch_failed"] = f"{type(e).__name__}: {e}"
            if not signed_in:
                res["not_signed_in"] = str(e)

        # From whatever the ledger holds, fetched this run or already stored.
        # This is what turns transaction rows into an entry history with
        # outcomes, and it is the reason the job is worth running even when
        # nothing was placed: yesterday's entries settle today.
        #
        # GUARDED, and the run.update is in a `finally`. The fetch failure is
        # held in a local and re-raised at the very end, so anything raising
        # in between -- the mining, pnl(), stats() -- jumped clean over both
        # the update and the re-raise. The runs row then recorded the mining
        # error with no signed_in and no fetch_failed, losing the login
        # diagnosis and the fetch diagnosis at once. That is the exact
        # diagnostic path the wider `except` was added to protect.
        st: dict = {}
        try:
            res["mined"] = accountstore.mine_wagers_from_ledger()
            res["pnl"] = accountstore.pnl()
            st = accountstore.stats()
        except Exception as e:  # noqa: BLE001
            res["mine_failed"] = f"{type(e).__name__}: {e}"
            # The fetch failure stays primary when there is one: it happened
            # first and it is usually the cause. The mining error is recorded
            # either way, so neither is lost.
            if failure is None:
                failure = e
        finally:
            run.update(entries_written=res.get("entries_written"),
                       reconcile=res.get("reconcile"),
                       mined=res.get("mined"), entries_total=st.get("entries"),
                       balance_cents=res.get("balance_cents"),
                       signed_in=int(signed_in),
                       fetch_failed=res.get("fetch_failed"),
                       mine_failed=res.get("mine_failed"))
        # Re-raised AFTER the mining, so the run is still marked failed and the
        # digest still reports it -- a failed fetch is a real fault, it just
        # must not cost the work that never needed the network. `raise x` and
        # not `raise x from None`: the original traceback is what says which
        # of the fetch's several failure modes happened.
        if failure is not None:
            raise failure
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description="poll the PrizePicks account")
    ap.add_argument("--login", action="store_true",
                    help="one-time: open Chrome so you can sign in, then save "
                         "the session into the persistent profile")
    ap.add_argument("--discover", action="store_true",
                    help="sign in if needed, then open the transaction-log "
                         "page and report which API call fills it")
    ap.add_argument("--headless", action="store_true",
                    help="headless draws a DataDome captcha and poisons the "
                         "trusted profile; it uses a throwaway one instead")
    ap.add_argument("--no-entries", action="store_true")
    ap.add_argument("--wait", type=float, default=5.0, metavar="MINUTES",
                    help="how long --login waits for you to sign in "
                         "(default 5). The window is only useful if you are "
                         "at the machine when it opens, so raise this if you "
                         "are starting it and walking away.")
    ap.add_argument("--full", action="store_true",
                    help="walk EVERY month back to --months without stopping "
                         "at the first run of empty ones. Use for a one-off "
                         "recovery of old history: the early stop cannot see "
                         "past a gap, so a four-month break in betting hides "
                         "everything before it.")
    ap.add_argument("--months", type=int, default=36,
                    help="how far back to walk the ledger (default 36); it "
                         "pages by month, so this is the only way to reach "
                         "older history")
    ap.add_argument("--daily", action="store_true",
                    help="the scheduled job: balances, entries, the two live "
                         "ledger months, then mine wagers out of it")
    ap.add_argument("--mine", action="store_true",
                    help="mine entries out of the stored ledger and exit; "
                         "no network, no browser")
    ap.add_argument("--show", action="store_true",
                    help="print what is stored and exit, fetching nothing")
    args = ap.parse_args()

    if args.show:
        print(json.dumps({"stats": accountstore.stats(),
                          "pnl": accountstore.pnl()}, indent=2, default=str))
        return
    if args.mine:
        print(json.dumps(accountstore.mine_wagers_from_ledger(), indent=2))
        print(json.dumps(accountstore.pnl(), indent=2, default=str))
        return
    if args.login:
        raise SystemExit(0 if login(wait_minutes=args.wait) else 1)
    if args.discover:
        raise SystemExit(0 if discover(wait_minutes=args.wait) else 1)
    if args.daily:
        try:
            res = daily(headless=args.headless)
        except NotSignedIn as e:
            print(f"NOT SIGNED IN: {e}")
            raise SystemExit(2) from e
        print(json.dumps(res, indent=2, default=str))
        return
    try:
        res = poll(headless=args.headless, with_entries=not args.no_entries,
                   months_back=args.months,
                   stop_after_empty=0 if args.full else 4)
    except NotSignedIn as e:
        print(f"NOT SIGNED IN: {e}")
        raise SystemExit(2) from e
    print(json.dumps(res, indent=2, default=str))
    print()
    print(json.dumps(accountstore.pnl(), indent=2, default=str))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
