"""Phase 6: error handling, security, and the promise that nothing leaves this computer."""
from __future__ import annotations

import ast
import csv
import hashlib
import math
import os
import socket
import sqlite3
import types
from pathlib import Path

import pytest

from reclaim.core import appdirs, report
from reclaim.core import trash as trashlib
from reclaim.core.decisions import Decisions, create_delete_operation
from reclaim.core.devices import detect_devices
from reclaim.core.executor import OperationRunner, revalidate
from reclaim.core.history import HistoryStore
from reclaim.core.planner import MergeOptions, plan_merge
from reclaim.core.settings import DEFAULTS, Settings
from reclaim.core.store import HashCache, ScanStore
from tests.helpers import make_sources, run_scan, write

ROOT = Path(__file__).resolve().parent.parent
PROJECT_FILES = sorted((ROOT / "reclaim").rglob("*.py")) + [ROOT / "main.py"]


# ======================================================================================== offline, by construction
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "poplib", "imaplib", "nntplib", "telnetlib",
                   "xmlrpc", "socketserver", "webbrowser", "requests", "httpx", "aiohttp", "websockets", "urllib3"}
PURE_STRING_MODULES = {"urllib.parse"}                         # percent-encoding a path for the Linux Trash record; no I/O
UNSAFE_MODULES = {"pickle", "marshal", "shelve", "dill", "yaml"}                 # loading these can run code
NETWORK_QT = ("QtNetwork", "QtWebEngine", "QtWebSockets", "QtWebChannel", "QtWebView", "QtBluetooth", "QtNfc", "QtRemoteObjects")


def _modules_imported(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.lineno, node.module
            for a in node.names:
                yield node.lineno, f"{node.module}.{a.name}"


def test_no_part_of_the_app_can_reach_the_network():
    found = []
    for path in PROJECT_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line, mod in _modules_imported(tree):
            top = mod.split(".")[0]
            if any(mod == ok or mod.startswith(ok + ".") for ok in PURE_STRING_MODULES):
                continue
            if top in NETWORK_MODULES or any(q in mod for q in NETWORK_QT):
                found.append(f"{path.relative_to(ROOT)}:{line} imports {mod}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.lower().startswith(("http://", "https://", "ftp://")):
                found.append(f"{path.relative_to(ROOT)}:{node.lineno} contains the address {node.value[:40]}")
    assert not found, "\n".join(found)


def test_nothing_loads_code_from_data_or_builds_shell_commands():
    found = []
    for path in PROJECT_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(ROOT)
        for line, mod in _modules_imported(tree):
            if mod.split(".")[0] in UNSAFE_MODULES:
                found.append(f"{rel}:{line} imports {mod}")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.id if isinstance(f, ast.Name) else (f"{f.value.id}.{f.attr}" if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else "")
            if name in {"eval", "exec", "__import__", "os.system", "os.popen", "os.startfile"}:
                found.append(f"{rel}:{node.lineno} calls {name}")
            if name.startswith("subprocess."):
                if any(k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False) for k in node.keywords):
                    found.append(f"{rel}:{node.lineno} runs a program through a shell")
                if node.args and not isinstance(node.args[0], (ast.List, ast.Tuple)):
                    found.append(f"{rel}:{node.lineno} builds a command from a string")
    assert not found, "\n".join(found)


@pytest.fixture
def no_network(monkeypatch):
    attempts: list = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError("the app tried to use the network")

    for name in ("connect", "connect_ex", "sendto", "bind", "listen"):
        monkeypatch.setattr(socket.socket, name, refuse)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, refuse)
    return attempts


