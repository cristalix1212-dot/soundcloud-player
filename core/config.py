"""Settings for the SoundCloud listening app."""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict

APP_NAME = "SoundCloud Player"
FROZEN = getattr(sys, "frozen", False)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def _app_dir() -> Path:
    if not FROZEN:
        return Path(__file__).resolve().parent.parent
    exe_dir = Path(sys.executable).resolve().parent
    try:
        probe = exe_dir / ".w"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return exe_dir
    except OSError:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME
        base.mkdir(parents=True, exist_ok=True)
        return base


APP_DIR = _app_dir()
DATA_DIR = APP_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULTS: Dict[str, Any] = {
    "volume": 0.85,
    "quality": "high",        # high = 160k, low = 96k
    "theme": "dark",
    "shuffle": False,
    "repeat": "off",          # off | all | one
    "last_track": None,       # track id to resume
    "last_position": 0.0,
    "compact_ui": True,       # trim animations while hidden (lower idle CPU/RAM)
}

_lock = threading.RLock()


def load_config() -> Dict[str, Any]:
    with _lock:
        cfg = dict(DEFAULTS)
        try:
            if CONFIG_PATH.is_file():
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update({k: v for k, v in raw.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
        return cfg


def save_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    with _lock:
        cfg = load_config()
        for key, value in (updates or {}).items():
            if key not in DEFAULTS:
                continue
            if key == "volume":
                try:
                    value = max(0.0, min(1.0, float(value)))
                except (TypeError, ValueError):
                    continue
            if key == "quality" and value not in ("high", "low"):
                continue
            if key == "repeat" and value not in ("off", "all", "one"):
                continue
            if key in ("shuffle", "compact_ui"):
                value = bool(value)
            cfg[key] = value
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
        return cfg
