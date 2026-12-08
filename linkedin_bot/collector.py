"""Reads LinkedIn job postings for a list of companies (read-only, logged-in browser)."""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import quote, unquote, urlencode

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PWTimeout

from .browser import check_security, first_text
from .pacing import pause
from .storage import Store, now

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs/search/"
JOB_URL = "https://www.linkedin.com/jobs/view/{}/"
PAGE_SIZE = 25
WORLDWIDE_GEO_ID = "92000000"
CARD_SEL = "li[data-occludable-job-id]"
SKIP_SLUGS = {"setup", "unavailable", "school"}


# ---------------------------------------------------------------- company lookup
def resolve_company(page: Page, name: str, slug: str | None = None) -> dict:
    """Find a company's LinkedIn page and the IDs its job search uses.

    Returns {"slug", "ids", "linkedin_name"}; raises LookupError if not found.
    """
    if not slug:
        page.goto("https://www.linkedin.com/search/results/companies/?keywords=" + quote(name),
                  wait_until="domcontentloaded")
        check_security(page)
        try:
            page.wait_for_selector("main a[href*='/company/']", timeout=15000)
        except PWTimeout:
            raise LookupError(f"No LinkedIn company page found for '{name}'")
        hrefs = page.eval_on_selector_all("main a[href*='/company/']", "els => els.map(e => e.href)")
        for h in hrefs:
            m = re.search(r"/company/([^/?#]+)", h)
            if m and m.group(1) not in SKIP_SLUGS:
                slug = unquote(m.group(1))
                break
        if not slug:
            raise LookupError(f"No LinkedIn company page found for '{name}'")

    page.goto(f"https://www.linkedin.com/company/{slug}/jobs/", wait_until="domcontentloaded")
    check_security(page)
    time.sleep(3)
    html = page.content()
    ids: list[int] = []
    m = re.search(r"f_C=([0-9%2Cc,]+)", html)
    if m:
        ids = [int(x) for x in re.split(r",|%2C", unquote(m.group(1)), flags=re.I) if x.isdigit()]
    if not ids:
        for pat in (r"urn:li:fsd_company:(\d+)", r"urn:li:company:(\d+)", r'"companyId"\s*:\s*(\d+)'):
            m = re.search(pat, html)
            if m:
                ids = [int(m.group(1))]
                break
    if not ids:
        raise LookupError(f"Found linkedin.com/company/{slug} but not its company ID")
    linkedin_name = first_text(page, ["main h1", "h1"]) or slug
    return {"slug": slug, "ids": sorted(set(ids)), "linkedin_name": linkedin_name}


# ---------------------------------------------------------------- search
def build_url(ids: list[int], keyword: str, location: str, posted_within_hours, start: int = 0) -> str:
    params: dict[str, str | int] = {"f_C": ",".join(str(i) for i in ids), "sortBy": "DD"}
    if keyword:
        params["keywords"] = keyword
    if location and location.strip().lower() == "worldwide":
        params["geoId"] = WORLDWIDE_GEO_ID
    elif location:
        params["location"] = location
    if posted_within_hours:
        params["f_TPR"] = f"r{int(float(posted_within_hours) * 3600)}"
    if start:
        params["start"] = start
    return SEARCH_URL + "?" + urlencode(params)


def _card(li: Locator) -> dict:
    job_id = li.get_attribute("data-occludable-job-id") or ""
    title = first_text(li, [
        "a.job-card-list__title--link strong",
        "a.job-card-list__title--link",
        "a.job-card-container__link strong",
        "a.job-card-container__link",
        "a[href*='/jobs/view/']",
    ])
    company = first_text(li, [
        ".artdeco-entity-lockup__subtitle",
        ".job-card-container__primary-description",
        ".job-card-container__company-name",
    ])
    location = first_text(li, [
        ".job-card-container__metadata-wrapper li",
        ".job-card-container__metadata-item",
        ".artdeco-entity-lockup__caption",
    ])
    workplace = ""
    m = re.search(r"\((On-site|Remote|Hybrid)\)", location)
    if m:
        workplace = m.group(1)
        location = location[: m.start()].strip()
    posted = ""
    try:
        t = li.locator("time").first
        if t.count():
            posted = (t.get_attribute("datetime") or "")[:10]
    except Exception:
        pass
    try:
        text = li.inner_text(timeout=1500)
    except Exception:
        text = ""
    return {
        "job_id": job_id,
        "title": title,
        "company": company,
        "location": location,
        "workplace": workplace,
        "posted_date": posted,
        "easy_apply": 1 if re.search(r"\bEasy Apply\b", text) else None,
        "url": JOB_URL.format(job_id),
    }