def test_a_complete_session_never_opens_a_connection(tmp_path, no_network):
    d = make_sources(tmp_path / "w")
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"], cache=True)
    history = HistoryStore(str(tmp_path / "h.db"))
    assert summary.groups == 2 and detect_devices() is not None
    decisions = Decisions(store)
    decisions.apply_strategy(store.all_group_hashes(), "keep_a")
    op = create_delete_operation(history, decisions)
    revalidate(history, op)
    assert OperationRunner(history, op).run() == "completed"
    store2, _s2, _ = run_scan(tmp_path / "again", d["A"], d["B"])
    plan = plan_merge(store2, history, MergeOptions(dest=str(tmp_path / "merged")), {0: str(d["A"]), 1: str(d["B"])},
                      Decisions(store2))
    revalidate(history, plan.op_id)
    assert OperationRunner(history, plan.op_id).run() in ("completed", "completed_with_errors")
    report.export_duplicates_csv(store2, str(tmp_path / "x.csv"))
    report.optimization_report_text(store2, history)
    assert no_network == []


# ======================================================================================== hostile file names
HOSTILE_NAMES = [
    "plain.txt",
    "space name  with   gaps.txt",
    "émoji 😀 日本語 ñandú.txt",
    "line\nbreak.txt",
    "tab\there.txt",
    "quote\"and'apostrophe.txt",
    "-leading-dash.txt",
    "$(touch PWNED).txt",
    "`touch PWNED`.txt",
    "semi;colon && touch PWNED.txt",
    "100%_done_%PATH%.txt",
    "back\\slash.txt",
    "x" * 200 + ".txt",
    "trailing space .txt",
    "=SUM(1+1).txt",
]


def _hostile_world(base: Path) -> dict:
    A, B = base / "A", base / "B"
    contents = {}
    for i, name in enumerate(HOSTILE_NAMES):
        data = (f"unique content number {i} " * 40).encode()
        contents[name] = data
        write(A / "dir with 'quotes' & $(x)" / name, data)
        write(B / "ünï cödé" / name, data)
    return {"A": A, "B": B, "contents": contents}


def _nothing_was_executed(base: Path) -> None:
    for where in (base, Path.cwd()):
        assert not [p for p in where.rglob("PWNED")], "a file name was run as a command"


def test_awkward_file_names_survive_scan_delete_and_merge_untouched(tmp_path):
    w = _hostile_world(tmp_path / "w")
    A, B = w["A"], w["B"]
    store, summary, _ = run_scan(tmp_path, A, B)
    assert summary.groups == len(HOSTILE_NAMES) and summary.redundant_files == len(HOSTILE_NAMES)
    history = HistoryStore(str(tmp_path / "h.db"))
    decisions = Decisions(store)
    decisions.apply_strategy(store.all_group_hashes(), "keep_a")
    op = create_delete_operation(history, decisions)
    revalidate(history, op)
    assert OperationRunner(history, op).run() == "completed"
    for name, data in w["contents"].items():
        assert (A / "dir with 'quotes' & $(x)" / name).read_bytes() == data      # the kept copy is intact
        assert not (B / "ünï cödé" / name).exists()                               # the other copy went to the trash
    trashed = list((tmp_path / "_trash" / "files").iterdir())
    assert len(trashed) == len(HOSTILE_NAMES)
    _nothing_was_executed(tmp_path)


def test_awkward_file_names_merge_exactly(tmp_path):
    w = _hostile_world(tmp_path / "w")
    A, B = w["A"], w["B"]
    store, _summary, _ = run_scan(tmp_path, A, B)
    history = HistoryStore(str(tmp_path / "h.db"))
    dest = tmp_path / "merged"
    plan = plan_merge(store, history, MergeOptions(dest=str(dest), preserve_hierarchy=False),
                      {0: str(A), 1: str(B)}, Decisions(store))
    revalidate(history, plan.op_id)
    assert OperationRunner(history, plan.op_id).run() == "completed"
    made = {p.name: p.read_bytes() for p in dest.rglob("*") if p.is_file()}
    assert made == w["contents"]                          # every name and every byte arrived exactly, once
    assert not list(dest.rglob("*.rclm-part"))
    _nothing_was_executed(tmp_path)


