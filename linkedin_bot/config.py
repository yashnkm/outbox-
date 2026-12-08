from __future__ import annotations

import copy
import io
import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
DB_PATH = DATA_DIR / "postings.db"

DEFAULTS: dict = {
    "companies": [],
    "search": {
        "keywords": [],
        "locations": ["United States"],
        "posted_within_hours": 24,
        "max_pages_per_search": 10,
    },
    "details": {"fetch": False, "max_per_run": 100},
    "pacing": {
        "between_pages": [4, 9],
        "between_companies": [10, 20],
        "between_details": [3, 7],
    },
    "collect_as": "login",
    "browser": {"channel": "chrome", "user_data_dir": ".browser_profile", "headless": False},
}


class ConfigError(Exception):
    pass


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    if not path.exists():
        raise ConfigError(f"{path} not found. Run:  python -m linkedin_bot init")
    with path.open(encoding="utf-8") as f:
        cfg = _merge(DEFAULTS, yaml.safe_load(f) or {})
    companies = []
    for c in cfg.get("companies") or []:
        if isinstance(c, str):
            c = {"name": c}
        if c.get("name"):
            companies.append(c)
    if not companies:
        raise ConfigError("No companies in config/config.yaml")
    if cfg.get("collect_as") not in ("login", "guest"):
        raise ConfigError("collect_as must be 'login' or 'guest'")
    cfg["companies"] = companies
    return cfg


def init_config_files() -> list[str]:
    created = []
    if not CONFIG_PATH.exists():
        shutil.copyfile(CONFIG_DIR / "config.example.yaml", CONFIG_PATH)
        created.append(str(CONFIG_PATH))
    for d in (DATA_DIR, LOG_DIR):
        d.mkdir(exist_ok=True)
    return created


# ---------------------------------------------------------------- comment-preserving edits
def _rt():
    from ruamel.yaml import YAML

    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 120
    return y


def load_config_rt():
    if not CONFIG_PATH.exists():
        init_config_files()
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return _rt().load(f)


def save_config_rt(doc) -> None:
    buf = io.StringIO()
    _rt().dump(doc, buf)
    CONFIG_PATH.write_text(buf.getvalue(), encoding="utf-8")


def save_company_resolution(name: str, slug: str, ids: list[int], linkedin_name: str) -> None:
    """Write what was found on LinkedIn back into config.yaml for that company."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    doc = load_config_rt()
    for i, c in enumerate(doc.get("companies") or []):
        cname = c if isinstance(c, str) else c.get("name")
        if cname != name:
            continue
        if isinstance(c, str):
            c = CommentedMap(name=name)
            doc["companies"][i] = c
        c["linkedin_slug"] = slug
        seq = CommentedSeq(ids)
        seq.fa.set_flow_style()
        c["linkedin_ids"] = seq
        c["linkedin_name"] = linkedin_name
        break
    save_config_rt(doc)
