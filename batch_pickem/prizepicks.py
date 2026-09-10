"""PrizePicks board scraper.

The projections API sits behind DataDome, which blocks plain HTTP clients
(even with TLS impersonation), blocks headless browsers (even with a valid
cookie), and binds its cookie to the browser's TLS fingerprint so the cookie
cannot be replayed from a lightweight client. The one recipe that passes:
a HEADED real-Chrome window with automation flags hidden, using a persistent
profile so trust accumulates across runs. API calls are then made from inside
the page.

The board itself is public and needs no account. The same page fetch also
reaches the signed-in endpoints (/users/current, /v1/entries) WHEN the
persistent profile happens to be logged in, because the in-page fetch sends the
profile's cookies -- see `get_json` and prediction/pp_account.py. Being logged
in is not required for a board scrape and never has been.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.sync_api import (BrowserContext, Error as PlaywrightError, Page,
                                 sync_playwright)

APP_URL = "https://app.prizepicks.com/"
API_BASE = "https://api.prizepicks.com"
PROFILE_DIR = Path(__file__).resolve().parent.parent / ".browser_profile"
PER_PAGE = 250
FETCH_DELAY_SECONDS = 0.8  # be polite between league fetches
MAX_PAGES_PER_LEAGUE = 40  # safety guard against pagination loops

# DataDome decides per REQUEST, not per session: the warm-up can pass and the
# very next scripted fetch still come back 403. These are the statuses that
# mean "blocked", as opposed to a real API error worth surfacing.
BLOCKED_STATUSES = (403, 429)
FETCH_ATTEMPTS = 3


class ScrapeError(RuntimeError):
    pass


@dataclass
class BoardSnapshot:
    fetched_at: float
    leagues: list[dict[str, Any]]
    # league_id -> list of raw JSON:API responses (one per page)
    responses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


class PrizePicksScraper:
    def __init__(self, headless: bool = False):
        # Headless always draws a DataDome captcha, and a captcha'd visit
        # poisons the profile's trust score for subsequent headed runs, so
        # headless gets a throwaway profile instead of the trusted one.
        self.headless = headless
        self._pw = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> "PrizePicksScraper":
        self._pw = sync_playwright().start()
        profile = PROFILE_DIR if not self.headless else PROFILE_DIR.parent / ".browser_profile_headless"
        self._context = self._pw.chromium.launch_persistent_context(
            str(profile),
            headless=self.headless,
            channel="chrome",  # real installed Chrome: best fingerprint
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            timezone_id="America/Chicago",
        )
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self

    def __exit__(self, *exc) -> None:
        if self._context:
            self._context.close()
        if self._pw:
            self._pw.stop()

    @property
    def page(self) -> Page:
        assert self._page is not None, "use as a context manager"
        return self._page

    def warm_up(self, timeout_s: float = 60.0, attempts: int = 3) -> None:
        """Load the app so the browser passes DataDome and earns its cookie.

        Success signal: the page itself completes a 200 call to the API.

        RETRIED, because the challenge is intermittent rather than pass/fail:
        on 2026-08-29 the same profile passed on one attempt and timed out on
        the two either side of it, with nothing changed between them. A single
        60s attempt turned a flaky check into a failed scrape and a report
        built on an 18-hour-old board.

        Each retry reloads rather than merely waiting again -- the stall is in
        the challenge handshake, and a fresh navigation is what restarts it.
        """
        page = self.page
        last: Exception | None = None
        for i in range(1, attempts + 1):
            try:
                with page.expect_response(
                    lambda r: "api.prizepicks.com" in r.url and r.status == 200,
                    timeout=timeout_s * 1000,
                ):
                    page.goto(APP_URL, wait_until="domcontentloaded")
                return
            except Exception as e:  # noqa: BLE001 -- retry any failure mode
                last = e
                print(f"  bot check attempt {i}/{attempts} failed "
                      f"({type(e).__name__}); retrying")
                try:
                    page.goto("about:blank")
                except Exception:
                    pass
        raise RuntimeError(
            f"DataDome check failed {attempts} times: "
            f"{type(last).__name__}: {str(last)[:120]}")

    def _fetch_json(self, url: str, fetch_timeout_ms: int = 20000,
                    attempts: int = FETCH_ATTEMPTS) -> dict[str, Any]:
        """GET a JSON API URL via fetch() inside the page (cookies included).

        The in-page fetch is wrapped in an AbortController timeout. Without it,
        a request that DataDome silently stalls never resolves and hangs the
        whole scrape indefinitely. On abort we raise so the caller can skip the
        league rather than block. There is deliberately no page-navigation
        fallback: navigating the page to an API URL can load a DataDome
        challenge document that spins forever.

        A 403/429 is RETRIED behind a fresh warm-up, because DataDome blocks
        per request: on 2026-09-03 the warm-up passed and the very next call --
        fetch_leagues(), the first one -- came back 403. scrape_board() skips
        per-league failures, but that call sits ahead of the loop with nothing
        protecting it, so one 403 aborted the entire scrape. daily.py then ran
        on a 24h-old board and reported 25 entries as "already locked", which
        is what a stale board looks like from the inside. Four of 28 runs
        (14%) died this way. Re-warming costs seconds; losing the board costs
        the day.
        """
        page = self.page
        last = ""
        for i in range(1, attempts + 1):
            try:
                result = page.evaluate(
                    """async ([url, ms]) => {
                        const ctl = new AbortController();
                        const t = setTimeout(() => ctl.abort(), ms);
                        try {
                            const r = await fetch(url, {credentials: 'include', signal: ctl.signal});
                            return {status: r.status, body: await r.text()};
                        } catch (e) {
                            return {status: -1, body: 'fetch error: ' + e};
                        } finally { clearTimeout(t); }
                    }""",
                    [url, fetch_timeout_ms],
                )
            except PlaywrightError as e:
                # The page navigated out from under the evaluate -- routine
                # during an interactive sign-in, where pp_account.login() polls
                # this in a loop while the user is clicking through the login
                # flow. Raise the type every caller already treats as a
                # transient miss rather than letting the raw Playwright error
                # escape and kill the poll.
                raise ScrapeError(
                    f"page navigated during fetch for {url}: {str(e)[:100]}"
                ) from e
            status = result["status"]
            if status == 200:
                try:
                    return json.loads(result["body"])
                except json.JSONDecodeError as e:
                    raise ScrapeError(f"non-JSON response for {url}: {e}") from e

            if status == -1:
                raise ScrapeError(
                    f"fetch aborted/failed for {url}: {result['body'][:100]}")

            last = f"HTTP {status} for {url}"
            if status not in BLOCKED_STATUSES or i == attempts:
                raise ScrapeError(last)

            # Blocked, with attempts left: re-earn the cookie and try again.
            print(f"  {last} (blocked) -- attempt {i}/{attempts}, re-warming")
            try:
                self.warm_up()
            except Exception as e:  # noqa: BLE001 -- the retry is the point
                print(f"  re-warm failed ({type(e).__name__}); retrying anyway")
            time.sleep(FETCH_DELAY_SECONDS * i)  # back off a little each time
        raise ScrapeError(last)  # unreachable; keeps the return type honest

    def get_json(self, url: str, timeout_ms: int = 20000) -> dict[str, Any]:
        """Public seam over the in-page fetch, for callers outside this module.

        Same mechanism the board scrape uses; exposed because the account
        endpoints need exactly it -- an authenticated GET carrying the
        profile's cookies, issued from a page DataDome already trusts.
        """
        return self._fetch_json(url, timeout_ms)

    def fetch_leagues(self) -> list[dict[str, Any]]:
        payload = self._fetch_json(f"{API_BASE}/leagues")
        return payload.get("data", [])

    def fetch_league_projections(self, league_id: str) -> list[dict[str, Any]]:
        """All projection pages for one league (raw JSON:API responses).

        The projections endpoint currently returns a league's entire board in
        a single response and ignores ``per_page``/``page`` (meta reports
        ``total_pages: 1`` and ``links.next: null``). We nonetheless drive
        pagination off the API's own ``links.next`` so this stays correct if
        real paging is ever introduced; today the loop runs exactly once.
        """
        url = (
            f"{API_BASE}/projections?league_id={league_id}"
            f"&per_page={PER_PAGE}&single_stat=true"
        )
        pages: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for _ in range(MAX_PAGES_PER_LEAGUE):  # guard against pagination loops
            if url in seen_urls:
                break
            seen_urls.add(url)
            payload = self._fetch_json(url)
            if not payload.get("data"):
                break
            pages.append(payload)
            next_url = payload.get("links", {}).get("next")
            if not next_url:
                break
            # links.next may be relative or scheme-less; normalize to absolute.
            if next_url.startswith("http"):
                url = next_url
            else:
                url = f"{API_BASE}/{next_url.lstrip('/')}"
            time.sleep(FETCH_DELAY_SECONDS)
        return pages

    def scrape_board(self, league_filter: set[str] | None = None) -> BoardSnapshot:
        """Fetch every active league's projections. Skips per-league failures."""
        leagues = self.fetch_leagues()
        active = [
            lg
            for lg in leagues
            if lg.get("attributes", {}).get("projections_count", 0) > 0
        ]
        if league_filter:
            wanted = {name.upper() for name in league_filter}
            active = [
                lg
                for lg in active
                if lg.get("attributes", {}).get("name", "").upper() in wanted
            ]

        snapshot = BoardSnapshot(fetched_at=time.time(), leagues=active)
        for lg in active:
            league_id = lg["id"]
            name = lg.get("attributes", {}).get("name", league_id)
            try:
                pages = self.fetch_league_projections(league_id)
                snapshot.responses[league_id] = pages
                count = sum(len(p.get("data", [])) for p in pages)
                print(f"  {name} (league {league_id}): {count} projections")
            except ScrapeError as e:
                print(f"  {name} (league {league_id}): FAILED - {e}")
            time.sleep(FETCH_DELAY_SECONDS)
        return snapshot
