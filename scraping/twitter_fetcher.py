"""
twitter_fetcher.py — TrafficIQ event collector for X/Twitter accounts

Reads recent posts from the public X accounts in routes_config.json's
`twitter_accounts` — Bengaluru Traffic Police (@blrcitytraffic) and the BBMP/GBA civic
accounts. BBMP no longer has a usable website (it was replaced by the Greater Bengaluru
Authority in 2025; the old circulars/publications pages are dead and GBA's site carries
no advisories), so its live announcements are covered here rather than by a separate
scraper.

!! DELIBERATE, DISCLOSED EXCEPTION TO THIS PROJECT'S "NO LOGIN" RULE !!
Every other TrafficIQ source is either a public unauthenticated endpoint or a public
page read by browser automation. X has no logged-out path left (a logged-out profile
renders no posts at all, and the embed/syndication endpoint is rate-limited to nothing),
so this fetcher logs in by injecting a real X account's session cookies (auth_token +
ct0) into a Playwright browser. There is still no registered API and no API key — but
it IS a logged-in session, and:
  - X's Terms of Service prohibit automated scraping. This carries real ToS exposure.
  - The account whose cookies are used can be rate-limited, locked, or suspended.
    Use a throwaway account, not one you care about.
That risk is why this runs on its own, much slower `twitter_poll_interval_minutes`
(default 240) instead of the hourly social cadence, reads only the first screenful or
two of each account, and pauses between accounts.

Credentials: X_AUTH_TOKEN and X_CT0 are read from a .env file at the project root via
python-dotenv (copy .env.example). They are the project's one real secret — never
hardcode them, never commit .env (.gitignore covers it). Copy them from a logged-in
x.com tab: DevTools -> Application -> Cookies -> https://x.com -> auth_token / ct0.
Session cookies expire (and are invalidated by logging out); when they do, this
fetcher fails loudly with CookieExpiredError instead of silently collecting nothing.

Usage:
    python twitter_fetcher.py
"""

import hashlib
import json
import os
import random
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"
ENV_PATH = ROOT / ".env"

HEADLESS = True
NAV_TIMEOUT_MS = 45_000
TWEET_WAIT_MS = 20_000
SCROLLS_PER_ACCOUNT = 2            # ~20-30 posts; keep small — every request is account risk
SCROLL_PAUSE_MS = 2500
DELAY_BETWEEN_ACCOUNTS_SEC = (8, 15)  # randomized, so requests don't land on a fixed beat

# Since ~2026-12-10 x.com serves a rebuilt page: posts are `div[role=article] > article` with
# no data-testid markers and no <time> tags; the post text sits in an element whose id ends in
# "-text" and the timestamp link's id ends in "-time". The old selector is kept in case X still
# serves the previous markup to some sessions.
TWEET_SELECTOR = 'article[data-testid="tweet"], div[role="article"] > article'
# X answers Playwright's bundled Chromium (129, from 2024) with HTTP 403 and a blank page since
# ~2026-12-09; the locally installed Google Chrome loads normally. Falls back to the bundled
# browser if Chrome isn't installed.
BROWSER_CHANNEL = "chrome"
ALL_VIEW_WAIT_MS = 25_000
SEARCH_WAIT_MS = 25_000
# The account fusion's event adjustment depends on (BTP advisories). If it fails, the run
# counts as an X failure for alerting (x_status.py) even when the other accounts worked.
REQUIRED_ACCOUNTS = ("blrcitytraffic",)
LOGIN_WALL_MARKERS = ["Sign in to X", "Log in", "Sign up"]
STATUS_ID_PATTERN = re.compile(r"/status/(\d+)")

# Runs in the page: one entry per rendered post
EXTRACT_JS = """
els => els.map(a => {
    const time = a.querySelector('time');
    const link = (time && time.closest('a')) || a.querySelector('a[id$="-time"]') || a.querySelector('a[href*="/status/"]');
    const text = a.querySelector('[data-testid="tweetText"]') || a.querySelector('[id$="-text"]');
    return {
        text: text ? text.innerText.trim() : '',
        href: link ? link.href : null,
        datetime: time ? time.getAttribute('datetime') : null,
    };
})
"""


