"""Reports: the storage optimization report and CSV exports. Plain text and CSV only, written locally."""
from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Optional

from .. import APP_NAME, TAGLINE
from .fsutil import fmt_time, human_duration, human_size
from .history import HistoryStore
from .store import ScanStore

STATE_LABELS = {
    "planned": "Ready to run",
    "running": "Running",
    "completed": "Completed",
    "completed_with_errors": "Completed with errors",
    "cancelled": "Cancelled",
    "interrupted": "Interrupted",
    "failed": "Failed",
}


def safe_cell(value) -> str:
    """Spreadsheets treat a cell that starts with = + - @ (or a tab or return) as a formula. A file called
    =HYPERLINK(...) must stay plain text when someone opens an export, so such cells get a leading apostrophe."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _stamp(ts: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""


def export_duplicates_csv(store: ScanStore, path: str) -> int:
    """One row per file that has an identical twin. Returns the number of rows written."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["Group", "Source", "Name", "Format", "Size (bytes)", "Modified", "Created", "Full path", "SHA-256"])
        gi = 0
        for g in store.conn.execute("SELECT hash FROM groups ORDER BY recoverable DESC, hash").fetchall():
            gi += 1
            for c in store.copies(g[0]):
                w.writerow([gi, "AB"[c.src], safe_cell(c.name), safe_cell(c.ext), c.size, fmt_time(c.mtime_ns),
                            fmt_time(c.ctime_ns), safe_cell(c.path), g[0]])
                rows += 1
    return rows


def export_operation_csv(history: HistoryStore, op_id: int, path: str) -> int:
    """Every item of one operation with its outcome, for audit. Returns rows written."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["#", "Action", "Status", "Source", "Destination", "Size (bytes)", "Method", "Detail"])
        for batch in history.iter_items(op_id):
            for it in batch:
                w.writerow([it["seq"], it["action"], it["status"], safe_cell(it["src"]), safe_cell(it["dst"]), it["size"],
                            it["method"], safe_cell(it["detail"])])
                rows += 1
    return rows


def operation_report_text(history: HistoryStore, op_id: int) -> str:
    op = history.get_operation(op_id)
    if op is None:
        return ""
    lines = [
        f"{APP_NAME} — operation report",
        TAGLINE,
        "",
        f"Operation   {op['title']} (#{op['id']})",
        f"Type        {'Smart Merge' if op['kind'] == 'merge' else 'Delete duplicates'}",
        f"Result      {STATE_LABELS.get(op['state'], op['state'])}",
        f"Created     {_stamp(op['created_at'])}",
        f"Started     {_stamp(op['started_at'])}",
        f"Finished    {_stamp(op['finished_at'])}",
    ]
    if op["started_at"] and op["finished_at"]:
        lines.append(f"Duration    {human_duration(op['finished_at'] - op['started_at'])}")
    lines += [
        "",
        f"Items       {op['total_items']:,} planned · {op['done_items']:,} done · "
        f"{op['skipped_items']:,} skipped · {op['failed_items']:,} failed",
        f"Data moved  {human_size(op['done_bytes'])}",
        f"Space freed {human_size(op['freed_bytes'])}",
    ]
    if op["message"]:
        lines += ["", f"Note        {op['message']}"]
    failed = history.items(op_id, status="failed", limit=200)
    if failed:
        lines += ["", "Items that failed (first 200):"]
        lines += [f"  - {it['src']}: {it['detail']}" for it in failed]
    return "\n".join(lines) + "\n"


def save_operation_report(history: HistoryStore, op_id: int, path: str) -> None:
    Path(path).write_text(operation_report_text(history, op_id), encoding="utf-8")


def optimization_report_text(store: Optional[ScanStore], history: HistoryStore) -> str:
    """The storage optimization report shown after a clean-up: what was found, what was reclaimed."""
    life = history.lifetime_stats()
    lines = [f"{APP_NAME} — storage optimization report", TAGLINE, f"Created {_stamp(time.time())}", ""]
    if store is not None and store.get_meta("finished") is not None:
        t = store.totals()
        lines += [
            "Last scan",
            f"  Files compared       {t['files']:,} ({human_size(t['bytes'])})",
            f"    in Source A        {t['files_a']:,} ({human_size(t['bytes_a'])})",
            f"    in Source B        {t['files_b']:,} ({human_size(t['bytes_b'])})",
            f"  Duplicate groups     {t['groups']:,}",
            f"  Redundant copies     {t['redundant_files']:,}",
            f"  Could be reclaimed   {human_size(t['recoverable_bytes'])}",
            "",
        ]
    lines += [
        "Since you started using Reclaim",
        f"  Operations run       {life['operations']:,}",
        f"  Duplicates removed   {life['files_deleted']:,}",
        f"  Files merged         {life['files_merged']:,}",
        f"  Space reclaimed      {human_size(life['freed_bytes'])}",
    ]
    return "\n".join(lines) + "\n"
