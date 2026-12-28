"""Sign-in window: the only place a browser is used.

The person types the password and the second factor into Worksection's own page.
Neither is read here; only the resulting session cookies are saved.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

from worksection_mcp.config import Settings
from worksection_mcp.secure_io import ensure_private_dir
from worksection_mcp.web.store import SessionStore

WAIT_SECONDS = 15 * 60


def open_window() -> None:
    """Start the sign-in window from a tool call, without waiting for it."""
    subprocess.Popen(
        [sys.executable, "-m", "worksection_mcp", "login"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def lock_window(path: Path) -> IO[str] | None:
    """Hold the returned file while the window is open. None: another window has it."""
    handle = path.open("w")
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _launch(playwright: Any, profile: Path) -> Any:  # pragma: no cover - needs a real browser
    from playwright.sync_api import Error

    problems = []
    for channel in ("chrome", "msedge", None):
        try:
            return playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile), channel=channel, headless=False, no_viewport=True
            )
        except Error as exc:
            problems.append(f"{channel or 'chromium'}: {str(exc).splitlines()[0]}")
    raise SystemExit("No browser could be opened. Install Google Chrome. " + "; ".join(problems))


def run_login(settings: Settings) -> int:  # pragma: no cover - needs a real browser and a person
    from playwright.sync_api import Error, sync_playwright

    store = SessionStore(settings)
    ensure_private_dir(store.state_dir)
    lock = lock_window(store.state_dir / "login.lock")
    if lock is None:
        print("A sign-in window is already open.", file=sys.stderr)
        return 1
    with lock, sync_playwright() as playwright:
        browser = _launch(playwright, store.profile)
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(store.account_url + "/")
        print("Sign in to Worksection in the opened window (tick 'remember me').", flush=True)
        deadline = time.monotonic() + WAIT_SECONDS
        user_id = None
        while not user_id and time.monotonic() < deadline:
            try:
                user_id = page.evaluate("() => (window.App && App.me && App.me.id) || null")
                if not user_id:
                    page.wait_for_timeout(1500)
            except Error:
                if page.is_closed():
                    print("The window was closed before sign-in finished.", file=sys.stderr)
                    return 1
                time.sleep(1.5)
        if not user_id:
            print("Timed out waiting for sign-in.", file=sys.stderr)
            return 1
        page.wait_for_timeout(2000)
        cookies = {
            c["name"]: c["value"]
            for c in browser.cookies(store.account_url)
            if "intercom" not in c["name"]
        }
        store.save(cookies, page.evaluate("navigator.userAgent"), user_id)
        browser.close()
    print("Signed in. The session is saved.", flush=True)
    return 0
