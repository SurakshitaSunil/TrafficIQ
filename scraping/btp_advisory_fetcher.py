"""
btp_advisory_fetcher.py — TrafficIQ event collector for Bengaluru Traffic Police advisories

Scrapes BTP's public announcements page (traffic advisories, diversions, event-day
restrictions) — routes_config.json's `btp_advisory_url`. This is the BTP website itself,
not the ASTraM app (an ambulance-routing tool with nothing useful to scrape). Public page,
no login, no key — same approach as maps_scraper.py: open it in a Playwright browser and
read what's on the page.

robots.txt is checked live before every fetch (urllib.robotparser against the site's
real /robots.txt) and the fetch is skipped if it explicitly disallows ROBOTS_USER_AGENT.
If robots.txt is unreachable or missing, the fetch proceeds — no robots.txt means no
explicit disallow, by the standard convention.

IMPORTANT — the page's markup was unknown when this was written (the site was
unreachable at the time), so ITEM_SELECTORS is a fallback chain, not a known-good
selector. On the first real run, set HEADLESS = False below to see the live page,
inspect an advisory item in devtools, and tighten ITEM_SELECTORS — the same first-run
process maps_scraper.py documents for DURATION_SELECTORS. When no selector matches, a
screenshot and the raw HTML are saved under data/raw/btp/_debug/ to work from.

No stable per-item ID is exposed, so external_id is "btp:" + sha256 of the item's own
text — an unchanged advisory dedupes on re-runs; an edited one lands as a new row.

Usage:
    python btp_advisory_fetcher.py
"""

import hashlib
import json
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
DB_PATH = ROOT / "data" / "trafficiq.db"
DEBUG_DIR = ROOT / "data" / "raw" / "btp" / "_debug"

HEADLESS = True            # set False locally to watch the browser and fix selectors
NAV_TIMEOUT_MS = 45_000    # government sites are slow; maps_scraper's 25s was too tight here
RENDER_WAIT_MS = 3000
ROBOTS_TIMEOUT_SEC = 15
ROBOTS_USER_AGENT = "TrafficIQ"

# Items shorter than this are nav links / labels ("Home", "Read more"), not advisories
MIN_ITEM_CHARS = 25

# Tried in order; the first selector that yields at least one qualifying item wins.
# Elements inside <nav>/<header>/<footer> are always skipped, so the generic fallbacks
# don't pick up menus. "anouncement" (sic) matches the site's own spelling in its URL.
ITEM_SELECTORS = [
    "table tbody tr",
    "table tr",
    "main li, #content li, .content li, article li",
    "li",
    "[class*='announcement' i], [class*='anouncement' i], [class*='advisory' i], "
    "[id*='announcement' i], [id*='anouncement' i], [id*='advisory' i]",
    "main p, #content p, .content p, article p",
    "p",
]

# Runs in the page: text + first link of every matching element outside nav/header/footer
EXTRACT_JS = """
els => els
    .filter(e => !e.closest('nav, header, footer'))
    .map(e => {
        const a = e.querySelector('a[href]') || (e.tagName === 'A' ? e : null);
        return { text: (e.innerText || '').trim(), href: a ? a.href : null };
    })
"""

