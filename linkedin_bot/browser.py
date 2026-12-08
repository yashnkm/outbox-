from __future__ import annotations

import logging
import time

from playwright.sync_api import BrowserContext, Locator, Page, Playwright

from .config import ROOT

log = logging.getLogger(__name__)


class SecurityCheckpoint(Exception):
    """LinkedIn showed a CAPTCHA / verification page. The run stops; a human must resolve it."""


class NotLoggedIn(Exception):
    pass


def launch(p: Playwright, cfg: dict, headless: bool | None = None) -> BrowserContext:
    b = cfg["browser"]
    headless = b.get("headless", False) if headless is None else headless
    kwargs = dict(user_data_dir=str(ROOT / b["user_data_dir"]), headless=headless, locale="en-US")
    if headless:
        kwargs["viewport"] = {"width": 1400, "height": 900}
    else:
        kwargs["no_viewport"] = True
        kwargs["args"] = ["--start-maximized"]
    channel = b.get("channel")
    if channel:
        try:
            return p.chromium.launch_persistent_context(channel=channel, **kwargs)
        except Exception as e:
            log.warning("Could not start %s (%s); falling back to Playwright Chromium", channel, e)
    return p.chromium.launch_persistent_context(**kwargs)


def has_session(ctx: BrowserContext) -> bool:
    """LinkedIn's login cookie is li_at."""
    try:
        return any(c["name"] == "li_at" for c in ctx.cookies("https://www.linkedin.com"))
    except Exception:
        return False


def check_security(page: Page) -> None:
    url = page.url.lower()
    if "/checkpoint/" in url or "/challenge" in url or "captcha" in url:
        raise SecurityCheckpoint(f"LinkedIn security check at {page.url}")


def ensure_logged_in(page: Page) -> None:
    if not has_session(page.context):
        raise NotLoggedIn("Not logged in to LinkedIn. Use 'Log in to LinkedIn' first.")
    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    time.sleep(2)
    check_security(page)
    url = page.url.lower()
    if any(s in url for s in ("/login", "/authwall", "/signup", "/uas/")):
        raise NotLoggedIn("LinkedIn session expired. Use 'Log in to LinkedIn' again.")


def first_visible(scope: Page | Locator, selectors: list[str], timeout_ms: int = 0) -> Locator | None:
    deadline = time.time() + timeout_ms / 1000
    while True:
        for sel in selectors:
            loc = scope.locator(sel)
            try:
                n = min(loc.count(), 10)
            except Exception:
                n = 0
            for i in range(n):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        if time.time() >= deadline:
            return None
        time.sleep(0.25)


def first_text(scope: Page | Locator, selectors: list[str], full: bool = False) -> str:
    for sel in selectors:
        loc = scope.locator(sel).first
        try:
            if loc.count() == 0:
                continue
            text = loc.inner_text(timeout=1500).strip()
        except Exception:
            continue
        if text:
            return text if full else text.splitlines()[0].strip()
    return ""
