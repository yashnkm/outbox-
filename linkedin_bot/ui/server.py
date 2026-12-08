"""Local control panel: python -m linkedin_bot ui  ->  http://127.0.0.1:8765

Runs the bot as a child process (so the UI stays responsive), tails its log,
shows the job database, and edits config/answers YAML while keeping comments.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString as DQ

from ..answers import AnswerBank, exact_pattern, pick_option, skill_subject
from ..config import CONFIG_DIR, DATA_DIR, LOG_DIR, ROOT, ConfigError, load_config
from ..storage import Store

STATIC = Path(__file__).parent / "static"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
ANSWERS_PATH = CONFIG_DIR / "answers.yaml"

app = Flask(__name__, static_folder=None)

_yaml = YAML()
_yaml.preserve_quotes = True
_yaml.indent(mapping=2, sequence=4, offset=2)
_yaml.width = 120


# ------------------------------------------------------------------ helpers
def _store() -> Store:
    return Store(DATA_DIR / "jobs.db")


def _load_rt(path: Path):
    if not path.exists():
        shutil.copyfile(path.with_name(path.stem + ".example.yaml"), path)
    with path.open(encoding="utf-8") as f:
        return _yaml.load(f) or CommentedMap()


def _dump_rt(doc, path: Path) -> None:
    buf = io.StringIO()
    _yaml.dump(doc, buf)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _plain(node):
    """ruamel node -> plain JSON-able python."""
    return json.loads(json.dumps(node, default=str))


def _merge(node, data: dict, replace: set[str] = frozenset()) -> None:
    for k, v in data.items():
        if k not in replace and isinstance(v, dict) and isinstance(node.get(k), dict):
            _merge(node[k], v)
        else:
            node[k] = v


def _bad(msg: str, code: int = 400):
    return jsonify({"error": msg}), code


# ------------------------------------------------------------------ child process
class Runner:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.kind = ""
        self.started = ""
        self.log_path: Path | None = None
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, kind: str, extra: list[str]) -> None:
        with self._lock:
            if self.running():
                raise RuntimeError(f"A {self.kind} is already in progress.")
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
            self.kind = kind
            self.started = dt.datetime.now().isoformat(timespec="seconds")

    def stop(self) -> None:
        if not self.running():
            return
        if os.name == "nt":  # kill the whole tree, including the Chrome it launched
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                           capture_output=True)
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


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    return send_from_directory(STATIC, name)


# ------------------------------------------------------------------ run control
@app.get("/api/status")
def status():
    store = _store()
    try:
        summary = store.summary()
        unanswered = store.db.execute("SELECT COUNT(*) FROM unanswered").fetchone()[0]
        today = dt.date.today().isoformat()
        today_counts = {r[0]: r[1] for r in store.db.execute(
            "SELECT status, COUNT(*) FROM jobs WHERE updated_at LIKE ? GROUP BY status", (today + "%",))}
        applied_today = store.applied_today()
    finally:
        store.close()
    resume = ""
    try:
        cfg = load_config()
        resume = cfg["apply"].get("resume_path") or ""
        limits = cfg["limits"]
    except ConfigError:
        limits = {}
    proc = RUNNER.proc
    return jsonify({
        "running": RUNNER.running(),
        "kind": RUNNER.kind,
        "started": RUNNER.started,
        "exit_code": None if proc is None or proc.poll() is None else proc.returncode,
        "summary": summary,
        "today": today_counts,
        "applied_today": applied_today,
        "unanswered": unanswered,
        "limits": limits,
        "setup": {
            "config": CONFIG_PATH.exists(),
            "answers": ANSWERS_PATH.exists(),
            "resume": bool(resume) and (ROOT / resume).exists(),
            "resume_path": resume,
            "login": (ROOT / ".browser_profile").exists(),
        },
    })


@app.post("/api/run")
def run():
    d = request.get_json(silent=True) or {}
    extra = []
    if d.get("dry_run"):
        extra.append("--dry-run")
    if d.get("max"):
        extra += ["--max", str(int(d["max"]))]
    try:
        RUNNER.start("run", extra)
    except RuntimeError as e:
        return _bad(str(e), 409)
    return jsonify({"ok": True})


@app.post("/api/login")
def login():
    try:
        RUNNER.start("login", [])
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
            offset = 0  # new log file
        f.seek(offset)
        chunk = f.read(200_000)
    return jsonify({"text": chunk.decode("utf-8", "replace"), "offset": offset + len(chunk), "name": path.name})


# ------------------------------------------------------------------ jobs
@app.get("/api/jobs")
def jobs():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sql = "SELECT * FROM jobs WHERE 1=1"
    params: list = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if q:
        sql += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
        params += [f"%{q}%"] * 3
    sql += " ORDER BY updated_at DESC LIMIT 1000"
    store = _store()
    try:
        rows = [dict(r) for r in store.db.execute(sql, params)]
    finally:
        store.close()
    return jsonify(rows)


@app.get("/api/export/jobs.csv")
def export_jobs():
    store = _store()
    try:
        files = store.export(DATA_DIR)
    finally:
        store.close()
    return send_file(files[0], as_attachment=True, download_name="jobs.csv")


# ------------------------------------------------------------------ unanswered questions
@app.get("/api/questions")
def questions():
    store = _store()
    try:
        rows = [dict(r) for r in store.db.execute("SELECT * FROM unanswered ORDER BY times_seen DESC, last_seen DESC")]
    finally:
        store.close()
    for r in rows:
        r["options"] = json.loads(r.get("options") or "[]")
        r["skill"] = skill_subject(r["question"])
    return jsonify(rows)


def _prune_resolved() -> int:
    """Delete unanswered questions that the current answers.yaml can now answer."""
    from ..config import load_answers

    bank = AnswerBank(load_answers())
    store = _store()
    removed = 0
    try:
        for r in store.db.execute("SELECT question, options FROM unanswered").fetchall():
            opts = json.loads(r["options"] or "[]")
            ans = bank.answer(r["question"])
            ok = pick_option(ans, opts) is not None if opts else bool(ans)
            if ok:
                store.db.execute("DELETE FROM unanswered WHERE question=?", (r["question"],))
                removed += 1
        store.db.commit()
    finally:
        store.close()
    return removed


@app.post("/api/questions/answer")
def answer_question():
    d = request.get_json(silent=True) or {}
    question = (d.get("question") or "").strip()
    answer = str(d.get("answer", "")).strip()
    if not question or not answer:
        return _bad("Type or pick an answer first.")
    doc = _load_rt(ANSWERS_PATH)
    if d.get("skill"):
        try:
            years = float(answer)
        except ValueError:
            return _bad("Years must be a number.")
        skills = doc.get("skills_experience")
        if skills is None:
            doc["skills_experience"] = skills = CommentedMap()
        skills[str(d["skill"]).strip().lower()] = int(years) if years.is_integer() else years
    else:
        rules = doc.get("rules")
        if rules is None:
            doc["rules"] = rules = CommentedSeq()
        rule = CommentedMap()
        rule["match"] = [DQ(exact_pattern(question))]
        rule["answer"] = DQ(answer)
        rules.insert(0, rule)
    _dump_rt(doc, ANSWERS_PATH)
    store = _store()
    try:
        store.db.execute("DELETE FROM unanswered WHERE question=?", (question,))
        store.db.commit()
    finally:
        store.close()
    also = _prune_resolved()
    return jsonify({"ok": True, "also_resolved": also})


@app.post("/api/questions/ignore")
def ignore_question():
    question = ((request.get_json(silent=True) or {}).get("question") or "").strip()
    store = _store()
    try:
        store.db.execute("DELETE FROM unanswered WHERE question=?", (question,))
        store.db.commit()
    finally:
        store.close()
    return jsonify({"ok": True})


# ------------------------------------------------------------------ settings files
@app.get("/api/config")
def get_config():
    return jsonify(_plain(_load_rt(CONFIG_PATH)))


@app.put("/api/config")
def put_config():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _bad("Expected a JSON object.")
    backup = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else None
    doc = _load_rt(CONFIG_PATH)
    _merge(doc, data)
    _dump_rt(doc, CONFIG_PATH)
    try:
        load_config()
    except Exception as e:
        if backup is not None:
            CONFIG_PATH.write_text(backup, encoding="utf-8")
        return _bad(f"Not saved: {e}")
    return jsonify({"ok": True})


@app.get("/api/answers")
def get_answers():
    return jsonify(_plain(_load_rt(ANSWERS_PATH)))


@app.put("/api/answers")
def put_answers():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _bad("Expected a JSON object.")
    backup = ANSWERS_PATH.read_text(encoding="utf-8") if ANSWERS_PATH.exists() else None
    # Quote every text value so YAML never turns "Yes"/"No"/"On" into booleans.
    for k, v in list((data.get("profile") or {}).items()):
        if isinstance(v, str):
            data["profile"][k] = DQ(v)
    rules = []
    for r in data.get("rules") or []:
        m = CommentedSeq([DQ(str(p)) for p in r.get("match") or []])
        m.fa.set_flow_style()
        rule = CommentedMap()
        rule["match"] = m
        rule["answer"] = DQ(str(r.get("answer") or ""))
        rules.append(rule)
    if "rules" in data:
        data["rules"] = CommentedSeq(rules)
    doc = _load_rt(ANSWERS_PATH)
    _merge(doc, data, replace={"skills_experience", "rules"})
    _dump_rt(doc, ANSWERS_PATH)
    try:
        from ..config import load_answers
        AnswerBank(load_answers())  # validates every regex
    except Exception as e:
        if backup is not None:
            ANSWERS_PATH.write_text(backup, encoding="utf-8")
        return _bad(f"Not saved: {e}")
    return jsonify({"ok": True, "also_resolved": _prune_resolved()})


@app.post("/api/resume")
def upload_resume():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith((".pdf", ".doc", ".docx")):
        return _bad("Choose a PDF or Word file.")
    dest_rel = "resume/" + Path(f.filename).name.replace(" ", "_")
    (ROOT / "resume").mkdir(exist_ok=True)
    f.save(ROOT / dest_rel)
    doc = _load_rt(CONFIG_PATH)
    doc.setdefault("apply", CommentedMap())["resume_path"] = dest_rel
    _dump_rt(doc, CONFIG_PATH)
    return jsonify({"ok": True, "resume_path": dest_rel})


def serve(port: int = 8765, open_browser: bool = True) -> None:
    for d in (DATA_DIR, LOG_DIR):
        d.mkdir(exist_ok=True)
    url = f"http://127.0.0.1:{port}"
    print(f"Control panel: {url}   (Ctrl+C to quit)")
    if open_browser:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
