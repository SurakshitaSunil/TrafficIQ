"""
scheduler.py — TrafficIQ collection loop

Runs maps_scraper.py on routes_config.json's `poll_interval_minutes`,
rss_fetcher.py on `social_poll_interval_minutes`, and twitter_fetcher.py on its own,
much slower `twitter_poll_interval_minutes`, indefinitely, until you stop it (Ctrl+C).
After each RSS and each X fetch it runs Model B (models/event_detection/classify_events.py)
over newly collected items. Every X run's outcome goes to data/x_status.json, and a
Windows notification fires after repeated X failures (see x_status.py).

This is the script you leave running for weeks to build the local dataset
Model A fine-tunes on and Model B trains from. Run it in a terminal you can
leave open (or under `nohup`/`tmux`/a scheduled task on your machine), and
check data/collection.log periodically.

Usage:
    python scheduler.py
"""

import ctypes
import json
import platform
import socket
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import maps_scraper
import reddit_fetcher
import rss_fetcher
import twitter_fetcher
import x_status

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "routes_config.json"
LOG_PATH = ROOT / "data" / "collection.log"

TICK_SECONDS = 60  # how often the loop wakes up to check whether a job is due

# Model B classification runs in a child process: the ~1 GB Gemma model is freed as soon
# as it exits instead of staying resident in this long-running loop, and the scheduler
# never imports torch/transformers itself. The script stops itself at its time budget;
# the timeout here is only a backstop for a hung child.
CLASSIFY_SCRIPT = ROOT / "models" / "event_detection" / "classify_events.py"
CLASSIFY_TIME_BUDGET_SEC = 150
CLASSIFY_TIMEOUT_SEC = 600

# Connectivity check so a job doesn't have to wait out its full poll interval after a
# WiFi outage ends — once an offline-to-online transition has held for one more tick,
# both jobs fire immediately instead of waiting. RECONNECT_COOLDOWN_SEC guards against a flapping
# connection re-triggering repeatedly and bursting requests at Google Maps / Reddit.
# Hostnames, not bare IPs: on a flapping link a TCP connect to 8.8.8.8 can succeed
# while DNS still fails, and then every route in the catch-up pass comes back 'error'
# (seen 2026-10-08 08:18 and 11:16 IST). Resolving a name checks what the browser needs.
CONNECTIVITY_HOSTS = [("www.google.com", 443), ("one.one.one.one", 443)]
CONNECTIVITY_TIMEOUT_SEC = 3
RECONNECT_COOLDOWN_SEC = 300


def is_online() -> bool:
    for host, port in CONNECTIVITY_HOSTS:
        try:
            with socket.create_connection((host, port), timeout=CONNECTIVITY_TIMEOUT_SEC):
                return True
        except OSError:
            continue
    return False

# Windows SetThreadExecutionState flags — tells the OS not to let the machine sleep
# (idle timeout or the Modern Standby battery-conservation governor) while this
# process is alive, whether on AC or battery. Doesn't override an explicit lid-close/
# sleep-button action or a critical-battery forced shutdown, both of which are outside
# what any running process can (or should) block.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_AWAYMODE_REQUIRED = 0x00000040


def prevent_system_sleep() -> None:
    if platform.system() != "Windows":
        return
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
        )
    except Exception:
        pass  # best-effort — never let this block the scheduler from starting


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def log(message: str) -> None:
    stamp = datetime.now().isoformat(timespec="seconds")
    line = f"[{stamp}] {message}"
    print(line)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_job(name: str, fn) -> Exception | None:
    """Run one collector, never letting its failure kill the whole scheduler.
    Returns the exception if it failed, None if it succeeded."""
    try:
        log(f"starting job: {name}")
        fn()
        log(f"finished job: {name}")
        return None
    except Exception as e:
        log(f"job '{name}' FAILED — see traceback below, scheduler continues")
        log(traceback.format_exc())
        return e


def track_x_health(error: Exception | None) -> None:
    """Record the X run's outcome; notify on the desktop once failures repeat."""
    try:
        if error is None:
            before = x_status.read().get("consecutive_failures", 0)
            x_status.record_success()
            if before:
                log(f"  X collection recovered after {before} failed run(s)")
            return
        status = x_status.record_failure(f"{type(error).__name__}: {error}")
        if status["consecutive_failures"] >= x_status.ALERT_AFTER_FAILURES:
            shown = x_status.notify(*x_status.alert_text(status))
            log(f"  X has failed {status['consecutive_failures']} runs in a row — desktop alert "
                f"{'shown' if shown else 'could NOT be shown'}; fix with scraping/refresh_x_session.py")
    except Exception:
        log("  X health tracking failed (collection unaffected):")
        log(traceback.format_exc())


