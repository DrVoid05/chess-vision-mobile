"""Конфигурация приложения (data/config.json)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULTS: dict[str, Any] = {
    "monitor_index": 0,
    # Источник кадра: "screen" — весь монитор, "window" — только выбранное окно (PrintWindow).
    "source": "screen",
    "window_hwnd": None,
    "window_title": "",
    "window_process": "",
    # Положение доски в долях от размера снимка экрана: fx, fy, fsize.
    "board": None,
    "theme_id": "auto",
    "orientation": "white",
    "turn": "w",
    "poll_interval_ms": 650,
    "bullet_mode": False,
    "analysis": {
        "depth": 18,
        "movetime_ms": 1000,
        "multipv": 3,
        "threads": 2,
        "hash": 128,
    },
    "play": {
        "skill_level": 10,
        "bot_movetime_ms": 700,
        "bot_depth": None,
    },
    "overlay": {
        "enabled": True,
        "arrows": True,
    },
    "mini_panel": {
        "enabled": True,
        "x": None,
        "y": None,
    },
    "engine_path": None,
}


def _deep_merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else CONFIG_PATH
        self.data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = _deep_merge(DEFAULTS, loaded if isinstance(loaded, dict) else {})
            except Exception:
                self.data = copy.deepcopy(DEFAULTS)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, key: str, default=None):
        cur: Any = self.data
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set(self, key: str, value, *, save: bool = True) -> None:
        parts = key.split(".")
        cur = self.data
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = value
        if save:
            self.save()

    def update(self, mapping: dict[str, Any], *, save: bool = True) -> None:
        for k, v in mapping.items():
            self.set(k, v, save=False)
        if save:
            self.save()

    def __getitem__(self, key: str):
        return self.data[key]
