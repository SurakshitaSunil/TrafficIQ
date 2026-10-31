"""
run_ui_tests.py: UI test suite for the TrafficIQ dashboard (report: Software Testing).

Drives a real Chromium browser (Playwright) through the dashboard at FRONTEND_URL and checks
what a user sees against the backend's own API answers. Results (one row per test case, plus
a screenshot each) go to tests/ui/results/ — documented in tests/ui/UI_TEST_CASES.md.

Safe to run while the project is live:
  - The live backend (port 8000) and database are only ever READ.
  - Cases that need a broken or stale backend ("no recent data", "backend unreachable") use a
    second, throwaway backend on TEST_PORT serving a snapshot COPY of the database; the browser
    is pointed at it by rewriting its API requests. The live scheduler/backend never stop.
  - Clicking a source card is checked with x.com requests stubbed out: no request reaches X.

Needs the backend (8000) and the Vite dev server (5173) running:
    python tests/ui/run_ui_tests.py            # all cases
    python tests/ui/run_ui_tests.py P04 N08    # only these IDs
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(__file__).resolve().parent / "results"
FRONTEND_URL = "http://localhost:5173/"
LIVE_API = "http://127.0.0.1:8000"
TEST_PORT = 8001
TEST_API = f"http://127.0.0.1:{TEST_PORT}"
IST = timezone(timedelta(hours=5, minutes=30))
TIMEOUT_MS = 30_000
STATUS_REFRESH_S = 65  # AppHeader re-polls /api/status every 60 s

ADVISORY_CASE = ("silk_board_to_ecity", "2026-10-28", 10)  # a stored @blrcitytraffic advisory, 1.8 h before 10:00
STALE_ROUTE = "hal_airport_road_corridor"
CONTROL_ROUTE = "silk_board_to_ecity"
# collected and served by the API (15 routes) but not offered in the dropdown — mirror of
# HIDDEN_ROUTES in frontend/src/components/RouteList.jsx; keep the two in sync
HIDDEN_ROUTES = {"palace_grounds_corridor", "kanteerava_stadium_corridor", "iskcon_janmashtami_corridor"}
CONFIGURED_ROUTES, DASHBOARD_ROUTES = 15, 12
CONFIDENCE_LABELS = {"low": "Low confidence", "medium": "Medium confidence", "high": "High confidence", "n/a": "No events"}
LEVEL_LABELS = {"low": "Low congestion", "moderate": "Moderate congestion", "high": "High congestion", "unknown": "No prediction"}

CASES = []


def case(tid, group, title, steps, expected):
    def deco(fn):
        CASES.append({"id": tid, "group": group, "title": title, "steps": steps, "expected": expected, "fn": fn})
        return fn
    return deco


class Check(AssertionError):
    pass


def check(cond, msg):
    if not cond:
        raise Check(msg)


# ---------- helpers ----------

def dashboard_routes():
    """The API's routes minus the hidden ones: what the route dropdown should offer."""
    return [r for r in api("/api/routes") if r["name"] not in HIDDEN_ROUTES]


def api(path, base=LIVE_API):
    with urllib.request.urlopen(base + path, timeout=60) as r:
        return json.load(r)


def predict(route, d, h, base=LIVE_API):
    return api(f"/api/routes/{route}/predict?date={d}&hour={h}", base)


def js(x):
    """A number as the dashboard prints it: JavaScript shows 32.0 as "32"."""
    return str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)


def today():
    return datetime.now(IST).date().isoformat()


def open_dashboard(ctx):
    page = ctx.new_page()
    page.goto(FRONTEND_URL, wait_until="domcontentloaded")
    return page


def select_route(page, route):
    page.locator(".route-select select").select_option(route)


def set_slot(page, d, h):
    page.locator(".route-prediction input[type=date]").fill(d)
    page.locator(".route-prediction select").select_option(str(h))


def wait_summary(page, expected_text):
    expect(page.locator(".why__summary")).to_have_text(expected_text, timeout=TIMEOUT_MS)


def shot(page, tid, locator=None):
    path = RESULTS_DIR / f"{tid}.png"
    (locator or page).screenshot(path=str(path))
    return path.name


def anchor_window():
    """Model A's live window right now: (anchor, last covered target) in IST."""
    p = predict(CONTROL_ROUTE, today(), datetime.now(IST).hour)
    if not p["forecast_anchor"]:
        return None, None
    anchor = datetime.fromisoformat(p["forecast_anchor"])
    return anchor, anchor + timedelta(minutes=240)


