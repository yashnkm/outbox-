from __future__ import annotations

import copy
import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"

DEFAULTS: dict = {
    "search": {
        "keywords": [],
        "locations": [""],
        "posted_within_hours": 24,
        "easy_apply_only": False,
        "experience_levels": [],
        "workplace_types": [],
        "max_pages_per_search": 2,
    },
    "companies": [],
    "filters": {"title_include_any": [], "title_exclude": [], "description_exclude": []},
    "limits": {
        "max_applications_per_run": 20,
        "max_applications_per_day": 40,
        "delay_between_actions_sec": [1.5, 4.0],
        "delay_between_applications_sec": [30, 90],
        "delay_between_searches_sec": [5, 15],
    },
    "apply": {
        "resume_path": "resume/resume.pdf",
        "on_unknown_question": "skip",
        "unfollow_company": True,
        "dry_run": False,
    },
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


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"{path} not found. Run:  python -m linkedin_bot init")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_config(path: Path | None = None) -> dict:
    cfg = _merge(DEFAULTS, _read_yaml(path or CONFIG_DIR / "config.yaml"))
    if not cfg["search"]["keywords"]:
        raise ConfigError("search.keywords is empty in config/config.yaml")
    if cfg["apply"]["on_unknown_question"] not in ("skip", "pause"):
        raise ConfigError("apply.on_unknown_question must be 'skip' or 'pause'")
    return cfg


def load_answers(path: Path | None = None) -> dict:
    return _read_yaml(path or CONFIG_DIR / "answers.yaml")


def init_config_files() -> list[str]:
    """Copy the *.example.yaml files to their real names if missing."""
    created = []
    for name in ("config", "answers"):
        src = CONFIG_DIR / f"{name}.example.yaml"
        dst = CONFIG_DIR / f"{name}.yaml"
        if not dst.exists():
            shutil.copyfile(src, dst)
            created.append(str(dst))
    for d in (DATA_DIR, LOG_DIR, ROOT / "resume"):
        d.mkdir(exist_ok=True)
    return created
