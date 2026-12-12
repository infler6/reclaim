import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Every test gets its own app-data folder so nothing touches a real profile."""
    home = tmp_path / "_home"
    monkeypatch.setenv("RECLAIM_HOME", str(home))
    monkeypatch.setenv("RECLAIM_TRASH_DIR", str(tmp_path / "_trash"))
    yield
