"""Local control panel: python -m linkedin_bot ui  ->  http://127.0.0.1:8765"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_file, send_from_directory

from ..config import (CONFIG_PATH, DATA_DIR, DB_PATH, LOG_DIR, ROOT, ConfigError, load_config,
                      load_config_rt, save_config_rt)
from ..storage import Store

STATIC = Path(__file__).parent / "static"
app = Flask(__name__, static_folder=None)


def _bad(msg: str, code: int = 400):
    return jsonify({"error": msg}), code


def _plain(node):
    return json.loads(json.dumps(node, default=str))


# ------------------------------------------------------------------ child process
class Runner:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.kind = ""
        self.label = ""
        self.started = ""
        self.log_path: Path | None = None
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, kind: str, extra: list[str], label: str) -> None:
        with self._lock:
            if self.running():
                raise RuntimeError(f"Wait for the current task ({self.label}) to finish, or stop it.")
            LOG_DIR.mkdir(exist_ok=True)
            self.log_path = LOG_DIR / f"ui-{kind}-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
            out = self.log_path.open("w", encoding="utf-8")
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            self.proc = subprocess.Popen(
                [sys.executable, "-u", "-m", "linkedin_bot", kind, *extra],
                cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env=env, creationflags=flags,
            )
            self.kind, self.label = kind, label
            self.started = dt.datetime.now().isoformat(timespec="seconds")

    def stop(self) -> None:
        if not self.running():
            return
        if os.name == "nt":  # whole tree, including the Chrome it launched
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
        else:
            self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def latest_log(self) -> Path | None:
        if self.log_path and self.log_path.exists():
            return self.log_path
        logs = sorted(LOG_DIR.glob("ui-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        return logs[0] if logs else None


RUNNER = Runner()


def _logged_in() -> bool:
    """Look for LinkedIn's li_at cookie in the bot's Chrome profile (names are not encrypted)."""
    profile = ROOT / ".browser_profile"
    for rel in ("Default/Network/Cookies", "Default/Cookies"):
        src = profile / rel
        if not src.exists():
            continue
        try:
            with tempfile.TemporaryDirectory() as td:
                dst = Path(td) / "c.db"
                shutil.copyfile(src, dst)
                con = sqlite3.connect(dst)
                # Chrome time = microseconds since 1601-01-01
                now_chrome = int((time.time() + 11644473600) * 1_000_000)
                row = con.execute(
                    "SELECT 1 FROM cookies WHERE host_key LIKE '%linkedin.com' AND name='li_at' "
                    "AND (expires_utc = 0 OR expires_utc > ?)", (now_chrome,)).fetchone()
                con.close()
                return row is not None
        except Exception:
            return False
    return False


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    return send_from_directory(STATIC, name)


# ------------------------------------------------------------------ status
@app.get("/api/status")
def status():
    try:
        cfg = load_config()
        companies, cfg_error = cfg["companies"], ""
        search, headless = cfg["search"], bool(cfg["browser"].get("headless"))
        collect_as = cfg["collect_as"]
    except ConfigError as e:
        companies, cfg_error, search, headless, collect_as = [], str(e), {}, False, "login"
    store = Store(DB_PATH)
    try:
        summary = {r["company_key"]: r for r in store.company_summary()}
        runs = store.last_runs()
        total = store.db.execute("SELECT COUNT(*) FROM postings").fetchone()[0]
    finally:
        store.close()
    rows = []
    for c in companies:
        s = summary.get(c["name"], {})
        r = runs.get(c["name"], {})
        rows.append({
            "name": c["name"],
            "linkedin_name": c.get("linkedin_name", ""),
            "linkedin_slug": c.get("linkedin_slug", ""),
            "linkedin_ids": c.get("linkedin_ids") or [],
            "total": s.get("total", 0),
            "new_today": s.get("new_today", 0),
            "last_run": r.get("started", ""),
            "last_run_seen": r.get("seen"),
            "last_run_new": r.get("new"),
            "note": r.get("note", ""),
        })
    proc = RUNNER.proc
    return jsonify({
        "running": RUNNER.running(),
        "kind": RUNNER.kind,
        "label": RUNNER.label,
        "started": RUNNER.started,
        "exit_code": None if proc is None or proc.poll() is None else proc.returncode,
        "logged_in": _logged_in(),
        "config_error": cfg_error,
        "companies": rows,
        "total": total,
        "new_today": sum(r["new_today"] for r in rows),
        "search": search,
        "headless": headless,
        "collect_as": collect_as,
    })


# ------------------------------------------------------------------ actions
@app.post("/api/collect")
def collect():
    d = request.get_json(silent=True) or {}
    extra, label = [], "collecting all companies"
    if d.get("company"):
        extra += ["--company", d["company"]]
        label = f"collecting {d['company']}"
    if d.get("all_time"):
        extra.append("--all-time")
    if d.get("details"):
        extra.append("--details")
    try:
        RUNNER.start("collect", extra, label)
    except RuntimeError as e:
        return _bad(str(e), 409)
    return jsonify({"ok": True})


@app.post("/api/resolve")
def resolve():
    d = request.get_json(silent=True) or {}
    extra, label = [], "finding company pages"
    if d.get("company"):
        extra += ["--company", d["company"], "--force"]
        label = f"finding {d['company']} on LinkedIn"
    try:
        RUNNER.start("resolve", extra, label)
    except RuntimeError as e:
        return _bad(str(e), 409)
    return jsonify({"ok": True})


@app.post("/api/login")
def login():
    try:
        RUNNER.start("login", [], "logging in")
    except RuntimeError as e:
        return _bad(str(e), 409)
    return jsonify({"ok": True})


@app.post("/api/stop")
def stop():
    RUNNER.stop()
    return jsonify({"ok": True})


@app.get("/api/log")
def log_tail():
    path = RUNNER.latest_log()
    if path is None:
        return jsonify({"text": "", "offset": 0, "name": ""})
    offset = int(request.args.get("offset", 0))
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        if offset > size or request.args.get("name") != path.name:
            offset = 0
        f.seek(offset)
        chunk = f.read(200_000)
    return jsonify({"text": chunk.decode("utf-8", "replace"), "offset": offset + len(chunk), "name": path.name})


# ------------------------------------------------------------------ postings
def _where(args) -> tuple[str, list]:
    sql, params = " WHERE 1=1", []
    if args.get("company"):
        sql += " AND company_key=?"
        params.append(args["company"])
    q = (args.get("q") or "").strip()
    if q:
        sql += " AND (title LIKE ? OR location LIKE ? OR description LIKE ?)"
        params += [f"%{q}%"] * 3
    seen = args.get("seen")
    if seen in ("today", "week"):
        days = 0 if seen == "today" else 6
        since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
        sql += " AND first_seen >= ?"
        params.append(since)
    if args.get("workplace"):
        sql += " AND workplace=?"
        params.append(args["workplace"])
    return sql, params


@app.get("/api/postings")
def postings():
    where, params = _where(request.args)
    store = Store(DB_PATH)
    try:
        total = store.db.execute("SELECT COUNT(*) FROM postings" + where, params).fetchone()[0]
        rows = [dict(r) for r in store.db.execute(
            "SELECT job_id, company_key, company, title, location, workplace, posted_date, easy_apply, url, "
            "first_seen, (description IS NOT NULL AND description <> '') AS has_details "
            "FROM postings" + where + " ORDER BY first_seen DESC, posted_date DESC LIMIT 2000", params)]
    finally:
        store.close()
    return jsonify({"total": total, "rows": rows})


@app.get("/api/postings/<job_id>")
def posting(job_id):
    store = Store(DB_PATH)
    try:
        r = store.db.execute("SELECT * FROM postings WHERE job_id=?", (job_id,)).fetchone()
    finally:
        store.close()
    return jsonify(dict(r)) if r else _bad("Not found", 404)


@app.get("/api/export.csv")
def export_csv():
    where, params = _where(request.args)
    store = Store(DB_PATH)
    try:
        name = "linkedin-postings"
        if request.args.get("company"):
            name += "-" + request.args["company"].lower().replace(" ", "-")
        if request.args.get("seen"):
            name += "-new-" + request.args["seen"]
        path = store.export_csv(DATA_DIR / "exports" / f"{name}.csv", where, tuple(params))
    finally:
        store.close()
    return send_file(path, as_attachment=True, download_name=path.name)


# ------------------------------------------------------------------ settings
@app.get("/api/config")
def get_config():
    return jsonify(_plain(load_config_rt()))


@app.put("/api/config")
def put_config():
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _bad("Expected a JSON object.")
    backup = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else None
    doc = load_config_rt()
    for section in ("search", "details", "pacing", "browser"):
        if isinstance(data.get(section), dict):
            for k, v in data[section].items():
                doc.setdefault(section, CommentedMap())[k] = v
    if data.get("collect_as") in ("login", "guest"):
        if "collect_as" in doc:
            doc["collect_as"] = data["collect_as"]
        else:  # older config files: add it just before the browser section
            keys = list(doc.keys())
            pos = keys.index("browser") if "browser" in keys else len(keys)
            doc.insert(pos, "collect_as", data["collect_as"])
    if isinstance(data.get("companies"), list):
        rows = CommentedSeq()
        for c in data["companies"]:
            name = str(c.get("name", "")).strip()
            if not name:
                continue
            m = CommentedMap(name=name)
            if c.get("linkedin_slug"):
                m["linkedin_slug"] = str(c["linkedin_slug"]).strip().strip("/")
            ids = [int(i) for i in c.get("linkedin_ids") or [] if str(i).strip().isdigit()]
            if ids:
                seq = CommentedSeq(ids)
                seq.fa.set_flow_style()
                m["linkedin_ids"] = seq
            if c.get("linkedin_name") and ids:
                m["linkedin_name"] = c["linkedin_name"]
            rows.append(m)
        doc["companies"] = rows
    save_config_rt(doc)
    try:
        load_config()
    except Exception as e:
        if backup is not None:
            CONFIG_PATH.write_text(backup, encoding="utf-8")
        return _bad(f"Not saved: {e}")
    return jsonify({"ok": True})


def serve(port: int = 8765, open_browser: bool = True) -> None:
    for d in (DATA_DIR, LOG_DIR):
        d.mkdir(exist_ok=True)
    url = f"http://127.0.0.1:{port}"
    print(f"Control panel: {url}   (Ctrl+C to quit)")
    if open_browser:
        import webbrowser

        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