def canvas_stats(page):
    """Drawn pixels on the history chart, and how many are in each series colour."""
    return page.evaluate("""() => {
        const c = document.querySelector('.panel canvas');
        if (!c) return null;
        const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
        const hex = (s) => { const m = s.match(/^#([0-9a-f]{6})/i); return m ? [0,2,4].map(i => parseInt(m[1].slice(i,i+2),16)) : null; };
        const want = {observed: hex(css('--color-accent')), forecast: hex(css('--color-chart-predicted-marker')),
                      typical: hex(css('--color-chart-historical'))};
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        const out = {drawn: 0, total: c.width * c.height, observed: 0, forecast: 0, typical: 0};
        for (let i = 0; i < d.length; i += 4) {
            if (d[i+3] < 200) { if (d[i+3] > 0) out.drawn++; continue; }
            out.drawn++;
            for (const [k, rgb] of Object.entries(want))
                if (rgb && Math.abs(d[i]-rgb[0]) < 12 && Math.abs(d[i+1]-rgb[1]) < 12 && Math.abs(d[i+2]-rgb[2]) < 12) out[k]++;
        }
        return out;
    }""")


class TestBackend:
    """Throwaway backend on TEST_PORT over a snapshot copy of the DB (never the live one)."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="trafficiq_uitest_"))
        self.db = self.dir / "trafficiq.db"
        self.proc = None

    def snapshot(self, stale_route=None, stale_hours=2):
        src = sqlite3.connect(f"file:{ROOT / 'data' / 'trafficiq.db'}?mode=ro", uri=True)
        dst = sqlite3.connect(self.db)
        src.backup(dst)
        src.close()
        removed = 0
        if stale_route:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=stale_hours)).isoformat()
            removed = dst.execute("DELETE FROM route_observations WHERE route_name = ? AND collected_at >= ?",
                                  (stale_route, cutoff)).rowcount
            dst.commit()
        dst.close()
        return removed

    def start(self):
        env = os.environ | {"TRAFFICIQ_DB_PATH": str(self.db), "HF_HUB_OFFLINE": "1"}
        flags = 0x00004000 if os.name == "nt" else 0  # BELOW_NORMAL_PRIORITY_CLASS: never compete with collection
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(TEST_PORT)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        for _ in range(120):
            try:
                api("/api/status", TEST_API)
                return
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                time.sleep(0.5)
        raise RuntimeError("test backend didn't start")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=20)
        self.proc = None

    @staticmethod
    def redirect(ctx):
        """Send the page's :8000 API calls to the test backend; if it's down, the call fails
        exactly as it would with the real backend down."""
        def handler(route, request):
            url = request.url.replace("localhost:8000", f"127.0.0.1:{TEST_PORT}").replace("127.0.0.1:8000", f"127.0.0.1:{TEST_PORT}")
            try:
                route.fulfill(response=route.fetch(url=url))
            except Exception:
                route.abort("connectionrefused")
        ctx.route(re.compile(r"^http://(localhost|127\.0\.0\.1):8000/"), handler)


# ---------- 1. positive cases ----------

@case("P01", "Positive", "Dashboard loads with today's date and the current hour",
      ["Open http://localhost:5173/", "Look at the header and the route selector"],
      "Header shows TrafficIQ and live collection status; route selector lists the 12 dashboard routes (15 collected, 3 hidden)")
def t_p01(ctx):
    page = open_dashboard(ctx)
    expect(page.locator(".app-header h1")).to_have_text("TrafficIQ")
    expect(page.locator(".collection-status")).to_contain_text("Routes: live", timeout=TIMEOUT_MS)
    collected, shown = api("/api/routes"), dashboard_routes()
    check(len(collected) == CONFIGURED_ROUTES, f"expected {CONFIGURED_ROUTES} configured routes, API has {len(collected)}")
    check(len(shown) == DASHBOARD_ROUTES, f"expected {DASHBOARD_ROUTES} dashboard routes, got {len(shown)}")
    options = page.locator(".route-select select option:not([disabled])")
    expect(options).to_have_count(DASHBOARD_ROUTES, timeout=TIMEOUT_MS)
    values = [options.nth(i).get_attribute("value") for i in range(options.count())]
    check(values == [r["name"] for r in shown], f"dropdown {values} != API order minus hidden")
    select_route(page, CONTROL_ROUTE)
    expect(page.locator(".route-prediction input[type=date]")).to_have_value(today())
    expect(page.locator(".route-prediction select")).to_have_value(str(datetime.now(IST).hour))
    return f"{DASHBOARD_ROUTES} routes listed (API {CONFIGURED_ROUTES}, {len(HIDDEN_ROUTES)} hidden), default slot {today()} {datetime.now(IST).hour:02d}:00", shot(page, "P01")


@case("P02", "Positive", "Selecting a route shows every dashboard panel",
      ["Select silk_board_to_ecity in 'Select the route'"],
      "Current reading ('Now: …'), history chart, predicted travel time, route map and Nearby Events all appear")
def t_p02(ctx):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    expect(page.locator(".route-select__current")).to_contain_text("Now:", timeout=TIMEOUT_MS)
    expect(page.locator(".panel canvas")).to_be_visible(timeout=TIMEOUT_MS)
    expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
    expect(page.locator(".route-navigation .leaflet-container")).to_be_visible()
    expect(page.locator(".nearby-events h2")).to_be_visible(timeout=TIMEOUT_MS)
    return "all five panels rendered", shot(page, "P02")


@case("P03", "Positive", "Prediction for a valid date/hour matches the backend",
      ["Select silk_board_to_ecity", "Pick today and the next hour (inside Model A's 4-hour window)"],
      "Speed, duration, confidence badge and summary line equal the /predict answer for that slot; summary is based on current road conditions")
def t_p03(ctx):
    anchor, _ = anchor_window()
    check(anchor is not None, "Model A has no live window right now (outside 07:00-22:00) — run between 08:00 and 21:00")
    h = min((anchor + timedelta(hours=1)).hour, 23)
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    set_slot(page, today(), h)
    exp = predict(CONTROL_ROUTE, today(), h)
    wait_summary(page, exp["explanation"])
    vals = page.locator(".route-prediction__value").all_inner_texts()
    check(vals[0] == f"{js(exp['adjusted_speed_kmh'])} km/h", f"speed shown {vals[0]!r}, API {exp['adjusted_speed_kmh']}")
    check(vals[1] == f"{js(exp['adjusted_duration_minutes'])} min", f"duration shown {vals[1]!r}, API {exp['adjusted_duration_minutes']}")
    badge = page.locator(".route-prediction__confidence-badge").inner_text()
    check(badge == CONFIDENCE_LABELS[exp["confidence"]], f"badge {badge!r} vs {exp['confidence']}")
    check(exp["forecast_model"] == "model_a_dae", f"expected the live model, got {exp['forecast_model']}")
    check("based on current road conditions" in exp["explanation"], "summary doesn't say it's based on current conditions")
    return f"{h:02d}:00 -> {vals[1]}, {vals[0]}, '{badge}'", shot(page, "P03", page.locator(".route-prediction"))


@case("P04", "Positive", "A detected police advisory gives the right explanation and source card",
      ["Select silk_board_to_ecity", "Pick 28-10-2026, 10:00 (a Bengaluru Traffic Police advisory was posted at 08:12)"],
      "Summary names the reported incident in plain language (no model or file names); one card 'Traffic Advisory — Bengaluru "
      "Traffic Police' with how long ago it was posted and the full Kannada + English post, shown once, not cut off")
def t_p04(ctx):
    route, d, h = ADVISORY_CASE
    exp = predict(route, d, h)
    check(exp["matched_events"], "no stored advisory matches this slot any more")
    page = open_dashboard(ctx)
    select_route(page, route)
    set_slot(page, d, h)
    wait_summary(page, exp["explanation"])
    summary = exp["explanation"]
    check("incident" in summary, f"summary doesn't mention the incident: {summary!r}")
    for banned in ("Model A", ".py", "route-days", "07:00", "22:00", "historical average", "TF-IDF"):
        check(banned not in summary, f"technical term {banned!r} in summary")
    card = page.locator(".source-card").first
    expect(card.locator(".source-card__label")).to_have_text("Traffic Advisory — Bengaluru Traffic Police")
    ago = card.locator(".source-card__time").inner_text()
    check(re.fullmatch(r"\d+(\.\d)? (min|hours?|days?) ago", ago), f"time label {ago!r}")
    text = card.locator(".source-card__text").inner_text()
    check(re.search(r"[ಀ-೿]", text), "no Kannada text in the card")
    check("Traffic advisory" in text and "slow-moving traffic" in text, "English part missing")
    check("…" not in text and "..." not in text, "text is truncated")
    check(" ".join(text.split()) == " ".join(exp["matched_events"][0]["text"].split()), "card text differs from the stored post")
    english = "Due to a vehicle breakdown near Silk board junction"
    occurrences = page.locator(".route-prediction").inner_text().count(english)
    check(occurrences == 1, f"post text appears {occurrences} times in the panel")
    return f"summary: {summary!r}; card posted {ago}", shot(page, "P04", page.locator(".route-prediction"))


@case("P05", "Positive", "A slot with no detected events says so plainly",
      ["Select silk_board_to_ecity", "Pick tomorrow, 09:00"],
      "Summary: 'Expect typical weekday/weekend traffic for 09:00. No incidents reported near this route so far.'; no source card; "
      "badge 'No events'")
def t_p05(ctx):
    d = (datetime.now(IST).date() + timedelta(days=1)).isoformat()
    exp = predict(CONTROL_ROUTE, d, 9)
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    set_slot(page, d, 9)
    wait_summary(page, exp["explanation"])
    check("No incidents reported near this route so far." in exp["explanation"], exp["explanation"])
    expect(page.locator(".source-card")).to_have_count(0)
    expect(page.locator(".route-prediction__confidence-badge")).to_have_text("No events")
    return exp["explanation"], shot(page, "P05", page.locator(".route-prediction"))


@case("P06", "Positive", "Route map draws the route in the predicted congestion colour",
      ["Select silk_board_to_ecity (today, current hour)", "Look at the Route map panel"],
      "Route line with start/destination markers; line colour and badge match the prediction's congestion level; caption repeats the predicted minutes")
def t_p06(ctx):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    exp = predict(CONTROL_ROUTE, today(), datetime.now(IST).hour)
    wait_summary(page, exp["explanation"])
    level = exp["congestion_level"]
    expect(page.locator(".route-navigation__badge")).to_have_text(LEVEL_LABELS[level])
    paths = page.locator(".route-navigation .leaflet-overlay-pane path")
    expect(paths).to_have_count(4, timeout=TIMEOUT_MS)  # casing + line + 2 markers
    want = page.evaluate(f"getComputedStyle(document.documentElement).getPropertyValue('--color-congestion-{level}').trim()")
    stroke = paths.nth(1).get_attribute("stroke")
    check(stroke.lower() == want.lower(), f"line colour {stroke} vs --color-congestion-{level} {want}")
    minutes = exp["adjusted_duration_minutes"]
    expect(page.locator(".route-navigation__meta")).to_contain_text(f"TrafficIQ predicts {minutes} min")
    return f"{LEVEL_LABELS[level]}, line {stroke}", shot(page, "P06", page.locator(".route-navigation"))


@case("P07", "Positive", "Changing the hour updates the prediction",
      ["Select silk_board_to_ecity, today", "Change the hour from 09:00 to 18:00"],
      "The numbers and summary change to the 18:00 prediction (no stale 09:00 values left on screen)")
def t_p07(ctx):
    d = (datetime.now(IST).date() + timedelta(days=1)).isoformat()
    a, b = predict(CONTROL_ROUTE, d, 9), predict(CONTROL_ROUTE, d, 18)
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    set_slot(page, d, 9)
    wait_summary(page, a["explanation"])
    page.locator(".route-prediction select").select_option("18")
    wait_summary(page, b["explanation"])
    expect(page.locator(".route-prediction__value").nth(1)).to_have_text(f"{js(b['adjusted_duration_minutes'])} min")
    return f"09:00 {js(a['adjusted_duration_minutes'])} min -> 18:00 {js(b['adjusted_duration_minutes'])} min", shot(page, "P07", page.locator(".route-prediction"))


# ---------- 2. negative / edge cases ----------

@case("N01", "Negative", "Date far in the past (01-01-2000)",
      ["Select silk_board_to_ecity", "Type 01-01-2000 in the date field"],
      "Date is rejected or clearly flagged as outside the period TrafficIQ has data for — not presented as a normal prediction")
def t_n01(ctx):
    return _far_date(ctx, "N01", "2000-01-01")


@case("N02", "Negative", "Date far in the future (31-12-2099)",
      ["Select silk_board_to_ecity", "Type 31-12-2099 in the date field"],
      "Date is rejected or clearly flagged as too far ahead — not presented as a normal prediction")
def t_n02(ctx):
    return _far_date(ctx, "N02", "2099-12-31")


def _far_date(ctx, tid, d):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
    calls = []
    page.on("request", lambda r: "/predict" in r.url and calls.append(r.url))
    page.locator(".route-prediction input[type=date]").fill(d)
    notice = page.locator(".route-prediction__notice")
    expect(notice).to_be_visible(timeout=TIMEOUT_MS)
    page.wait_for_timeout(1500)
    date_input = page.locator(".route-prediction input[type=date]")
    out_of_range = page.evaluate("() => !document.querySelector('.route-prediction input[type=date]').checkValidity()")
    text = notice.inner_text()
    shown = page.locator(".why__summary").count() > 0
    name = shot(page, tid, page.locator(".route-prediction"))
    actual = (f"picker limits {date_input.get_attribute('min')} to {date_input.get_attribute('max')}; "
              f"input flagged invalid={out_of_range}; notice: {text!r}; prediction shown={shown}; predict requests={len(calls)}")
    check(out_of_range, f"date input accepted the date ({actual})")
    check(re.search(r"outside the range", text) and re.search(r"Pick a date from", text), f"notice unclear ({actual})")
    check(not shown and not calls, f"a prediction was still requested/shown ({actual})")
    return actual, name


@case("N03", "Negative", "Date field cleared (invalid / empty date)",
      ["Select silk_board_to_ecity", "Clear the date field"],
      "A plain message ('Pick a date to see the prediction.') replaces the prediction; no crash, other panels keep working")
def t_n03(ctx):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
    page.locator(".route-prediction input[type=date]").fill("")
    err = page.locator(".route-prediction__notice")
    expect(err).to_have_text("Pick a date to see the prediction.", timeout=TIMEOUT_MS)
    expect(page.locator(".why__summary")).to_have_count(0)
    expect(page.locator(".panel canvas")).to_be_visible()
    return f"message: {err.inner_text()!r}", shot(page, "N03", page.locator(".route-prediction"))


@case("N04", "Negative", "Hour can only be a valid hour",
      ["Open the Hour dropdown"],
      "Exactly 24 choices, 00:00 to 23:00 — an invalid hour (e.g. 24) can't be chosen")
def t_n04(ctx):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    opts = page.locator(".route-prediction select option").all_inner_texts()
    check(opts == [f"{h:02d}:00" for h in range(24)], f"options {opts[:3]}…{opts[-2:]} ({len(opts)})")
    return "24 options, 00:00-23:00", None


@case("N05", "Negative", "Route with no recent data (no reading in the last 2 hours)",
      [f"Test backend on a DB copy with {STALE_ROUTE}'s last 2 h of readings removed",
       f"Select {STALE_ROUTE}, today, current hour"],
      "Prediction still shown, falling back to typical traffic for that hour ('Expect typical … traffic'); no live forecast line on "
      "the chart; other routes keep their live forecast")
def t_n05(ctx, backend):
    removed = backend.snapshot(stale_route=STALE_ROUTE)
    backend.start()
    try:
        TestBackend.redirect(ctx)
        h = datetime.now(IST).hour
        exp = predict(STALE_ROUTE, today(), h, TEST_API)
        control = predict(CONTROL_ROUTE, today(), h, TEST_API)
        page = open_dashboard(ctx)
        select_route(page, STALE_ROUTE)
        wait_summary(page, exp["explanation"])
        check(exp["forecast_model"] == "historical_average", f"stale route used {exp['forecast_model']}")
        check(exp["explanation"].startswith("Expect typical"), exp["explanation"])
        check(not exp["model_a_horizons"], "stale route still has a live forecast line")
        expect(page.locator(".route-chart__caption")).to_contain_text("No Model A forecast line")
        check(control["forecast_model"] == "model_a_dae" or not control["forecast_anchor"],
              f"control route lost its live forecast too ({control['forecast_model']})")
        return (f"{removed} readings removed; stale route -> {exp['explanation']!r} ({exp['model_a_unavailable_reason']}); "
                f"control route -> {control['forecast_model']}"), shot(page, "N05")
    finally:
        backend.stop()


@case("N06", "Negative", "Backend unreachable when the page opens",
      ["Stop the (test) backend", "Open the dashboard"],
      "Clear 'Backend unreachable' / 'Routes unavailable' messages instead of a blank or broken page")
def t_n06(ctx, backend):
    TestBackend.redirect(ctx)  # test backend not started = unreachable
    page = open_dashboard(ctx)
    expect(page.locator(".collection-status--bad")).to_have_text("Backend unreachable", timeout=TIMEOUT_MS)
    expect(page.locator(".panel").first).to_contain_text("Routes unavailable", timeout=TIMEOUT_MS)
    return f"header: 'Backend unreachable'; panel: {page.locator('.panel').first.inner_text()!r}", shot(page, "N06")


@case("N07", "Negative", "Backend briefly unreachable while in use, then back",
      ["Use the dashboard normally (test backend)", "Stop the backend, change the hour",
       "Start the backend again, change the hour again"],
      "While down: an error message for the prediction and 'Backend unreachable' in the header within a minute; "
      "after it's back: the next change shows a prediction again and the header returns to live — no page reload needed")
def t_n07(ctx, backend):
    backend.snapshot()
    backend.start()
    try:
        TestBackend.redirect(ctx)
        page = open_dashboard(ctx)
        select_route(page, CONTROL_ROUTE)
        expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
        backend.stop()
        page.locator(".route-prediction select").select_option("6")
        expect(page.locator(".route-prediction__error")).to_be_visible(timeout=TIMEOUT_MS)
        expect(page.locator(".collection-status--bad")).to_have_text("Backend unreachable", timeout=STATUS_REFRESH_S * 1000)
        down = shot(page, "N07_down")
        backend.start()
        page.locator(".route-prediction select").select_option("7")
        expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
        expect(page.locator(".collection-status")).to_contain_text("Routes:", timeout=STATUS_REFRESH_S * 1000)
        return f"down: error + 'Backend unreachable' (see {down}); back: prediction and header recovered", shot(page, "N07")
    finally:
        backend.stop()


@case("N08", "Negative", "Backend down when the page opens, then comes back",
      ["Open the dashboard with the (test) backend stopped", "Start the backend", "Wait about a minute without reloading"],
      "The dashboard recovers by itself: header returns to live and the route list loads, without a page reload")
def t_n08(ctx, backend):
    backend.snapshot()
    TestBackend.redirect(ctx)
    page = open_dashboard(ctx)
    expect(page.locator(".panel").first).to_contain_text("retrying automatically", timeout=TIMEOUT_MS)
    backend.start()
    try:
        expect(page.locator(".collection-status")).to_contain_text("Routes:", timeout=STATUS_REFRESH_S * 1000)
        try:
            expect(page.locator(".route-select select")).to_be_visible(timeout=STATUS_REFRESH_S * 1000)
            routes_ok = True
        except AssertionError:
            routes_ok = False
        name = shot(page, "N08")
        n_routes = page.locator(".route-select select option:not([disabled])").count()
        if routes_ok:
            select_route(page, CONTROL_ROUTE)
            expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
        actual = (f"while down: 'Routes unavailable … retrying automatically'; after restart: header live, "
                  f"route list recovered without reload={routes_ok} ({n_routes} routes), prediction loads")
        check(routes_ok and n_routes == DASHBOARD_ROUTES, actual)
        return actual, name
    finally:
        backend.stop()


def _boundary(ctx, tid, target, inside):
    anchor, last = anchor_window()
    check(anchor is not None, "Model A has no live window right now (outside 07:00-22:00) — run between 08:00 and 21:00")
    t = target(anchor, last)
    d, h = t.date().isoformat(), t.hour
    exp = predict(CONTROL_ROUTE, d, h)
    check(predict(CONTROL_ROUTE, today(), datetime.now(IST).hour)["forecast_anchor"] == anchor.isoformat(),
          "a new reading arrived mid-test — re-run")
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    set_slot(page, d, h)
    wait_summary(page, exp["explanation"])
    want = "model_a_dae" if inside else "historical_average"
    check(exp["forecast_model"] == want, f"{d} {h:02d}:00 used {exp['forecast_model']}, expected {want}")
    phrase = "based on current road conditions" if inside else "Expect typical"
    check(phrase in exp["explanation"], exp["explanation"])
    window = f"window {anchor:%H:%M}-{last:%H:%M}"
    return f"{window}; {h:02d}:00 -> {exp['forecast_model']}: {exp['explanation'][:70]!r}", shot(page, tid, page.locator(".route-prediction"))


@case("N09", "Edge", "Model A boundary: last hour inside the 4-hour window",
      ["Read Model A's current window (newest reading + 4 h)", "Pick today, the last whole hour inside it"],
      "Live forecast used: summary 'Traffic … based on current road conditions'")
def t_n09(ctx):
    return _boundary(ctx, "N09", lambda a, last: last.replace(minute=0), inside=True)


@case("N10", "Edge", "Model A boundary: first hour after the 4-hour window",
      ["Same window", "Pick the next hour (just outside it)"],
      "Falls back to the typical-traffic estimate: summary 'Expect typical … traffic for HH:00'")
def t_n10(ctx):
    return _boundary(ctx, "N10", lambda a, last: last.replace(minute=0) + timedelta(hours=1), inside=False)


@case("N11", "Edge", "Model A boundary: hour before the newest reading",
      ["Same window", "Pick the hour before the newest reading's hour (in the past)"],
      "Falls back to the typical-traffic estimate (the live model only forecasts forward)")
def t_n11(ctx):
    return _boundary(ctx, "N11", lambda a, last: a.replace(minute=0) - timedelta(hours=1), inside=False)


@case("N13", "Negative", "Date range boundaries (first and last allowed day, and one day past each)",
      ["Select silk_board_to_ecity", "Enter the first allowed date (first day of data collection), then the day before it",
       "Enter the last allowed date (today + 30 days), then the day after it"],
      "Both boundary dates give a normal prediction; the day before the first and the day after the last are flagged "
      "with the out-of-range notice and no prediction")
def t_n13(ctx):
    status = api("/api/status")
    first = datetime.fromisoformat(status["observations_earliest"]).astimezone(IST).date()
    last = datetime.now(IST).date() + timedelta(days=30)
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    expect(page.locator(".why__summary")).to_be_visible(timeout=TIMEOUT_MS)
    date_input = page.locator(".route-prediction input[type=date]")
    check(date_input.get_attribute("min") == first.isoformat(), f"min={date_input.get_attribute('min')}, expected {first}")
    check(date_input.get_attribute("max") == last.isoformat(), f"max={date_input.get_attribute('max')}, expected {last}")
    results = []
    for d, ok in ((first, True), (first - timedelta(days=1), False), (last, True), (last + timedelta(days=1), False)):
        exp = predict(CONTROL_ROUTE, d.isoformat(), 9) if ok else None
        page.locator(".route-prediction select").select_option("9")
        date_input.fill(d.isoformat())
        if ok:
            wait_summary(page, exp["explanation"])
            expect(page.locator(".route-prediction__notice")).to_have_count(0)
        else:
            expect(page.locator(".route-prediction__notice")).to_contain_text("outside the range", timeout=TIMEOUT_MS)
            expect(page.locator(".why__summary")).to_have_count(0)
        results.append(f"{d:%d-%m-%Y} {'prediction' if ok else 'flagged'}")
    return "picker min/max correct; " + ", ".join(results), shot(page, "N13", page.locator(".route-prediction"))


@case("N12", "Edge", "Route with no nearby events: city-wide fallback",
      ["Select a route with no event venue in the last 7 days (silk_board_to_ecity)", "Look at Nearby Events"],
      "Heading 'Also happening in Bengaluru this week (n)', note 'Nothing found near this route — showing events elsewhere "
      "in the city.', and at least one event listed")
def t_n12(ctx):
    res = api(f"/api/routes/{CONTROL_ROUTE}/nearby-events?days=7")
    check(res["scope"] == "city", f"{CONTROL_ROUTE} has route-level events now (scope={res['scope']}) — pick another route")
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    head = page.locator(".nearby-events h2")
    expect(head).to_have_text(f"Also happening in Bengaluru this week ({res['total']})", timeout=TIMEOUT_MS)
    expect(page.locator(".nearby-events")).to_contain_text("Nothing found near this route")
    n = page.locator(".nearby-events li").count()
    check(n >= 1, "no events listed")
    return f"{head.inner_text()!r}, {n} items", shot(page, "N12", page.locator(".nearby-events"))


# ---------- 3. dashboard functionality ----------

@case("D01", "Dashboard", "History chart renders with all its series",
      ["Select silk_board_to_ecity (today, current hour)", "Look at the chart; switch 24h / 72h / 7d"],
      "Chart drawn with observed readings, typical (historical-average) line and live forecast line; caption gives the selected "
      "time's minutes; each window button reloads the chart with that many hours")
def t_d01(ctx):
    page = open_dashboard(ctx)
    select_route(page, CONTROL_ROUTE)
    exp = predict(CONTROL_ROUTE, today(), datetime.now(IST).hour)
    wait_summary(page, exp["explanation"])
    expect(page.locator(".route-chart__caption")).to_contain_text(f"{js(exp['adjusted_duration_minutes'])} min", timeout=TIMEOUT_MS)
    page.wait_for_timeout(1500)  # Chart.js animation
    s = canvas_stats(page)
    check(s and s["drawn"] > 0.02 * s["total"], f"chart looks blank: {s}")
    check(s["observed"] > 200, f"observed series not drawn: {s}")
    check(s["typical"] > 50, f"typical line not drawn: {s}")
    if exp["model_a_horizons"]:
        check(s["forecast"] > 20, f"forecast line not drawn: {s}")
    hours = []
    for label, hrs in (("24h", 24), ("7d", 168), ("72h", 72)):
        with page.expect_response(lambda r, hrs=hrs: f"/history?hours={hrs}" in r.url and r.ok, timeout=TIMEOUT_MS):
            page.get_by_role("button", name=label).click()
        expect(page.get_by_role("button", name=label)).to_have_class(re.compile("window-btn--active"))
        hours.append(label)
    return f"pixels: {s['observed']} observed, {s['typical']} typical, {s['forecast']} forecast; windows {hours} OK", shot(page, "D01")


@case("D02", "Dashboard", "Nearby Events is never blank (all 12 dashboard routes)",
      ["Select each of the 12 routes in the dropdown in turn", "Look at Nearby Events each time"],
      "Every route shows a heading ('Near your route' or 'Also happening in Bengaluru this week') with at least one event")
def t_d02(ctx):
    page = open_dashboard(ctx)
    rows = []
    for r in dashboard_routes():
        select_route(page, r["name"])
        res = api(f"/api/routes/{r['name']}/nearby-events?days=7")
        expect(page.locator(".nearby-events h2")).to_have_text(f"{res['scope_label']} ({res['total']})", timeout=TIMEOUT_MS)
        n = page.locator(".nearby-events li").count()
        check(n >= 1, f"{r['name']}: blank Nearby Events")
        rows.append(f"{r['name']}: {res['scope']} {n}")
    return f"{len(rows)}/{DASHBOARD_ROUTES} non-blank ({sum('city' in x for x in rows)} city-wide, {sum(' route ' in x for x in rows)} near route)", shot(page, "D02", page.locator(".nearby-events"))


@case("D03", "Dashboard", "Clicking a source card opens the original post",
      ["Select silk_board_to_ecity, 28-10-2026, 10:00", "Click anywhere on the advisory card"],
      "The original X post (its stored URL) opens in a new tab; the dashboard tab stays as it was")
def t_d03(ctx):
    route, d, h = ADVISORY_CASE
    exp = predict(route, d, h)
    url = exp["matched_events"][0]["url"]
    # stub X so the test never contacts x.com (project rule: no live probing of the account)
    ctx.route(re.compile(r"^https://(x|twitter)\.com/"), lambda r: r.fulfill(status=200, content_type="text/html", body="<title>stub</title>"))
    page = open_dashboard(ctx)
    select_route(page, route)
    set_slot(page, d, h)
    wait_summary(page, exp["explanation"])
    card = page.locator("a.source-card").first
    check(card.get_attribute("target") == "_blank", "card doesn't open a new tab")
    with ctx.expect_page() as popup:
        card.locator(".source-card__text").click()  # click the text, not just the link line
    tab = popup.value
    tab.wait_for_load_state()
    check(tab.url == url, f"opened {tab.url}, expected {url}")
    check(page.url.startswith(FRONTEND_URL), "dashboard tab navigated away")
    tab.close()
    return f"new tab -> {url}", shot(page, "D03", page.locator(".source-card").first)


@case("D04", "Dashboard", "Header shows live collection status",
      ["Open the dashboard", "Read the header"],
      "'Routes: live, updated N min ago' and X's last fetch time; matches /api/status")
def t_d04(ctx):
    st = api("/api/status")
    page = open_dashboard(ctx)
    status = page.locator(".collection-status")
    expect(status).to_contain_text("Routes: live" if st["is_collecting"] else "Routes: stale", timeout=TIMEOUT_MS)
    expect(status).to_contain_text("X: last fetch")
    return status.inner_text().replace("\n", " | "), shot(page, "D04", page.locator(".app-header"))


# ---------- runner ----------

def main():
    only = set(sys.argv[1:])
    RESULTS_DIR.mkdir(exist_ok=True)
    results = []
    backend = TestBackend()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for c in sorted(CASES, key=lambda c: ("PND".index(c["id"][0]), c["id"])):
            if only and c["id"] not in only:
                continue
            ctx = browser.new_context(viewport={"width": 1400, "height": 1000}, timezone_id="Asia/Kolkata")
            ctx.set_default_timeout(TIMEOUT_MS)
            started = time.time()
            try:
                args = (ctx, backend) if c["fn"].__code__.co_argcount == 2 else (ctx,)
                actual, screenshot = c["fn"](*args)
                status = "PASS"
            except Check as e:
                actual, screenshot, status = str(e), None, "FAIL"
            except Exception as e:  # assertion timeouts from expect() are failures too
                msg = str(e).splitlines()[0][:300]
                actual, screenshot, status = msg, None, "FAIL"
                traceback.print_exc()
            finally:
                ctx.close()
            if screenshot is None and (RESULTS_DIR / f"{c['id']}.png").exists():
                screenshot = f"{c['id']}.png"
            r = {k: c[k] for k in ("id", "group", "title", "steps", "expected")} | {
                "actual": actual, "status": status, "screenshot": screenshot, "seconds": round(time.time() - started, 1)}
            results.append(r)
            print(f"{r['id']:4s} {status:4s} {r['seconds']:6.1f}s  {c['title']}\n      -> {actual}", flush=True)
        browser.close()
    backend.stop()
    run = {"run_at": datetime.now(IST).isoformat(timespec="seconds"), "frontend": FRONTEND_URL, "results": results}
    (RESULTS_DIR / "results.json").write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    passed = sum(r["status"] == "PASS" for r in results)
    print(f"\n{passed}/{len(results)} passed — {RESULTS_DIR / 'results.json'}")


if __name__ == "__main__":
    main()