class CookieExpiredError(RuntimeError):
    pass


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def init_db() -> sqlite3.Connection:
    # Same schema/table as rss_fetcher.py / reddit_fetcher.py — all write into raw_text_items
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS raw_text_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collected_at TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_name TEXT NOT NULL,
            title TEXT,
            body TEXT,
            url TEXT,
            published_at TEXT,
            external_id TEXT UNIQUE
        )
        """
    )
    conn.commit()
    return conn


def load_session_cookies() -> list[dict]:
    load_dotenv(ENV_PATH, override=True)  # re-read every run: refreshed cookies apply without restarting the scheduler
    auth_token = os.getenv("X_AUTH_TOKEN", "").strip()
    ct0 = os.getenv("X_CT0", "").strip()
    if not auth_token or not ct0:
        raise CookieExpiredError(
            f"X_AUTH_TOKEN / X_CT0 not set — add them to {ENV_PATH} (see .env.example)"
        )
    common = {"domain": ".x.com", "path": "/", "secure": True, "sameSite": "None"}
    return [
        {"name": "auth_token", "value": auth_token, "httpOnly": True, **common},
        {"name": "ct0", "value": ct0, "httpOnly": False, **common},
    ]


def check_logged_in(page, handle: str) -> None:
    """Raise CookieExpiredError if X served a login wall instead of the profile.
    Only called when no posts rendered, so a logged-in page that happens to
    contain "Log in" somewhere never trips it."""
    if "/login" in page.url or "/i/flow/" in page.url:
        raise CookieExpiredError(f"redirected to {page.url} — X session cookie has expired or is invalid")
    if "/account/access" in page.url:
        # Cookies still accepted, but X has locked the account behind a verification challenge
        raise CookieExpiredError(
            f"redirected to {page.url} — X has locked this account; log into it in a normal "
            f"browser, clear the verification challenge, then copy fresh auth_token / ct0 into {ENV_PATH}."
        )
    body = page.inner_text("body")
    if any(marker in body for marker in LOGIN_WALL_MARKERS):
        raise CookieExpiredError(
            f"login wall on @{handle} — X session cookie has expired or is invalid. "
            f"Copy fresh auth_token / ct0 from a logged-in x.com tab into {ENV_PATH}."
        )


def browser_user_agent(browser) -> str:
    """A regular desktop Chrome user agent for the bundled Chromium's version. Headless
    Chromium otherwise says "HeadlessChrome", and since 2026-10-29 X's new profile timeline
    (UserOriginalsTimeline, behind a "Posts" dropdown) never loaded for it on
    @blrcitytraffic, while the same profile loaded fine in a normal browser."""
    major = browser.version.split(".")[0]
    return f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def wait_for_posts(page, timeout_ms: int) -> bool:
    try:
        page.wait_for_selector(TWEET_SELECTOR, timeout=timeout_ms)
        return True
    except PlaywrightTimeoutError:
        return False


def select_all_posts(page) -> bool:
    """Profile's "Posts" tab is now a dropdown (All / Posts / Highlights); choose All."""
    try:
        tab = page.get_by_role("tab", name=re.compile(r"^Posts")).first
        tab.wait_for(state="visible", timeout=10_000)
        tab.click()
        all_item = re.compile(r"^All$")
        page.get_by_role("menuitem", name=all_item).or_(page.get_by_role("menuitemradio", name=all_item))             .or_(page.get_by_role("option", name=all_item)).first.click(timeout=5_000)
        return True
    except PlaywrightTimeoutError:
        return False


def fetch_account(page, handle: str) -> list[dict]:
    """Profile timeline first; if it renders nothing, the "All" view of the Posts dropdown,
    then X search's Latest tab for from:handle (a different timeline request entirely)."""
    page.goto(f"https://x.com/{handle}", timeout=NAV_TIMEOUT_MS, wait_until="domcontentloaded")
    if not wait_for_posts(page, TWEET_WAIT_MS):
        check_logged_in(page, handle)  # raises if it's a login wall
        if not (select_all_posts(page) and wait_for_posts(page, ALL_VIEW_WAIT_MS)):
            page.goto(f"https://x.com/search?q=from%3A{handle}&src=typed_query&f=live",
                      timeout=NAV_TIMEOUT_MS, wait_until="domcontentloaded")
            if not wait_for_posts(page, SEARCH_WAIT_MS):
                check_logged_in(page, handle)
                raise ValueError(f"no posts rendered for @{handle}: profile timeline, its 'All' view and "
                                 f"search (from:{handle}) all stayed empty")

    by_key: dict[str, dict] = {}
    for scroll in range(SCROLLS_PER_ACCOUNT + 1):
        for raw in page.eval_on_selector_all(TWEET_SELECTOR, EXTRACT_JS):
            if not raw["text"]:
                continue  # media-only post — nothing for Model B to read
            item = to_row(raw)
            by_key[item["external_id"]] = item
        if scroll < SCROLLS_PER_ACCOUNT:
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(SCROLL_PAUSE_MS)
    return list(by_key.values())


