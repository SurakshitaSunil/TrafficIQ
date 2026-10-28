"""
x_status.py — outcome of each X fetch, so an X outage is noticed in hours, not days.

X can always lock or log out the throwaway account (see twitter_fetcher.py), so instead
of trying to make that impossible, every X run's result goes into data/x_status.json
(last success, last attempt, consecutive failures, last error). After ALERT_AFTER_FAILURES
failures in a row (~8 h at the default 240-min interval) the scheduler shows a Windows
desktop notification, and repeats it on every further failed run until X recovers. The
backend's /api/status reads the same file for the dashboard. Fix: log into X in a
browser, then run scraping/refresh_x_session.py.
"""

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = ROOT / "data" / "x_status.json"
ALERT_AFTER_FAILURES = 2

# Windows' own toast API from built-in PowerShell — no module, service or key. The AppID is
# PowerShell's, so the toast shows as "Windows PowerShell". Text comes in via environment
# variables (XML-escaped), never spliced into the script.
_TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast scenario='reminder'><visual><binding template='ToastGeneric'><text>$env:TOAST_TITLE</text><text>$env:TOAST_BODY</text></binding></visual><actions><action content='Dismiss' arguments='dismiss' activationType='system'/></actions></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read() -> dict:
    try:
        return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"last_success": None, "last_attempt": None, "consecutive_failures": 0, "last_error": None}


def _write(status: dict) -> dict:
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, indent=2), encoding="utf-8")
    os.replace(tmp, STATUS_PATH)  # atomic, so the backend never reads half a file
    return status


def record_success() -> dict:
    now = _now()
    return _write(read() | {"last_success": now, "last_attempt": now, "consecutive_failures": 0, "last_error": None})


def record_failure(error: str) -> dict:
    status = read()
    return _write(status | {"last_attempt": _now(), "consecutive_failures": status.get("consecutive_failures", 0) + 1,
                            "last_error": error[-500:]})


def notify(title: str, body: str) -> bool:
    """Best-effort Windows toast; returns False (never raises) if it couldn't be shown."""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST_PS],
            env=os.environ | {"TOAST_TITLE": escape(title), "TOAST_BODY": escape(body)},
            capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0
    except Exception:
        return False


def alert_text(status: dict) -> tuple[str, str]:
    last = status.get("last_success")
    since = f"{last[:16].replace('T', ' ')} UTC" if last else "none on record"
    return ("TrafficIQ: X collection is failing",
            f"{status['consecutive_failures']} X fetches in a row failed (last success: {since}). "
            "Log into the X account in a browser, clear any challenge, then run: "
            "venv\\Scripts\\python.exe scraping\\refresh_x_session.py")


if __name__ == "__main__":  # manual test: python scraping/x_status.py
    print(json.dumps(read(), indent=2))
    print("toast shown:", notify("TrafficIQ: test notification", "If you can read this, X outage alerts will reach you."))
