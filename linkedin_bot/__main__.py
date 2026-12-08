"""
python -m linkedin_bot ui              open the control panel (http://127.0.0.1:8765)
python -m linkedin_bot init            create config/config.yaml and config/answers.yaml
python -m linkedin_bot login           open a browser, log in to LinkedIn once (session is saved)
python -m linkedin_bot run [--dry-run] search, filter and Easy Apply
python -m linkedin_bot export          write data/jobs.csv and data/unanswered.csv
python -m linkedin_bot stats           counts per status
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import re
import sys
import time

from .answers import AnswerBank, norm
from .browser import NotLoggedIn, SecurityCheckpoint, ensure_logged_in, launch
from .config import DATA_DIR, LOG_DIR, ConfigError, init_config_files, load_answers, load_config
from .easy_apply import EasyApplier
from .pacing import pause
from .search import build_url, collect_cards, iter_specs, open_job, PAGE_SIZE
from .storage import Store

log = logging.getLogger("linkedin_bot")


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    fh = logging.FileHandler(LOG_DIR / f"run-{dt.date.today():%Y%m%d}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [fh, sh]


# ---------------------------------------------------------------- filters
def _word_match(patterns: list[str], text: str) -> bool:
    t = norm(text)
    return any(re.search(rf"(?<![a-z0-9]){re.escape(norm(p))}(?![a-z0-9])", t) for p in patterns)


def company_ok(company_spec: dict | None, company_text: str) -> bool:
    if not company_spec:
        return True
    if not company_text:
        return True  # unknown on the card; re-checked on the job page
    return _word_match(company_spec.get("match") or [company_spec["name"]], company_text)


def title_reason(cfg: dict, title: str) -> str | None:
    f = cfg["filters"]
    if f.get("title_include_any") and not _word_match(f["title_include_any"], title):
        return "title lacks required words"
    if f.get("title_exclude") and _word_match(f["title_exclude"], title):
        return "title excluded"
    return None


def description_reason(cfg: dict, desc: str) -> str | None:
    for word in cfg["filters"].get("description_exclude") or []:
        if norm(word) in norm(desc):
            return f"description contains '{word}'"
    return None


# ---------------------------------------------------------------- commands
def cmd_init(_args) -> None:
    created = init_config_files()
    print("Created:\n  " + "\n  ".join(created) if created else "Config files already exist.")
    print("Next: edit config/config.yaml and config/answers.yaml, put your resume in resume/, "
          "then run:  python -m linkedin_bot login")


def cmd_login(_args) -> None:
    from playwright.sync_api import sync_playwright

    cfg = load_config()
    with sync_playwright() as p:
        ctx = launch(p, cfg, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.linkedin.com/login")
        print("Log in to LinkedIn in the browser window (finish any verification).")
        print("Waiting up to 5 minutes for your feed to load...")
        deadline = time.time() + 300
        while time.time() < deadline:
            if "/feed" in page.url:
                print("Logged in. Session saved; the browser will close by itself.")
                time.sleep(2)
                break
            time.sleep(1)
        else:
            print("Timed out waiting for login.")
        ctx.close()


def cmd_run(args) -> int:
    from playwright.sync_api import sync_playwright

    cfg = load_config()
    if args.dry_run:
        cfg["apply"]["dry_run"] = True
    if args.max is not None:
        cfg["limits"]["max_applications_per_run"] = args.max
    bank = AnswerBank(load_answers())
    store = Store(DATA_DIR / "jobs.db")
    limits = cfg["limits"]
    s = cfg["search"]

    already_today = store.applied_today()
    budget = min(limits["max_applications_per_run"], limits["max_applications_per_day"] - already_today)
    if budget <= 0:
        log.info("Daily limit reached (%d applied today). Nothing to do.", already_today)
        return 0
    log.info("Run started%s. Will submit at most %d applications.",
             " (DRY RUN)" if cfg["apply"]["dry_run"] else "", budget)

    counts: dict[str, int] = {}

    def record(job: dict, status: str, reason: str = "") -> None:
        store.save(job, status, reason)
        counts[status] = counts.get(status, 0) + 1
        log.info("  [%s] %s — %s%s", status, job.get("title", "?"), job.get("company", "?"),
                 f" ({reason})" if reason else "")

    with sync_playwright() as p:
        ctx = launch(p, cfg, headless=True if args.headless else None)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        applier = EasyApplier(page, bank, cfg)
        try:
            ensure_logged_in(page)
            for spec in iter_specs(cfg):
                if counts.get("applied", 0) + counts.get("dry_run", 0) >= budget:
                    break
                label = f"'{spec.keyword}' in '{spec.location or 'anywhere'}'" + (
                    f" @ {spec.company['name']}" if spec.company else "")
                log.info("Search %s", label)
                for page_no in range(int(s["max_pages_per_search"])):
                    cards = collect_cards(page, build_url(spec, s, page_no * PAGE_SIZE))
                    log.info(" page %d: %d jobs", page_no + 1, len(cards))
                    for job in cards:
                        if counts.get("applied", 0) + counts.get("dry_run", 0) >= budget:
                            break
                        if store.is_final(job["job_id"]):
                            continue
                        if not company_ok(spec.company, job["company"]):
                            continue  # another company matched the keyword search; not stored
                        if job["card_applied"]:
                            record(job, "already_applied")
                            continue
                        reason = title_reason(cfg, job["title"])
                        if reason:
                            record(job, "skipped_filter", reason)
                            continue

                        job = open_job(page, job)
                        if not company_ok(spec.company, job["company"]):
                            continue
                        reason = title_reason(cfg, job["title"]) or description_reason(cfg, job.get("description", ""))
                        if reason:
                            record(job, "skipped_filter", reason)
                            continue
                        kind = job["apply_type"]
                        if kind in ("external", "closed", "already_applied"):
                            record(job, kind)
                            continue
                        if kind != "easy_apply":
                            record(job, "error", "no apply button found")
                            continue

                        result = applier.apply(job.pop("_apply_button"))
                        for u in result.unknown:
                            store.record_unknown(u["question"], u.get("options"), job["job_id"])
                        record(job, result.status, result.reason)
                        if result.status in ("applied", "dry_run"):
                            pause(limits["delay_between_applications_sec"])
                        else:
                            pause(limits["delay_between_actions_sec"])
                    if len(cards) < PAGE_SIZE:
                        break
                    pause(limits["delay_between_searches_sec"])
                pause(limits["delay_between_searches_sec"])
        except SecurityCheckpoint as e:
            log.error("%s — stopping. Open LinkedIn yourself, complete the check, and run again later.", e)
            return 2
        except NotLoggedIn as e:
            log.error(str(e))
            return 3
        finally:
            ctx.close()
            files = store.export(DATA_DIR)
            log.info("Run finished: %s", counts or "no new jobs")
            log.info("Exported %s", ", ".join(str(f) for f in files))
    return 0


def cmd_export(_args) -> None:
    for f in Store(DATA_DIR / "jobs.db").export(DATA_DIR):
        print(f)


def cmd_stats(_args) -> None:
    store = Store(DATA_DIR / "jobs.db")
    for status, n in sorted(store.summary().items()):
        print(f"{status:16} {n}")
    print(f"{'applied today':16} {store.applied_today()}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="linkedin_bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("login")
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true", help="fill forms but never submit")
    r.add_argument("--max", type=int, help="max applications this run")
    r.add_argument("--headless", action="store_true", help="hide the browser window")
    sub.add_parser("export")
    sub.add_parser("stats")
    u = sub.add_parser("ui", help="open the control panel in your browser")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "ui":
        from .config import init_config_files
        from .ui.server import serve
        init_config_files()
        serve(args.port, open_browser=not args.no_browser)
        return 0

    setup_logging()
    try:
        return {"init": cmd_init, "login": cmd_login, "run": cmd_run,
                "export": cmd_export, "stats": cmd_stats}[args.cmd](args) or 0
    except ConfigError as e:
        log.error(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
