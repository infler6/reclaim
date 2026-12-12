# Reclaim

**Compare. Consolidate. Reclaim.**

Reclaim is a local-first storage management app. You pick two places (whole drives or single folders), it finds every file that exists in both by comparing what is *inside* the files, and then you decide what to keep, merge, or remove. It is not a duplicate finder that deletes things in bulk: nothing changes until you have reviewed exactly what will happen, and every step is checked against the disk again right before it runs.

It works fully offline. No account, no network, no telemetry.

## Run it

You need Windows, macOS or Linux with **Python 3.10 or newer**.

```
pip install -r requirements.txt
python main.py
```

## Try it on throwaway files first

```
python tools/make_demo_data.py
```

This writes two folders of realistic duplicates (photos, a video, music, documents, an archive) to `./reclaim-demo`. Choose them as Source A and Source B in Reclaim and scan. Doing a first delete and a first merge on these folders is the safest way to learn how everything behaves before pointing it at real data.

## How it works

| Page | What you do |
|---|---|
| **Overview** | See where you are in Compare → Consolidate → Reclaim, how much space can come back, how it splits across the two sources, and how full each drive is. **Save report…** writes a plain-text storage optimization report. |
| **Storage** | Choose Source A and Source B from detected drives (name, type, capacity, free space; USB, SD, external, network) or any folder. Plugging in a drive shows up on its own. Overlapping selections are refused. |
| **Scan** | Watch the scan live: files discovered and checked, current folder, duplicates found, space that can be recovered, time left. Pause, resume or cancel at any time. |
| **Results** | Browse groups of identical files with a preview and where each copy lives (blue **A**, orange **B**). Search, sort, filter. Pick the copy to keep in each group, or apply a rule to many at once ("keep Source A", "keep newest"…). Skip anything you are unsure about. |
| **Smart Merge** | Combine both sources into one folder with a single copy of every file, every unique file kept, optionally the original folder structure, by copying or moving. |
| **History** | Every operation with its full list of items. Resume what was interrupted, retry what failed, export a report. |
| **Settings** | Light, dark or system theme, scan filters, how strictly files are re-verified, and permanent deletion (off). |

## What keeps your files safe

- **Scanning is read-only.** It cannot change a file.
- **Content decides, not names.** Same size, same first and last 64 KiB, then the full **SHA-256** of the whole file. Two files named alike with different content are never duplicates; two files named differently with identical content are.
- **You review before anything changes.** Deleting and merging both show a plan first (what, how many, how much space, anything that will be left alone) and need an explicit confirmation.
- **At least one verified copy always remains.** A group can never lose its last kept copy. By default the kept copy is read and hashed again immediately before its twin is removed (Settings has a faster check that compares size and modified time instead).
- **Changed since the scan? Left alone.** Files modified or missing since the scan are skipped and reported.
- **Recycle Bin / Trash first.** Deletions go to the Recycle Bin (macOS and Linux Trash), so they can be restored. Where a drive has none (USB sticks, network shares), Reclaim says so and leaves the files untouched unless you have switched on permanent deletion in Settings and ticked an extra acknowledgement.
- **Never overwrites.** A merge writes to a temporary file, flushes it to disk, reads it back and compares, and only then moves it into place without replacing anything. A file with the same path but different content gets a new name.
- **Move is copy, verify, then delete.** The original is removed only after the copy is verified.
- **Interruptions are survivable.** Unplugging a drive, closing the app or a power cut leaves a recorded, resumable operation in History instead of a half-finished mess.
- **The two sources cannot overlap,** and a merge destination cannot be inside either source.

## Performance

Measured with `python tools/benchmark_store.py 3000000` (synthetic scan of 3 million files, about a quarter of them duplicates; Linux sandbox, so a real disk will be the limit when scanning):

| | 3 million files |
|---|---|
| Show any page of results, in any sort order | under 15 ms |
| Search by file name or folder | about 1 s |
| Overview totals | 0.6 s |
| Full dashboard analytics (runs in the background) | 3 s |
| Forget 24,000 deleted files and refresh their groups (background) | 3.4 s |
| Memory of the process | about 64 MB |
| Scan database on disk | 1.2 GB |

The results table only ever loads the rows you can see. Hashing streams through one reusable 1 MiB buffer per worker, so a 100 GB file costs the same memory as a 1 MB one. File hashes are remembered between scans (path, size, modified time), which makes rescans much faster. That cache only speeds up scanning: by default every file involved is read and hashed again before anything is changed.

## What has and has not been verified

Verified by automated tests (156 pass and 1 is skipped on this platform; run `python -m pytest`):

- the scan engine, duplicate detection, the cache, pause / resume / cancel;
- every delete and merge rule above, including interruption and resume, changed and vanished files, failed copies, and cross-drive moves;
- the interface, driven end to end headlessly: scan, choose, review, delete to the Trash, merge, History, resume;
- the dashboard numbers against an independent count, and CSV/text reports;
- file names that try to be commands or spreadsheet formulas, damaged settings and database files, and a static check that no part of the app imports a network module.

**Not verified: anything that only runs on Windows.** It was written and tested on Linux. These parts were written carefully from documentation but have never run on a real Windows machine: drive detection and drive types (including the PowerShell lookup), the Recycle Bin call, very long paths, hidden / system / online-only (OneDrive) file attributes, "show in folder", USB hot-plug, and the PyInstaller build. If something looks wrong on Windows, it is most likely in one of these. Please do the demo-folder run above before using real data, and tell me what you see.

Also not tested: macOS, and scans of real multi-terabyte drives.

## Where things are kept

Settings, history, the saved file fingerprints and the logs live in one folder: `%APPDATA%\Reclaim` on Windows, `~/Library/Application Support/Reclaim` on macOS, `~/.local/share/reclaim` on Linux (Settings → Your data opens it). They hold file paths and hashes, never file contents. Exported CSV files put an apostrophe in front of any file name that begins with `=`, `+`, `-` or `@`, so a spreadsheet cannot mistake a file name for a formula.

## Project layout

```
main.py                  start the app
reclaim/core/            the engine, no UI: devices, scanner, hasher, store (SQLite), decisions,
                         planner, executor, trash, history, analytics, report
reclaim/ui/              PySide6 interface: state (the one place pages talk to), theme, widgets,
                         charts, dialogs, and pages/ for the seven screens
tests/                   pytest, one file per roadmap phase
tools/                   make_demo_data.py, benchmark_store.py, make_icon.py
build_windows.bat        builds dist\Reclaim\Reclaim.exe with PyInstaller
```

## Build a Windows app

Run `build_windows.bat` from this folder (needs Python 3.10+). It produces `dist\Reclaim\Reclaim.exe`, a folder you can copy anywhere. Qt's networking modules are left out of the package.

## Changing the name

"Reclaim" is a working name. Change `APP_NAME` in `reclaim/__init__.py` and the window, sidebar, reports and data folder follow.

## Development

```
pip install -r requirements-dev.txt
python -m pytest
```
