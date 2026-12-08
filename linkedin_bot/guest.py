"""Guest mode: collect from LinkedIn's public (logged-out) job search in a fresh Chrome with no account.

LinkedIn shows a limited number of results to guests and then asks them to sign in.
When that happens this module raises GuestBlocked: the run stops politely, keeps what it
saved, and the companies it didn't reach go first next time. It does not try to get past it.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlencode

from playwright.sync_api import Browser, BrowserContext, Page, Playwright
from playwright.sync_api import TimeoutError as PWTimeout

from .collector import JOB_URL, PAGE_SIZE, WORLDWIDE_GEO_ID
from .pacing import pause
from .storage import Store, now

log = logging.getLogger(__name__)

GUEST_SEARCH = "https://www.linkedin.com/jobs/search"
LIST_ITEM = "ul.jobs-search__results-list > li"
WALL_SELECTORS = (
    ".contextual-sign-in-modal",
    "section.authwall-join-form",
    "div.authwall-join-form",
    "form.join-form",
)
WALL_TEXT = re.compile(r"sign in to (view|see) more|join now to see|agree & join linkedin", re.I)

EXTRACT_JS = """
els => els.map(li => {
  const q = s => li.querySelector(s);
  const t = s => ((q(s) || {}).textContent || '').trim().replace(/\\s+/g, ' ');
  const urn = (q('[data-entity-urn]') || {getAttribute: () => ''}).getAttribute('data-entity-urn') || '';
  const link = q('a.base-card__full-link, a[href*="/jobs/view/"]');
  const href = link ? link.href : '';
  const id = (urn.match(/jobPosting:(\\d+)/) || [])[1] || (href.match(/-(\\d+)(?:[?/]|$)/) || [])[1] || '';
  const comp = q('h4.base-search-card__subtitle a, .base-search-card__subtitle a');
  const time = q('time');
  return {
    job_id: id,
    title: t('h3.base-search-card__title, .base-search-card__title'),
    company: t('h4.base-search-card__subtitle, .base-search-card__subtitle'),
    company_href: comp ? comp.href : '',
    location: t('.job-search-card__location'),
    posted_date: time ? (time.getAttribute('datetime') || '').slice(0, 10) : '',
  };
})
"""


class GuestBlocked(Exception):
    """LinkedIn asked the guest to sign in (or refused the request)."""


# ---------------------------------------------------------------- browser
def launch_guest(p: Playwright, cfg: dict, headless: bool | None = None) -> tuple[Browser, BrowserContext]:
    """A brand-new Chrome with no profile, cookies or account."""
    b = cfg["browser"]
    headless = b.get("headless", False) if headless is None else headless
    kwargs = {"headless": headless}
    if not headless:
        kwargs["args"] = ["--start-maximized"]
    browser = None
    if b.get("channel"):
        try:
            browser = p.chromium.launch(channel=b["channel"], **kwargs)
        except Exception as e:
            log.warning("Could not start %s (%s); falling back to Playwright Chromium", b["channel"], e)
    browser = browser or p.chromium.launch(**kwargs)
    ctx_kwargs = {"locale": "en-US"}
    if headless:
        ctx_kwargs["viewport"] = {"width": 1400, "height": 900}
    else:
        ctx_kwargs["no_viewport"] = True
    return browser, browser.new_context(**ctx_kwargs)


def _redirected(page: Page) -> str:
    url = page.url.lower()
    if any(s in url for s in ("/authwall", "/login", "/signup", "/checkpoint/", "/uas/")):
        return "LinkedIn redirected to its sign-in page"
    return ""


def _dismiss_popups(page: Page) -> None:
    """Close the optional 'sign in' pop-up LinkedIn shows guests over the results."""
    for sel in ("button.modal__dismiss", ".contextual-sign-in-modal button[aria-label='Dismiss']",
                "button[data-tracking-control-name*='dismiss']"):
        try:
            b = page.locator(sel).first
            if b.count() and b.is_visible():
                b.click(timeout=2000)
                time.sleep(0.8)
        except Exception:
            pass


def _blocked(page: Page) -> str:
    """Reason text if LinkedIn is showing the sign-in wall / refusing, else ''.

    Only call when no more postings are loading: a pop-up over visible results is not a wall.
    """
    reason = _redirected(page)
    if reason:
        return reason
    _dismiss_popups(page)
    for sel in WALL_SELECTORS:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                return "LinkedIn showed its sign-in wall"
        except Exception:
            pass
    try:
        head = page.locator("body").inner_text(timeout=2000)[:3000]
    except Exception:
        head = ""
    if WALL_TEXT.search(head):
        return "LinkedIn asked to sign in to see more"
    if re.search(r"too many requests|request was throttled|error 999", head, re.I):
        return "LinkedIn refused: too many requests"
    return ""


# ---------------------------------------------------------------- search
def guest_url(company: dict, keyword: str, location: str, posted_within_hours) -> str:
    ids = [int(i) for i in company.get("linkedin_ids") or []]
    params: dict[str, str | int] = {"sortBy": "DD", "position": 1, "pageNum": 0}
    kw = keyword
    if ids:
        params["f_C"] = ",".join(map(str, ids))
    else:  # no company ID: search by name, keep only that company's cards
        kw = f'{keyword} "{company["name"]}"'.strip()
    params["keywords"] = kw
    if location and location.strip().lower() == "worldwide":
        params["geoId"] = WORLDWIDE_GEO_ID
    elif location:
        params["location"] = location
    if posted_within_hours:
        params["f_TPR"] = f"r{int(float(posted_within_hours) * 3600)}"
    return GUEST_SEARCH + "?" + urlencode(params)


def _belongs(company: dict, card: dict) -> bool:
    if company.get("linkedin_ids"):
        return True  # LinkedIn's company filter already did it
    slug = (company.get("linkedin_slug") or "").lower()
    if slug and card.get("company_href"):
        return f"/company/{slug}" in card["company_href"].lower()
    name = re.sub(r"[^a-z0-9 ]", "", company["name"].lower())
    have = re.sub(r"[^a-z0-9 ]", "", (card.get("company") or "").lower())
    return bool(name) and name in have


def _cards(page: Page) -> list[dict]:
    try:
        return page.eval_on_selector_all(LIST_ITEM, EXTRACT_JS)
    except Exception:
        return []


def _no_results(page: Page) -> bool:
    for sel in (".no-results", "section.no-results", "h1.core-section-container__main-title"):
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible() and re.search(r"no matching|couldn.t find|no results",
                                                          el.inner_text(timeout=1000), re.I):
                return True
        except Exception:
            pass
    return False


def _viewed_all(page: Page) -> bool:
    try:
        el = page.locator(".see-more-jobs__viewed-all").first
        return el.count() > 0 and el.is_visible()
    except Exception:
        return False


def collect_company_guest(page: Page, store: Store, company: dict, cfg: dict) -> dict:
    s, pacing = cfg["search"], cfg["pacing"]
    key = company["name"]
    max_cards = int(s["max_pages_per_search"]) * PAGE_SIZE
    started = now()
    seen = new = 0
    notes: list[str] = []
    try:
        for location in s.get("locations") or [""]:
            for keyword in s.get("keywords") or [""]:
                page.goto(guest_url(company, keyword, location, s.get("posted_within_hours")),
                          wait_until="domcontentloaded")
                time.sleep(2)
                reason = _redirected(page)
                if reason:
                    raise GuestBlocked(reason)
                _dismiss_popups(page)
                try:
                    page.wait_for_selector(LIST_ITEM, timeout=15000)
                except PWTimeout:
                    reason = _blocked(page)
                    if reason:
                        raise GuestBlocked(reason)
                    if not _no_results(page):
                        log.info("    no postings found (or the page layout changed)")
                    continue

                done: set[str] = set()
                stalls = 0
                while True:
                    cards = _cards(page)
                    fresh = [c for c in cards if c.get("job_id") and c["job_id"] not in done]
                    for c in fresh:
                        done.add(c["job_id"])
                        if not _belongs(company, c):
                            continue
                        c["url"] = JOB_URL.format(c["job_id"])
                        c["easy_apply"] = None
                        seen += 1
                        new += store.upsert_card(key, c, keyword)
                    if fresh:
                        log.info("    %d postings so far, %d new", seen, new)
                        stalls = 0
                    else:
                        stalls += 1
                    if _viewed_all(page) or len(done) >= max_cards:
                        if len(done) >= max_cards:
                            notes.append(f"stopped at {max_cards} postings; raise pages per search to get more")
                        break
                    if stalls >= 3:
                        reason = _blocked(page)
                        if reason:
                            raise GuestBlocked(reason)
                        break  # nothing more loads
                    # load more, the way a visitor would: scroll down, then "See more jobs" if offered
                    page.mouse.wheel(0, 6000)
                    pause(pacing["between_pages"])
                    _dismiss_popups(page)
                    try:
                        more = page.locator("button.infinite-scroller__show-more-button").first
                        if more.count() and more.is_visible() and more.is_enabled():
                            more.click(timeout=3000)
                            pause([1.5, 3])
                    except Exception:
                        pass
                    reason = _redirected(page)
                    if reason:
                        raise GuestBlocked(reason)
    except GuestBlocked as e:
        store.log_run(key, started, seen, new, f"blocked: {e}; continues next run")
        raise
    note = "; ".join(notes)
    store.log_run(key, started, seen, new, note)
    return {"seen": seen, "new": new, "note": note}


# ---------------------------------------------------------------- details
def read_details_guest(page: Page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded")
    time.sleep(1.5)
    reason = _redirected(page)
    if reason:
        raise GuestBlocked(reason)
    _dismiss_popups(page)
    try:
        page.wait_for_selector(".show-more-less-html__markup, .description__text", timeout=10000)
    except PWTimeout:
        reason = _blocked(page)
        if reason:
            raise GuestBlocked(reason)

    def text(sel: str) -> str:
        try:
            el = page.locator(sel).first
            return el.inner_text(timeout=2000).strip() if el.count() else ""
        except Exception:
            return ""

    criteria = []
    try:
        for li in page.locator("li.description__job-criteria-item").all():
            h = li.locator("h3").first.inner_text(timeout=1000).strip()
            v = li.locator("span").first.inner_text(timeout=1000).strip()
            if h and v:
                criteria.append(f"{h}: {v}")
    except Exception:
        pass
    salary = text(".salary, .compensation__salary")
    return {
        "description": text(".show-more-less-html__markup") or text(".description__text"),
        "posted_text": text(".posted-time-ago__text"),
        "applicants": text(".num-applicants__caption"),
        "job_insights": " | ".join(([salary] if salary else []) + criteria),
        "easy_apply": None,
    }