def classify_events() -> None:
    result = subprocess.run(
        [sys.executable, str(CLASSIFY_SCRIPT), "--time-budget-sec", str(CLASSIFY_TIME_BUDGET_SEC)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=CLASSIFY_TIMEOUT_SEC,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console flash under pythonw
    )
    summary = [line for line in result.stdout.splitlines() if line.startswith("event classification:")]
    if result.returncode != 0:
        raise RuntimeError(f"classify_events.py exited {result.returncode}:\n{result.stderr[-3000:]}")
    log(f"  {summary[-1] if summary else 'classify_events.py finished (no summary line)'}")


def main() -> None:
    config = load_config()
    maps_interval_sec = config.get("poll_interval_minutes", 20) * 60
    social_interval_sec = config.get("social_poll_interval_minutes", 60) * 60
    twitter_interval_sec = config.get("twitter_poll_interval_minutes", 240) * 60

    prevent_system_sleep()

    log("TrafficIQ scheduler starting")
    log("  requested OS to stay awake on AC or battery (SetThreadExecutionState)")
    log(f"  route polling every {maps_interval_sec // 60} min")
    log(f"  social/news polling every {social_interval_sec // 60} min (BTP website fetcher disabled)")
    log(f"  X/Twitter polling every {twitter_interval_sec // 60} min")
    log("  press Ctrl+C to stop")

    # run each job once immediately, then on its own interval
    # (seeded to "already due" relative to now, not 0.0 — time.monotonic() is
    # time-since-boot on Windows, so comparing against 0.0 would wait until
    # system uptime passed the interval instead of running right away)
    startup = time.monotonic()
    last_maps_run = startup - maps_interval_sec
    last_social_run = startup - social_interval_sec
    last_twitter_run = startup - twitter_interval_sec
    last_reconnect_trigger = startup - RECONNECT_COOLDOWN_SEC
    was_online = is_online()
    reconnect_pending = False
    log(f"  initial connectivity check: {'online' if was_online else 'offline'}")

    try:
        while True:
            now = time.monotonic()

            online = is_online()
            if online and not was_online:
                # wait one more tick and require the link to still be up before the
                # catch-up pass, so a connection that's only half back doesn't burn it
                reconnect_pending = True
            elif not online:
                reconnect_pending = False
            elif reconnect_pending:
                reconnect_pending = False
                if now - last_reconnect_trigger >= RECONNECT_COOLDOWN_SEC:
                    log("connectivity restored — triggering an immediate collection cycle")
                    last_maps_run = now - maps_interval_sec
                    last_social_run = now - social_interval_sec
                    last_reconnect_trigger = now
                else:
                    log("connectivity restored, but still within cooldown from a previous "
                        "reconnect trigger — waiting for the normal schedule instead")
            was_online = online

            if now - last_maps_run >= maps_interval_sec:
                run_job("maps_scraper", maps_scraper.run)
                last_maps_run = now
                # if the link dropped during the pass (08:03 IST on 2026-10-08), note it
                # so the reconnect catch-up fires when it's back instead of waiting 20 min
                if not is_online():
                    was_online = False

            if now - last_social_run >= social_interval_sec:
                # reddit_fetcher disabled: Reddit's anonymous .json endpoints now return
                # a 403/HTML interstitial instead of JSON (both www. and old.reddit.com),
                # not fixable with a descriptive User-Agent alone. r/bangalore's own .rss
                # feed (plus a traffic-filtered search.rss) is listed in rss_feeds instead
                # and covers the same subreddit through rss_fetcher.run() below.
                # run_job("reddit_fetcher", reddit_fetcher.run)
                run_job("rss_fetcher", rss_fetcher.run)
                # btp_advisory_fetcher disabled 2026-10-29 (user's decision): the BTP site
                # (bangaloretrafficpolice.gov.in) timed out on every run for weeks, and the
                # same BTP advisories arrive via @blrcitytraffic in twitter_fetcher below.
                # run_job("btp_advisory_fetcher", btp_advisory_fetcher.run)
                run_job("classify_events", classify_events)
                last_social_run = now

            # Deliberately NOT reset by the reconnect trigger above: every X fetch spends
            # logged-in-account risk (see twitter_fetcher.py), so it only ever runs on its
            # own slow interval, never in an extra catch-up burst after an outage.
            if now - last_twitter_run >= twitter_interval_sec:
                track_x_health(run_job("twitter_fetcher", twitter_fetcher.run))
                run_job("classify_events", classify_events)
                last_twitter_run = now

            time.sleep(TICK_SECONDS)

    except KeyboardInterrupt:
        log("scheduler stopped by user (Ctrl+C)")


if __name__ == "__main__":
    main()