def test_exports_do_not_let_file_names_run_as_spreadsheet_formulas(tmp_path):
    A, B = tmp_path / "A", tmp_path / "B"
    evil = ['=HYPERLINK("example.com","click").txt', "+cmd.txt", "-2024 plan.txt", "@SUM(A1).txt", "ordinary.txt"]
    for n in evil:
        write(A / n, (n * 30).encode())
        write(B / n, (n * 30).encode())
    store, _summary, _ = run_scan(tmp_path, A, B)
    out = tmp_path / "dups.csv"
    assert report.export_duplicates_csv(store, str(out)) == 2 * len(evil)
    with open(out, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))[1:]
    for r in rows:
        name, full_path = r[2], r[7]
        if name[0] == "'":
            assert name[1:] in evil and name[1] in "=+-@"
        else:
            assert name == "ordinary.txt"
        assert not full_path.startswith(("=", "+", "-", "@"))
    assert sum(r[2].startswith("'") for r in rows) == 2 * (len(evil) - 1)
    assert report.safe_cell("plain") == "plain" and report.safe_cell(123) == "123" and report.safe_cell("") == ""


# ---- AppleScript: the macOS Trash call puts a path into a script, so prove no file name can break out of its quotes
def _read_applescript_string(script: str) -> tuple[str, str]:
    """Parse the first string literal after 'POSIX file' the way AppleScript does. Returns (value, text left over)."""
    start = script.index('POSIX file "') + len('POSIX file "')
    out, i = [], start
    while i < len(script):
        ch = script[i]
        if ch == "\\":
            out.append(script[i + 1])
            i += 2
            continue
        if ch == '"':
            return "".join(out), script[i + 1:]
        out.append(ch)
        i += 1
    raise AssertionError("the string literal never ends")


@pytest.mark.parametrize("path", [
    '/tmp/plain.txt', '/tmp/a"b.txt', '/tmp/back\\slash.txt', '/tmp/x\\".txt',
    '/tmp/";do shell script "touch /tmp/pwned";"', '/tmp/ends with backslash\\', '/tmp/new\nline.txt',
    '/tmp/\\\\"; tell application "Finder" to quit; "',
])
def test_the_macos_trash_script_cannot_be_broken_out_of(monkeypatch, path):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(trashlib.subprocess, "run", fake_run)
    assert trashlib._mac_trash(path) == "Trash"
    (args,) = calls
    assert args[0] == "osascript" and args[1] == "-e" and len(args) == 3            # a list, never a shell line
    value, leftover = _read_applescript_string(args[2])
    assert value == os.path.abspath(path)                                           # decodes to exactly the path
    assert leftover == ""                                                           # and nothing follows the literal


# ======================================================================================== damaged files at start-up
@pytest.mark.parametrize("cls,name", [(HistoryStore, "history.db"), (HashCache, "hash_cache.db"), (ScanStore, "scan.db")])
def test_a_damaged_database_is_set_aside_and_replaced(tmp_path, cls, name):
    path = tmp_path / name
    garbage = b"this is not a database file " * 200
    path.write_bytes(garbage)
    db = cls(str(path))
    assert db.recovered_from and Path(db.recovered_from).read_bytes() == garbage     # the old file is kept, not destroyed
    assert ".corrupt-" in db.recovered_from
    db.conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()                  # and the new one works
    again = cls(str(path))
    assert again.recovered_from is None                                              # recovery happens once, not every start


def test_a_database_that_is_merely_busy_or_unopenable_is_never_treated_as_damaged(tmp_path):
    folder = tmp_path / "not_a_file.db"
    folder.mkdir()
    with pytest.raises(sqlite3.OperationalError):
        HistoryStore(str(folder))
    assert folder.is_dir() and not list(tmp_path.glob("*.corrupt-*"))


def test_a_damaged_database_does_not_pass_its_damaged_side_files_to_the_new_one(tmp_path):
    path = tmp_path / "history.db"
    path.write_bytes(b"\x00" * 4096)
    Path(str(path) + "-wal").write_bytes(b"junk wal")
    db = HistoryStore(str(path))
    assert db.recovered_from and Path(db.recovered_from).read_bytes() == b"\x00" * 4096
    assert db.list_operations() == []                                  # the new database works...
    wal = Path(str(path) + "-wal")
    assert not wal.exists() or wal.read_bytes() != b"junk wal"         # ...and does not inherit the damaged side file


