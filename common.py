"""Shared login/session helpers for the ASC scraper."""
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright  # noqa: F401  (re-exported)

load_dotenv()

BASE = "https://asc.iitb.ac.in"
START_URL = f"{BASE}/acadmenu"
AUTH_FILE = Path("auth.json")  # saved session cookies (gitignored, keep private)
OUT = Path("output")
ASC_RE = re.compile(r"^https://asc\.iitb\.ac\.in")


def get_creds():
    user, pwd = os.getenv("IITB_USER"), os.getenv("IITB_PASS")
    if not user or not pwd:
        sys.exit("`.env` file mein IITB_USER aur IITB_PASS set karo (.env.example dekho).")
    return user, pwd


def settle(page, timeout=15000):
    """Wait for network to go quiet, but don't fail if it never does."""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except PWTimeout:
        pass


def needs_login(page):
    return page.locator("input[type=password]").count() > 0


def _fill_username(page, user):
    box = page.locator(
        "input:not([type=password]):not([type=hidden]):not([type=submit])"
        ":not([type=checkbox]):not([type=radio]):not([type=button])"
    ).first
    box.wait_for(state="visible", timeout=15000)
    box.fill(user)


def login(page):
    """Generic SSO login: no hardcoded selectors, works for 1-step and 2-step forms."""
    user, pwd = get_creds()

    sso = page.get_by_text(re.compile(r"continue to sso", re.I))
    if sso.count() and sso.first.is_visible():
        sso.first.click()
        page.wait_for_load_state("domcontentloaded")

    pw = page.locator("input[type=password]").first
    try:
        pw.wait_for(state="visible", timeout=8000)
        _fill_username(page, user)  # username + password on the same page
    except PWTimeout:
        _fill_username(page, user)  # two-step form: username first
        page.keyboard.press("Enter")
        pw.wait_for(state="visible", timeout=20000)

    pw.fill(pwd)
    pw.press("Enter")
    print("Login submit kiya. OTP/captcha aaye to browser mein khud complete karo (3 min wait)...")
    page.wait_for_url(ASC_RE, timeout=180_000)
    settle(page)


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
