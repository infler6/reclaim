"""Where the app keeps its own data (settings, history, caches, logs).

Everything lives in one per-user folder. Set RECLAIM_HOME to relocate it (used by tests).
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import tempfile
from pathlib import Path

from .. import APP_ID, APP_NAME


def app_data_dir() -> Path:
    override = os.environ.get("RECLAIM_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / APP_ID
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        # a locked-down or read-only profile: keep working, with settings and history that last until the next restart
        base = Path(tempfile.gettempdir()) / f"{APP_ID}-{os.environ.get('USERNAME') or os.environ.get('USER') or 'user'}"
        base.mkdir(parents=True, exist_ok=True)
    return base


def _sub(name: str) -> Path:
    p = app_data_dir() / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    return _sub("logs")


def scans_dir() -> Path:
    return _sub("scans")


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def history_db_path() -> Path:
    return app_data_dir() / "history.db"


def hash_cache_path() -> Path:
    return app_data_dir() / "hash_cache.db"


_LOGGING_READY = False


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Rotating text log for operations and error reports (local file only)."""
    global _LOGGING_READY
    log = logging.getLogger(APP_ID)
    if _LOGGING_READY:
        return log
    log.setLevel(level)
    try:
        handler = logging.handlers.RotatingFileHandler(
            logs_dir() / f"{APP_ID}.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        log.addHandler(handler)
    except OSError:
        log.addHandler(logging.NullHandler())
    _LOGGING_READY = True
    return log
