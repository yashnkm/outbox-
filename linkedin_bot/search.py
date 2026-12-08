"""Builds LinkedIn job-search URLs and reads job cards / job pages."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import urlencode

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PWTimeout

from .browser import check_security, first_text, first_visible

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs/search/"
JOB_URL = "https://www.linkedin.com/jobs/view/{}/"
PAGE_SIZE = 25

CARD_SEL = "li[data-occludable-job-id]"
APPLY_BUTTON_SELECTORS = [
    ".jobs-apply-button--top-card button",
    ".jobs-s-apply button.jobs-apply-button",
    "button.jobs-apply-button",
    "a.jobs-apply-button",
    "button[aria-label*='Easy Apply']",
    "button[aria-label^='Apply to']",
]


@dataclass
class SearchSpec:
    keyword: str
    location: str
    company: dict | None


def iter_specs(cfg: dict):
    s = cfg["search"]
    companies = cfg.get("companies") or [None]
    for keyword in s["keywords"]:
        for location in s.get("locations") or [""]:
            for company in companies:
                yield SearchSpec(keyword, location or "", company)


def build_url(spec: SearchSpec, s: dict, start: int = 0) -> str:
    keywords = spec.keyword
    params: dict[str, str | int] = {"location": spec.location, "sortBy": "DD"}
    if spec.company:
        if spec.company.get("linkedin_id"):
            params["f_C"] = str(spec.company["linkedin_id"])
        else:
            keywords = f'{spec.keyword} "{spec.company["name"]}"'
    params["keywords"] = keywords
    if s.get("posted_within_hours"):
        params["f_TPR"] = f"r{int(float(s['posted_within_hours']) * 3600)}"
    if s.get("easy_apply_only"):
        params["f_AL"] = "true"
    if s.get("experience_levels"):
        params["f_E"] = ",".join(str(x) for x in s["experience_levels"])
    if s.get("workplace_types"):
        params["f_WT"] = ",".join(str(x) for x in s["workplace_types"])
    if start:
        params["start"] = start
    return SEARCH_URL + "?" + urlencode(params)


def _card_info(li: Locator) -> dict:
    job_id = li.get_attribute("data-occludable-job-id") or ""
    title = first_text(li, [
        "a.job-card-list__title--link strong",
        "a.job-card-list__title--link",
        "a.job-card-list__title",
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
    try:
        footer = li.inner_text(timeout=1500)
    except Exception:
        footer = ""
    already = bool(re.search(r"^\s*Applied\b", footer, re.M))
    return {
        "job_id": job_id,
        "title": title,
        "company": company,
        "location": location,
        "url": JOB_URL.format(job_id),
        "card_applied": already,
    }


def collect_cards(page: Page, url: str) -> list[dict]:
    page.goto(url, wait_until="domcontentloaded")
    check_security(page)
    try:
        page.wait_for_selector(CARD_SEL, timeout=15000)
    except PWTimeout:
        return []  # no results (or the layout changed — see README troubleshooting)
    cards = page.locator(CARD_SEL)
    # Cards are lazy-rendered: scroll each into view so its content loads.
    for i in range(cards.count()):
        try:
            cards.nth(i).scroll_into_view_if_needed(timeout=2000)
            time.sleep(0.15)
        except Exception:
            pass
    out = []
    for i in range(cards.count()):
        info = _card_info(cards.nth(i))
        if info["job_id"]:
            out.append(info)
    return out


def open_job(page: Page, job: dict) -> dict:
    """Open the job page and add title/company/description/apply_type to `job`.

    Returns the dict with an extra "_apply_button" Locator when Easy Apply is available.
    """
    page.goto(job["url"], wait_until="domcontentloaded")
    check_security(page)
    try:
        page.wait_for_selector("h1", timeout=15000)
    except PWTimeout:
        pass
    job["title"] = first_text(page, [
        ".job-details-jobs-unified-top-card__job-title h1",
        "h1.t-24",
        "h1",
    ]) or job.get("title", "")
    job["company"] = first_text(page, [
        ".job-details-jobs-unified-top-card__company-name a",
        ".job-details-jobs-unified-top-card__company-name",
        ".jobs-unified-top-card__company-name",
    ]) or job.get("company", "")
    job["description"] = first_text(page, [
        "#job-details",
        ".jobs-description__content",
        ".jobs-box__html-content",
    ], full=True)

    btn = first_visible(page, APPLY_BUTTON_SELECTORS, timeout_ms=8000)
    body = ""
    try:
        body = page.locator("main").first.inner_text(timeout=3000)
    except Exception:
        pass

    if btn is None:
        if re.search(r"No longer accepting applications", body, re.I):
            job["apply_type"] = "closed"
        elif re.search(r"^\s*Applied\b|Application submitted", body, re.I | re.M):
            job["apply_type"] = "already_applied"
        else:
            job["apply_type"] = "unknown"
        return job

    label = ((btn.get_attribute("aria-label") or "") + " " + (btn.inner_text() or "")).lower()
    if "easy apply" in label:
        job["apply_type"] = "easy_apply"
        job["_apply_button"] = btn
    else:
        job["apply_type"] = "external"
    return job