@pytest.mark.parametrize("payload", [
    "this is not json",
    "[1, 2, 3]",
    "null",
    '{"min_size_bytes": "abc", "exclude_names": 5, "hash_threads": {"x": 1}, "theme": 7, "verify_mode": "bogus", '
    '"window": 3, "skip_hidden": "yes", "allow_permanent_delete": 1, "motion": null}',
    '{"min_size_bytes": NaN, "hash_threads": 1e400, "exclude_names": [1, "node_modules", null]}',
])
def test_a_damaged_settings_file_falls_back_to_safe_values(tmp_path, payload):
    path = tmp_path / "settings.json"
    path.write_text(payload, encoding="utf-8")
    s = Settings(path)
    assert s.get("allow_permanent_delete") is False       # a damaged file can never switch on permanent deletion
    assert s.get("verify_mode") == "full" and s.get("theme") == "system" and s.get("motion") == "slide"
    assert isinstance(s.get("min_size_bytes"), int) and s.get("min_size_bytes") >= 0
    assert isinstance(s.get("exclude_names"), list) and all(isinstance(x, str) for x in s.get("exclude_names"))
    assert isinstance(s.get("window"), dict) and isinstance(s.hash_threads(), int) and s.hash_threads() >= 2
    for key in DEFAULTS:
        v = s.get(key)
        assert not (isinstance(v, float) and (math.isnan(v) or math.isinf(v)))


def test_good_settings_are_kept_exactly(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set("theme", "dark")
    s.set("min_size_bytes", 4096)
    s.set("exclude_names", ["node_modules", ".git"])
    s.set("allow_permanent_delete", True)
    again = Settings(path)
    assert again.get("theme") == "dark" and again.get("min_size_bytes") == 4096
    assert again.get("exclude_names") == ["node_modules", ".git"] and again.get("allow_permanent_delete") is True


def test_a_data_folder_that_cannot_be_created_falls_back_instead_of_crashing(tmp_path, monkeypatch):
    blocker = tmp_path / "a_file"
    blocker.write_text("in the way")
    monkeypatch.setenv("RECLAIM_HOME", str(blocker / "inside"))
    d = appdirs.app_data_dir()
    assert d.is_dir() and os.access(d, os.W_OK) and not str(d).startswith(str(blocker))
    s = Settings(d / "settings.json")
    s.set("theme", "dark")
    assert Settings(d / "settings.json").get("theme") == "dark"


def test_unreadable_files_during_a_scan_are_reported_not_fatal(tmp_path, monkeypatch):
    A, B = tmp_path / "A", tmp_path / "B"
    data = b"shared bytes " * 100
    write(A / "ok.bin", data)
    write(B / "ok.bin", data)
    write(A / "broken.bin", b"x" * 500)
    write(B / "broken.bin", b"x" * 500)
    from reclaim.core import hasher
    real = hasher.sha256_file

    def flaky(path, *a, **kw):
        if str(path).endswith("broken.bin") and str(path).startswith(str(A)):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **kw)

    monkeypatch.setattr(hasher, "sha256_file", flaky)
    import reclaim.core.scanner as scanner_mod
    if hasattr(scanner_mod, "sha256_file"):
        monkeypatch.setattr(scanner_mod, "sha256_file", flaky)
    store, summary, _ = run_scan(tmp_path, A, B)
    groups = store.all_group_hashes()
    assert hashlib.sha256(data).hexdigest() in groups                 # the scan carried on with everything else
    assert hashlib.sha256(b"x" * 500).hexdigest() not in groups       # a file that could not be read is never called a duplicate
    assert any(path.endswith("broken.bin") for path, _message in store.errors()), "the unreadable file must be reported"
