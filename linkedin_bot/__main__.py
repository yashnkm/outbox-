"""
python -m linkedin_bot ui                         open the control panel (http://127.0.0.1:8765)
python -m linkedin_bot login                      log in to LinkedIn once (session is saved)
python -m linkedin_bot resolve                    find each company's LinkedIn page and ID
python -m linkedin_bot collect [--company NAME]   collect postings
python -m linkedin_bot export                     write data/postings.csv
python -m linkedin_bot stats                      postings per company
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
import time

from .browser import NotLoggedIn, SecurityCheckpoint, ensure_logged_in, has_session, launch
from .config import (DATA_DIR, DB_PATH, LOG_DIR, ConfigError, init_config_files, load_config,
                     save_company_resolution)
from .pacing import pause
from .storage import Store

log = logging.getLogger("linkedin_bot")


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    fh = logging.FileHandler(LOG_DIR / f"collect-{dt.date.today():%Y%m%d}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [fh, sh]


def _pick(cfg: dict, names: list[str] | None) -> list[dict]:
    if not names:
        return cfg["companies"]
    wanted = {n.lower() for n in names}
    picked = [c for c in cfg["companies"] if c["name"].lower() in wanted]
    if not picked:
        raise ConfigError(f"No company named {', '.join(names)} in config/config.yaml")
    return picked


def _resolve(page, c: dict) -> bool:
    from .collector import resolve_company

    try:
        r = resolve_company(page, c["name"], c.get("linkedin_slug"))
    except LookupError as e:
        log.warning("  %s", e)
        return False
    save_company_resolution(c["name"], r["slug"], r["ids"], r["linkedin_name"])
    c.update(linkedin_slug=r["slug"], linkedin_ids=r["ids"], linkedin_name=r["linkedin_name"])
    log.info("  %s -> %s (linkedin.com/company/%s, ID %s)", c["name"], r["linkedin_name"], r["slug"],
             ",".join(map(str, r["ids"])))
    return True


# ---------------------------------------------------------------- commands
def cmd_init(_args) -> None:
    created = init_config_files()
    print("Created " + ", ".join(created) if created else "config/config.yaml already exists.")


def cmd_login(_args) -> int:
    from playwright.sync_api import sync_playwright

    cfg = load_config()
    with sync_playwright() as p:
        ctx = launch(p, cfg, headless=False)
        try:
            if has_session(ctx):
                log.info("Already logged in. Nothing to do.")
                return 0
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://www.linkedin.com/login")
            log.info("Log in to LinkedIn in the browser window (finish any verification). Waiting up to 10 minutes...")
            deadline = time.time() + 600
            while time.time() < deadline:
                if has_session(ctx):
                    log.info("Logged in. Session saved; the browser will close by itself.")
                    time.sleep(3)
                    return 0
                time.sleep(1)
            log.error("Timed out waiting for login.")
            return 1
        except Exception as e:  # window closed by hand
            if "closed" in str(e).lower():
                log.error("The browser window was closed before login finished.")
                return 1
            raise
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def cmd_resolve(args) -> int:
    from playwright.sync_api import sync_playwright

    cfg = load_config()
    companies = _pick(cfg, args.company)
    with sync_playwright() as p:
        ctx = launch(p, cfg)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            ensure_logged_in(page)
            for c in companies:
                if c.get("linkedin_ids") and not args.force:
                    continue
                if args.force:
                    c.pop("linkedin_slug", None)
                _resolve(page, c)
                pause(cfg["pacing"]["between_pages"])
        except (SecurityCheckpoint, NotLoggedIn) as e:
            log.error(str(e))
            return 2
        finally:
            ctx.close()
    return 0


def cmd_collect(args) -> int:
    cfg = load_config()
    if args.all_time:
        cfg["search"]["posted_within_hours"] = None
    if args.guest:
        cfg["collect_as"] = "guest"
    if cfg["collect_as"] == "guest":
        return _collect_guest(cfg, args)
    return _collect_login(cfg, args)


def _finish(store: Store, totals: dict) -> None:
    today = dt.date.today().isoformat()
    all_csv = store.export_csv(DATA_DIR / "postings.csv")
    new_csv = store.export_csv(DATA_DIR / f"new-{today}.csv", "WHERE first_seen LIKE ?", (today + "%",))
    store.close()
    log.info("Finished: %d postings seen, %d new. Files: %s, %s", totals["seen"], totals["new"], all_csv, new_csv)


def _collect_guest(cfg: dict, args) -> int:
    from playwright.sync_api import sync_playwright

    from .guest import GuestBlocked, collect_company_guest, launch_guest, read_details_guest

    companies = _pick(cfg, args.company)
    store = Store(DB_PATH)
    # Companies that were cut off (or never collected) go first, then the least recently collected.
    runs = store.last_runs()

    def order(c):
        r = runs.get(c["name"])
        if not r:
            return (0, "")
        return (0 if (r.get("note") or "").startswith("blocked") else 1, r.get("started") or "")

    companies = sorted(companies, key=order)
    totals = {"seen": 0, "new": 0}
    hours = cfg["search"].get("posted_within_hours")
    log.info("Guest mode (no login). Collecting %d compan%s, %s.", len(companies),
             "y" if len(companies) == 1 else "ies",
             f"posted in the last {hours} hours" if hours else "all current postings")
    code = 0
    with sync_playwright() as p:
        browser, ctx = launch_guest(p, cfg, headless=True if args.headless else None)
        page = ctx.new_page()
        done = 0
        try:
            for i, c in enumerate(companies):
                log.info("%s", c["name"])
                r = collect_company_guest(page, store, c, cfg)
                done += 1
                totals["seen"] += r["seen"]
                totals["new"] += r["new"]
                log.info("  done: %d postings seen, %d new%s", r["seen"], r["new"],
                         f" ({r['note']})" if r["note"] else "")
                if i < len(companies) - 1:
                    pause(cfg["pacing"]["between_companies"])
            if cfg["details"]["fetch"] or args.details:
                todo = store.needs_details(int(cfg["details"]["max_per_run"]))
                if todo:
                    log.info("Reading details for %d postings", len(todo))
                for row in todo:
                    store.save_details(row["job_id"], read_details_guest(page, row["url"]))
                    log.info("  details: %s — %s", row["title"], row["company_key"])
                    pause(cfg["pacing"]["between_details"])
        except GuestBlocked as e:
            log.warning("%s. Stopping politely; everything found so far is saved.", e)
            left = [c["name"] for c in companies[done:]]  # companies[done] was cut off part-way
            if left:
                log.warning("Not finished this time (goes first next run): %s", ", ".join(left))
            code = 4
        finally:
            try:
                ctx.close()
                browser.close()
            except Exception:
                pass
            _finish(store, totals)
    return code


def _collect_login(cfg: dict, args) -> int:
    from playwright.sync_api import sync_playwright

    from .collector import collect_company, read_details

    companies = _pick(cfg, args.company)
    store = Store(DB_PATH)
    totals = {"seen": 0, "new": 0}
    hours = cfg["search"].get("posted_within_hours")
    log.info("Collecting %d compan%s, %s.", len(companies), "y" if len(companies) == 1 else "ies",
             f"posted in the last {hours} hours" if hours else "all current postings")
    code = 0
    with sync_playwright() as p:
        ctx = launch(p, cfg, headless=True if args.headless else None)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            ensure_logged_in(page)
            for i, c in enumerate(companies):
                log.info("%s", c["name"])
                if not c.get("linkedin_ids") and not _resolve(page, c):
                    log.warning("  skipped: set its LinkedIn page in Settings")
                    continue
                r = collect_company(page, store, c, cfg)
                totals["seen"] += r["seen"]
                totals["new"] += r["new"]
                log.info("  done: %d postings seen, %d new%s", r["seen"], r["new"],
                         f" ({r['note']})" if r["note"] else "")
                if i < len(companies) - 1:
                    pause(cfg["pacing"]["between_companies"])

            if cfg["details"]["fetch"] or args.details:
                todo = store.needs_details(int(cfg["details"]["max_per_run"]))
                if todo:
                    log.info("Reading details for %d postings", len(todo))
                for row in todo:
                    try:
                        store.save_details(row["job_id"], read_details(page, row["url"]))
                        log.info("  details: %s — %s", row["title"], row["company_key"])
                    except SecurityCheckpoint:
                        raise
                    except Exception as e:
                        log.warning("  details failed for %s: %s", row["url"], e)
                    pause(cfg["pacing"]["between_details"])
        except SecurityCheckpoint as e:
            log.error("%s. Stopping. Open LinkedIn yourself, complete the check, and try again later.", e)
            code = 2
        except NotLoggedIn as e:
            log.error(str(e))
            code = 3
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            _finish(store, totals)
    return code


def cmd_export(_args) -> None:
    store = Store(DB_PATH)
    print(store.export_csv(DATA_DIR / "postings.csv"))
    store.close()


def cmd_stats(_args) -> None:
    store = Store(DB_PATH)
    for r in sorted(store.company_summary(), key=lambda r: r["company_key"]):
        print(f"{r['company_key']:28} {r['total']:6} total  {r['new_today']:5} new today")
    store.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="linkedin_bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("ui", help="open the control panel")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")
    sub.add_parser("init")
    sub.add_parser("login")
    r = sub.add_parser("resolve", help="find companies' LinkedIn pages and IDs")
    r.add_argument("--company", action="append", help="only this company (repeatable)")
    r.add_argument("--force", action="store_true", help="look up again even if already set")
    c = sub.add_parser("collect", help="collect postings")
    c.add_argument("--company", action="append", help="only this company (repeatable)")
    c.add_argument("--all-time", action="store_true", help="ignore 'posted within' for this run")
    c.add_argument("--details", action="store_true", help="also read descriptions of new postings")
    c.add_argument("--headless", action="store_true", help="hide the browser window")
    c.add_argument("--guest", action="store_true", help="no login: use LinkedIn's public pages")
    sub.add_parser("export")
    sub.add_parser("stats")
    args = ap.parse_args(argv)

    if args.cmd == "ui":
        from .ui.server import serve

        init_config_files()
        serve(args.port, open_browser=not args.no_browser)
        return 0

    setup_logging()
    try:
        return {"init": cmd_init, "login": cmd_login, "resolve": cmd_resolve, "collect": cmd_collect,
                "export": cmd_export, "stats": cmd_stats}[args.cmd](args) or 0
    except ConfigError as e:
        log.error(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