def read_results_page(page: Page, url: str) -> tuple[list[dict], str]:
    """Open a search page and return (cards, results-count text)."""
    page.goto(url, wait_until="domcontentloaded")
    check_security(page)
    try:
        page.wait_for_selector(f"{CARD_SEL}, .jobs-search-no-results-banner, .jobs-search-results-list__subtitle",
                               timeout=20000)
    except PWTimeout:
        return [], ""
    time.sleep(1.5)
    count_text = first_text(page, [".jobs-search-results-list__subtitle", ".jobs-search-results-list__text"])
    cards = page.locator(CARD_SEL)
    n = cards.count()
    for i in range(n):  # cards render lazily as they scroll into view
        try:
            cards.nth(i).scroll_into_view_if_needed(timeout=2000)
            time.sleep(0.12)
        except Exception:
            pass
    out = [c for c in (_card(cards.nth(i)) for i in range(cards.count())) if c["job_id"]]
    return out, count_text


def collect_company(page: Page, store: Store, company: dict, cfg: dict, stop_flag=lambda: False) -> dict:
    """Walk every search page for one company. Returns {"seen", "new", "note"}."""
    s, pacing = cfg["search"], cfg["pacing"]
    ids = [int(i) for i in company.get("linkedin_ids") or []]
    key = company["name"]
    started = now()
    seen = new = 0
    notes = []
    for location in s.get("locations") or [""]:
        for keyword in s.get("keywords") or [""]:
            prev_ids: set[str] = set()
            for page_no in range(int(s["max_pages_per_search"])):
                if stop_flag():
                    break
                url = build_url(ids, keyword, location, s.get("posted_within_hours"), page_no * PAGE_SIZE)
                cards, count_text = read_results_page(page, url)
                if page_no == 0 and count_text:
                    log.info("  %s%s%s: %s", key, f" / {location}" if location else "",
                             f" / '{keyword}'" if keyword else "", count_text)
                page_ids = {c["job_id"] for c in cards}
                if not cards or page_ids <= prev_ids:
                    break
                prev_ids = page_ids
                page_new = sum(store.upsert_card(key, c, keyword) for c in cards)
                seen += len(cards)
                new += page_new
                log.info("    page %d: %d postings, %d new", page_no + 1, len(cards), page_new)
                if len(cards) < PAGE_SIZE:
                    break
                if page_no == int(s["max_pages_per_search"]) - 1:
                    notes.append(f"stopped at {s['max_pages_per_search']} pages; raise the page limit to get more")
                pause(pacing["between_pages"])
    note = "; ".join(notes)
    store.log_run(key, started, seen, new, note)
    return {"seen": seen, "new": new, "note": note}


# ---------------------------------------------------------------- details
def read_details(page: Page, url: str) -> dict:
    page.goto(url, wait_until="domcontentloaded")
    check_security(page)
    try:
        page.wait_for_selector("h1", timeout=15000)
    except PWTimeout:
        pass
    time.sleep(1.5)
    # expand "See more" on the description if present
    for sel in ("button.jobs-description__footer-button", "button[aria-label*='see more description' i]"):
        try:
            b = page.locator(sel).first
            if b.count() and b.is_visible():
                b.click(timeout=2000)
                break
        except Exception:
            pass
    tertiary = first_text(page, [
        ".job-details-jobs-unified-top-card__tertiary-description-container",
        ".job-details-jobs-unified-top-card__primary-description-container",
        ".jobs-unified-top-card__subtitle-primary-grouping",
    ], full=True)
    posted_text = applicants = ""
    for part in re.split(r"\s*·\s*|\n", tertiary):
        if re.search(r"\bago\b|Reposted", part):
            posted_text = part.strip()
        elif re.search(r"applicant|clicked apply", part, re.I):
            applicants = part.strip()
    insights = first_text(page, [
        ".job-details-fit-level-preferences",
        ".job-details-preferences-and-skills",
        ".job-details-jobs-unified-top-card__job-insight",
    ], full=True)
    description = first_text(page, ["#job-details", ".jobs-description__content", ".jobs-box__html-content"], full=True)
    btn_text = ""
    try:
        btn = page.locator(".jobs-apply-button--top-card, .jobs-s-apply button, button.jobs-apply-button").first
        if btn.count():
            btn_text = ((btn.get_attribute("aria-label") or "") + " " + btn.inner_text(timeout=1500)).lower()
    except Exception:
        pass
    return {
        "description": description,
        "posted_text": posted_text,
        "applicants": applicants,
        "job_insights": re.sub(r"\s*\n\s*", " | ", insights).strip(" |"),
        "easy_apply": (1 if "easy apply" in btn_text else 0) if btn_text else None,
    }
