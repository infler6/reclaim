"""User settings: a small JSON file with defaults, written atomically."""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .appdirs import settings_path

log = logging.getLogger("reclaim")

DEFAULTS: dict[str, Any] = {
    # appearance
    "theme": "system",          # system | light | dark
    "motion": "slide",          # slide | fade
    # scanning
    "min_size_bytes": 1,        # ignore empty files by default
    "skip_hidden": False,
    "skip_system_dirs": True,
    "exclude_names": [],        # folder names to skip anywhere in the tree
    "hash_threads": 0,          # 0 = automatic
    "use_hash_cache": True,
    # safety
    "verify_mode": "full",      # full = re-hash before acting | quick = size + modified time
    "allow_permanent_delete": False,
    "move_originals_to_trash": False,
    "cleanup_empty_dirs": False,
    # remembered choices
    "last_source_a": "",
    "last_source_b": "",
    "last_destination": "",
    "window": {},
}


_CHOICES = {"theme": ("system", "light", "dark"), "motion": ("slide", "fade"), "verify_mode": ("full", "quick")}


def clean_value(key: str, value: Any) -> Any:
    """A saved value of the wrong kind (a hand-edited or damaged file) falls back to the default for that setting."""
    default = DEFAULTS[key]
    if key in _CHOICES:
        return value if value in _CHOICES[key] else default
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) > 2**53:
            return default
        return max(0, int(value))
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    if isinstance(default, list):
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else list(default)
    if isinstance(default, dict):
        return value if isinstance(value, dict) else dict(default)
    return value


class Settings:
    def __init__(self, path: Optional[Path] = None):
        self._path = Path(path) if path else settings_path()
        self._lock = threading.RLock()
        self._data: dict[str, Any] = dict(DEFAULTS)
        self._listeners: list[Callable[[str, Any], None]] = []
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            for key, value in raw.items():
                if key in DEFAULTS:
                    self._data[key] = clean_value(key, value)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key, default))

    def set(self, key: str, value: Any, *, save: bool = True) -> None:
        with self._lock:
            if self._data.get(key) == value:
                return
            self._data[key] = value
        if save:
            self.save()
        for cb in list(self._listeners):
            try:
                cb(key, value)
            except Exception:  # a broken listener must never break saving
                pass

    def on_change(self, callback: Callable[[str, Any], None]) -> None:
        self._listeners.append(callback)

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self._data, indent=2, ensure_ascii=False)
        tmp = self._path.with_suffix(".tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("Settings could not be saved: %s", exc)

    def hash_threads(self) -> int:
        n = int(self.get("hash_threads") or 0)
        if n > 0:
            return min(n, 16)
        return max(2, min(4, (os.cpu_count() or 2)))