DATE_PATTERNS = [
    (re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b"), "dmy"),
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
]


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


def robots_allows(page_url: str) -> bool:
    """True unless the site's live robots.txt explicitly disallows ROBOTS_USER_AGENT for
    page_url. Unreachable / missing / unreadable robots.txt -> True (no explicit disallow).
    Fetched by hand rather than RobotFileParser.read(), which has no timeout and would
    hang the scheduler on a slow host."""
    parts = urlparse(page_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        req = urllib.request.Request(robots_url, headers={"User-Agent": ROBOTS_USER_AGENT})
        with urllib.request.urlopen(req, timeout=ROBOTS_TIMEOUT_SEC) as resp:
            lines = resp.read().decode("utf-8", errors="replace").splitlines()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  robots.txt unreachable ({e}) — no explicit disallow, proceeding")
        return True

    parser = RobotFileParser()
    parser.parse(lines)
    allowed = parser.can_fetch(ROBOTS_USER_AGENT, page_url)
    print(f"  robots.txt fetched — {'allows' if allowed else 'DISALLOWS'} {ROBOTS_USER_AGENT} for {parts.path}")
    return allowed


def parse_date(text: str) -> str | None:
    """First dd-mm-yyyy / dd.mm.yyyy / dd/mm/yyyy / yyyy-mm-dd date in text, as an ISO
    date — Indian government pages write day-first. None if there isn't one."""
    for pattern, order in DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        a, b, c = (int(g) for g in m.groups())
        day, month, year = (a, b, c) if order == "dmy" else (c, b, a)
        try:
            return datetime(year, month, day, tzinfo=timezone.utc).date().isoformat()
        except ValueError:
            continue
    return None


def served_by_site(response, page_url: str) -> bool:
    """True if the response's TLS certificate was issued for page_url's domain.
    ignore_https_errors (needed for BTP's broken cert chain) also accepts a captive
    portal's certificate, and the portal then answers for this URL with its own page —
    seen 2026-10-12, when a Wi-Fi "Do not close this page ... click Sign out" page was
    saved as an advisory. Only the cert's subject is checked, not its chain."""
    details = response.security_details() if response else None
    subject = (details or {}).get("subjectName") or ""
    host = urlparse(page_url).hostname or ""
    domain = host.removeprefix("www.")
    return bool(domain) and domain in subject


def looks_like_btp_page(page) -> bool:
    """True if the page reads like a Bengaluru Traffic Police page. The cert check alone
    isn't enough: on 2026-10-13 the same Wi-Fi "Sign out" page got through again behind a
    TLS-intercepting firewall, which mints certificates carrying the requested host's name."""
    try:
        text = f"{page.title()} {page.inner_text('body')}".lower()
    except Exception:
        return False
    return "traffic" in text


def extract_items(page) -> tuple[list[dict], str | None]:
    """Try each ITEM_SELECTORS entry in turn; return (items, matched_selector)."""
    for selector in ITEM_SELECTORS:
        try:
            raw = page.eval_on_selector_all(selector, EXTRACT_JS)
        except Exception:
            continue
        items = [r for r in raw if len(r["text"]) >= MIN_ITEM_CHARS]
        if items:
            return items, selector
    return [], None


def to_row(item: dict, page_url: str) -> dict:
    text = re.sub(r"[ \t]+", " ", item["text"]).strip()
    first_line = text.splitlines()[0].strip()
    return {
        "external_id": "btp:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "title": first_line[:300],
        "body": text,
        "url": urljoin(page_url, item["href"]) if item["href"] else page_url,
        "published_at": parse_date(text),
    }


def _save_debug(page) -> None:
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        page.screenshot(path=str(DEBUG_DIR / f"btp_{stamp}.png"), full_page=True)
        (DEBUG_DIR / f"btp_{stamp}.html").write_text(page.content(), encoding="utf-8")
        print(f"      saved debug screenshot + HTML -> {DEBUG_DIR}")
    except Exception:
        pass  # never let debug capture crash a collection run


def save_items(conn: sqlite3.Connection, page_url: str, rows: list[dict]) -> int:
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for row in rows:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO raw_text_items
                (collected_at, source_type, source_name, title, body, url, published_at, external_id)
            VALUES (?, 'btp_advisory', ?, ?, ?, ?, ?, ?)
            """,
            (now, page_url, row["title"], row["body"], row["url"], row["published_at"], row["external_id"]),
        )
        if cur.rowcount:  # 0 if a duplicate external_id was ignored, 1 if a new row landed
            inserted += 1
    conn.commit()
    return inserted


def run() -> None:
    config = load_config()
    page_url = config.get("btp_advisory_url")
    if not page_url:
        print("btp_advisory_url not set in routes_config.json — skipping")
        return

    print(f"[{datetime.now().isoformat(timespec='seconds')}] fetching BTP advisories from {page_url}")
    if not robots_allows(page_url):
        print("  skipped — robots.txt disallows this page\n")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        try:
            # The BTP server intermittently serves an incomplete cert chain
            # (ERR_CERT_AUTHORITY_INVALID); this is a read-only fetch of a public page.
            page = browser.new_page(ignore_https_errors=True)
            response = page.goto(page_url, timeout=NAV_TIMEOUT_MS, wait_until="domcontentloaded")
            if not served_by_site(response, page_url):
                subject = ((response.security_details() if response else None) or {}).get("subjectName")
                raise ValueError(f"page not served by {urlparse(page_url).hostname} (TLS cert subject: "
                                 f"{subject!r}) — likely a captive portal or proxy; nothing saved")
            page.wait_for_timeout(RENDER_WAIT_MS)
            if not looks_like_btp_page(page):
                _save_debug(page)
                raise ValueError(f"page doesn't look like BTP's (no 'traffic' in its text; TLS cert: "
                                 f"{response.security_details() if response else None}) — likely a "
                                 "captive portal or intercepting firewall; nothing saved")
            items, matched_selector = extract_items(page)
            if not items:
                _save_debug(page)
                raise ValueError("no advisory items found with any ITEM_SELECTORS entry — "
                                 "run with HEADLESS = False and tighten the selectors")
            fallback_note = " (generic fallback — tighten ITEM_SELECTORS)" if matched_selector in ("li", "p") else ""
            print(f"      matched selector: {matched_selector}{fallback_note}")
        finally:
            browser.close()

    # the same advisory can appear twice on a page (e.g. a ticker plus the list); hash dedupe in-batch too
    rows = list({r["external_id"]: r for r in (to_row(i, page_url) for i in items)}.values())
    conn = init_db()
    inserted = save_items(conn, page_url, rows)
    conn.close()
    print(f"  OK  {len(rows)} item(s) found, {inserted} new")
    print("done.\n")


if __name__ == "__main__":
    run()
