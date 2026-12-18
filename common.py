"""Shared login/session helpers for the ASC scraper."""
import os
import re
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright  # noqa: F401  (re-exported)

# Always load .env from this file's folder, no matter where the script is run from
load_dotenv(Path(__file__).resolve().parent / ".env")

BASE = "https://asc.iitb.ac.in"
START_URL = f"{BASE}/acadmenu"
AUTH_FILE = Path("auth.json")  # saved session cookies (gitignored, keep private)
OUT = Path("output")
ASC_RE = re.compile(r"^https://asc\.iitb\.ac\.in")


def get_creds():
    user = (os.getenv("IITB_USER") or "").strip()
    pwd = (os.getenv("IITB_PASS") or "").strip()
    if not user or not pwd:
        sys.exit("Set IITB_USER and IITB_PASS in the `.env` file (see .env.example).")
    return user, pwd


def settle(page, timeout=15000):
    """Wait for network to go quiet, but don't fail if it never does."""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except PWTimeout:
        pass


def pw_frame(page):
    """Return the frame (main page or iframe/frameset) that has a password box, else None."""
    for fr in page.frames:
        try:
            if fr.locator("input[type=password]").count():
                return fr
        except Exception:
            pass  # frame was detached
    return None


def needs_login(page, wait_ms=5000):
    """True if a login form shows up in any frame. Frames load late, so wait a bit."""
    end = time.time() + wait_ms / 1000
    while True:
        if pw_frame(page):
            return True
        if time.time() >= end:
            return False
        page.wait_for_timeout(300)


def _fill_username(frame, user):
    box = frame.locator(
        "input:not([type=password]):not([type=hidden]):not([type=submit])"
        ":not([type=checkbox]):not([type=radio]):not([type=button]):not([type=image])"
    ).first
    box.wait_for(state="visible", timeout=15000)
    box.fill(user)


def _submit(frame, pw):
    """Click the Login button if there is one, else press Enter in the password box."""
    btn = frame.locator(
        "input[type=submit], input[type=image], input[type=button][value*=login i], "
        "button[type=submit], button:has-text('Login')"
    ).first
    if btn.count():
        btn.click()
    else:
        pw.press("Enter")


def login(page):
    """Login works for: SSO redirect, form inside a frame, 1-step and 2-step forms."""
    user, pwd = get_creds()

    sso = page.get_by_text(re.compile(r"continue to sso", re.I))
    if sso.count() and sso.first.is_visible():
        sso.first.click()
        page.wait_for_load_state("domcontentloaded")

    if not needs_login(page, wait_ms=20000):
        print("No login form found, probably already logged in.")
        return
    fr = pw_frame(page)
    pw = fr.locator("input[type=password]").first

    if pw.is_visible():
        _fill_username(fr, user)  # username + password on the same form
    else:
        _fill_username(fr, user)  # two-step form: username first
        page.keyboard.press("Enter")
        pw.wait_for(state="visible", timeout=20000)

    pw.fill(pwd)
    _submit(fr, pw)
    print("Login submitted, waiting for the result... (if OTP/captcha appears, complete it in the browser; 3 min)")

    # Success = no password box left in any frame (don't rely on the URL changing)
    end = time.time() + 180
    while time.time() < end:
        page.wait_for_timeout(1000)
        if not pw_frame(page):
            settle(page)
            print("Logged in.")
            return
    sys.exit("Login failed (the password form was still there after 3 min). Check the credentials in .env.")


def snapshot(page):
    """HTML + links of the page and all its frames (the portal is a frameset)."""
    parts, links = [], []
    for fr in page.frames:
        try:
            parts.append(f"<!-- FRAME name={fr.name!r} url={fr.url} -->\n{fr.content()}")
            links += fr.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        except Exception:
            pass  # frame detached
    return "\n".join(parts), list(dict.fromkeys(links))


def open_session(p, headless=False, on_response=None):
    """Launch browser, reuse saved session if valid, else log in. Returns (browser, ctx, page)."""
    browser = p.chromium.launch(headless=headless)
    kw = {"storage_state": str(AUTH_FILE)} if AUTH_FILE.exists() else {}
    ctx = browser.new_context(**kw)
    page = ctx.new_page()
    if on_response:
        page.on("response", on_response)

    page.goto(START_URL, wait_until="domcontentloaded")
    settle(page)
    if not ASC_RE.match(page.url) or needs_login(page):
        login(page)
    if page.url.rstrip("/") != START_URL:
        page.goto(START_URL, wait_until="domcontentloaded")
        settle(page)

    ctx.storage_state(path=str(AUTH_FILE))
    return browser, ctx, page
