# Reclaim — status (version 0.5, simple + preview + rename + history)

**Version:** 0.5 · one file, `main.py` (about 2,740 lines) · Python 3.10+ · PySide6 only · run with `python main.py` · Windows app via `build_windows.bat` (PyInstaller, output `dist\Reclaim\Reclaim.exe`)

**What it is:** compare two folders (or whole drives), see both copies of each match side by side, then pick one of two options. Tagline: *Compare. Consolidate. Reclaim.*

## 0.5 (latest): History side panel
The user asked for a simple history, shown after every deletion and comparison, behind its own side toggle.
- **History** toggle (top right) slides a panel over the right side of the window. It closes with Close, the toggle again, or Esc.
- Lists every compare, delete, merge and rename in plain words, newest first, grouped by Today / Yesterday / date.
- A deletion says how many copies went to the Recycle Bin, from which folder and which folder's copies stayed. It gives a before/after size ("Folder B went from 1.2 GB to 1.1 GB") and a reminder to empty the Recycle Bin. Links: **Show the files** (expands the list) and **Open the Recycle Bin**.
- A merge says how many files were copied and where, with an **Open the folder** link. Renames and Undo are listed too.
- Files left alone are shown in red with their reasons.
- The panel opens by itself after every delete or merge.
- Saved in `%LOCALAPPDATA%\Reclaim\history.json`. Keeps 300 entries and 2,000 file names per entry. A damaged file is set aside and a new one started; if it can't be saved, work carries on. **Clear** asks first and never touches files.
- When both folders have the same name (e.g. two "Pictures"), the folder above is added so they can be told apart.

## Bug fixed in 0.5 (present since 0.3)
- On some starts, the first previews froze on "Loading the preview…" (seen with two PDFs). Reclaim could then also hang when closed. The cause was a PySide6 deadlock when two background threads used a Qt image setting for the first time at once.
- Fix: everything the preview threads use is set up once on the main thread at start-up; background code uses full Qt enum names; previews are made one at a time.
- Reproduced in 5 of 12 fresh starts before the fix, and 0 of 24 after. A permanent test of 8 fresh starts fails on the old code.

## Build script change
The user built the Windows app (`build`, `dist`, `Reclaim.spec` now in their folder). `build_windows.bat` used to leave out Qt Multimedia and Qt Pdf, which would turn video and PDF previews into icons in the .exe. Both are now kept in. QtNetwork and the others stay out; Qt Multimedia doesn't need QtNetwork. The .exe must be rebuilt to get 0.4/0.5 features.

## Earlier
- **0.4 rename:** in "Same name, different content", Rename… next to each name. Suggested name with the file's date; ending locked; Windows name rules; never replaces a file; notice with Undo.
- **0.3 preview:** A | B side by side with a preview, name, folder, size, date, Open, Show in folder; green Same content / red Different content verdict (SHA-256, never names); two tabs; tick boxes to keep both copies; Open disabled for programs and scripts.
- **0.2 core:** read-only compare (size, then the first 64 KiB, then SHA-256; skips hidden and system files, links, online-only OneDrive files and system folders). Merge into A, B or a new folder (copy, verify, never replace). Delete duplicates to the Recycle Bin only (`QFile.moveToTrash`), with the kept copy re-hashed first.

## Verification (0.5)
- 109 automated tests pass (kept outside the delivered file), including History recording, saving, damaged file, clear, the panel and links, safe display of odd file names, and the freeze test.
- Deliberately broken versions of the History parts each make tests fail.
- Screenshots reviewed: panel after compare and delete, expanded file list.
- `main.py` and `build_windows.bat` on the user's PC were checked unchanged before replacing, then verified byte for byte. Their `commandline`, `build`, `dist`, `.venv-build` and `Reclaim.spec` were left untouched.
- **Not yet confirmed on Windows:** the History panel, the Open the Recycle Bin link, renaming, video previews and the rebuilt .exe.

## Next task
The user runs `python main.py`, opens History after a compare and a delete, and rebuilds the .exe with `build_windows.bat` if they want the new version as an app.
