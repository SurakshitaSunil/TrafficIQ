"""
refresh_x_session.py — put fresh X session cookies into .env after X locks or logs out
the account (see x_status.py for how that gets noticed).

  1. Log into the X account in a normal browser and clear any verification challenge.
  2. DevTools (F12) -> Application -> Cookies -> https://x.com -> copy auth_token and ct0.
  3. Run this and paste them when asked (input is hidden, nothing is echoed or logged).

It rewrites only the X_AUTH_TOKEN / X_CT0 lines of .env (other lines untouched), then
offers a test fetch right away. The running scheduler re-reads .env on every X run
(twitter_fetcher.py), so it needs no restart; without the test, the next scheduled X
run (within 4 h) picks the cookies up.

Usage:
    venv\\Scripts\\python.exe scraping\\refresh_x_session.py
"""

import os
import re
import sys
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import x_status  # noqa: E402

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
EXPECTED = {"X_AUTH_TOKEN": r"[0-9a-f]{40}", "X_CT0": r"[0-9a-f]{32,}"}  # usual cookie shapes


def ask(name: str, cookie: str) -> str:
    while True:
        value = getpass(f"Paste {cookie} (hidden): ").strip().strip('"\'')
        if not value:
            print("  empty — try again")
        elif re.fullmatch(EXPECTED[name], value):
            return value
        elif input(f"  that doesn't look like a usual {cookie} ({len(value)} chars). Use it anyway? [y/N] ").lower() == "y":
            return value


def write_env(values: dict) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values:
            out.append(f"{key}={values[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    tmp = ENV_PATH.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, ENV_PATH)


def main() -> None:
    print(__doc__.split("Usage:")[0].strip(), "\n")
    values = {"X_AUTH_TOKEN": ask("X_AUTH_TOKEN", "auth_token"), "X_CT0": ask("X_CT0", "ct0")}
    write_env(values)
    print(f"\nwrote X_AUTH_TOKEN and X_CT0 to {ENV_PATH}")

    if input("Run a test X fetch now (~1-2 min, one normal fetch of every account)? [Y/n] ").lower() in ("", "y", "yes"):
        import twitter_fetcher
        try:
            twitter_fetcher.run()
        except Exception as e:
            x_status.record_failure(f"{type(e).__name__}: {e}")
            print(f"\nX fetch FAILED: {e}\nThe cookies may be wrong or X still has the account locked.")
            sys.exit(1)
        x_status.record_success()
        print("X fetch OK — collection is back. (Recorded in data/x_status.json.)")


if __name__ == "__main__":
    main()