def snowflake_time(status_id: str) -> str:
    """Publish time encoded in an X status id (ms since X's epoch in the bits above 22),
    in the same format as the old <time datetime> attribute, e.g. 2026-12-10T14:57:29.474Z."""
    ms = (int(status_id) >> 22) + 1288834974657
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def to_row(raw: dict) -> dict:
    m = STATUS_ID_PATTERN.search(raw["href"] or "")
    if m:
        external_id = f"x:{m.group(1)}"
    else:
        external_id = "x:sha256:" + hashlib.sha256(raw["text"].encode("utf-8")).hexdigest()
    published = raw["datetime"] or (snowflake_time(m.group(1)) if m else None)  # new markup has no <time>
    return {
        "external_id": external_id,
        "title": raw["text"],
        "body": "",
        "url": raw["href"] or "",
        "published_at": published,
    }


def save_items(conn: sqlite3.Connection, handle: str, items: list[dict]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for item in items:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO raw_text_items
                (collected_at, source_type, source_name, title, body, url, published_at, external_id)
            VALUES (?, 'twitter', ?, ?, ?, ?, ?, ?)
            """,
            (now, f"x.com/{handle}", item["title"], item["body"], item["url"], item["published_at"],
             item["external_id"]),
        )
        if cur.rowcount:  # 0 if a duplicate external_id was ignored, 1 if a new row landed
            inserted += 1
    conn.commit()
    return inserted


def run() -> None:
    config = load_config()
    accounts = config.get("twitter_accounts", [])
    if not accounts:
        print("twitter_accounts empty in routes_config.json — skipping")
        return
    cookies = load_session_cookies()  # raises CookieExpiredError if .env isn't filled in

    conn = init_db()
    succeeded = 0
    failed: list[str] = []
    reasons: list[str] = []  # "@handle: error", carried into the exception so collection.log keeps it
    print(f"[{datetime.now().isoformat(timespec='seconds')}] fetching {len(accounts)} X account(s)...")
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=HEADLESS, channel=BROWSER_CHANNEL)
            except Exception:
                browser = p.chromium.launch(headless=HEADLESS)  # Chrome not installed: bundled Chromium
            context = browser.new_context(user_agent=browser_user_agent(browser), viewport={"width": 1280, "height": 900})
            context.add_cookies(cookies)
            page = context.new_page()
            try:
                for i, handle in enumerate(accounts):
                    try:
                        items = fetch_account(page, handle)
                        inserted = save_items(conn, handle, items)
                        print(f"  OK  @{handle:<25} {len(items)} fetched, {inserted} new")
                        succeeded += 1
                    except CookieExpiredError:
                        raise  # every remaining account would hit the same wall — stop the run
                    except Exception as e:
                        print(f"  !!  @{handle:<25} failed — {e}")
                        failed.append(handle)
                        reasons.append(f"@{handle}: {str(e).splitlines()[0][:160] if str(e) else type(e).__name__}")
                    if i < len(accounts) - 1:
                        time.sleep(random.uniform(*DELAY_BETWEEN_ACCOUNTS_SEC))
            finally:
                browser.close()
    finally:
        conn.close()
    if succeeded == 0:
        # The per-account lines above are lost under pythonw; raising puts this in collection.log
        raise RuntimeError(f"all {len(accounts)} X accounts failed — no posts fetched this run. "
                           f"Reasons: {'; '.join(reasons)}")
    missing = [h for h in REQUIRED_ACCOUNTS if h in failed]
    if missing:
        # the other accounts' posts are already saved; failing the run is what makes the
        # scheduler count it toward the desktop alert (x_status.py)
        raise RuntimeError(f"required X account(s) failed: {', '.join('@' + h for h in missing)} "
                           f"({succeeded} other account(s) fetched OK). Reasons: {'; '.join(reasons)}")
    print("done.\n")


if __name__ == "__main__":
    run()
