# Reclaim 0.1.0

**Compare. Consolidate. Reclaim.**

Compare two drives or folders by file content. Review matching copies, choose what to keep, and merge files or reclaim space. Reclaim runs locally without an account.

## Run on Windows x64

Extract the ZIP and double-click [setup/Reclaim.exe](setup/Reclaim.exe). This unsigned portable build includes Python and Qt. It opens directly without an installer.

1. Open **Storage** and choose two separate folders as A and B.
2. Start a scan. Review identical files in **Results** and choose the copies to keep.
3. Review the proposed changes before confirming. Use **Smart Merge** to combine files or **History** to inspect operations.

For a first run, try two disposable folders. Scanning reads files. Keep full verification enabled and permanent deletion disabled for the default safeguards. Windows stores app data under `%APPDATA%\Reclaim`.

## Repository layout

```text
Reclaim/
├── assets/                 Application icons
├── docs/                   Original documentation and standalone 0.5 reference
├── reclaim/                Application package
│   ├── core/               Scanning, SHA-256, SQLite, planning and execution
│   └── ui/                 PySide6 windows, pages and shared state
├── setup/                  Reclaim.exe and SHA-256 checksum
├── tests/                  Engine and interface tests
├── tools/                  Demo data, benchmark and icon utilities
├── .gitignore
├── build_windows.bat
├── main.py                 Application entry point
├── README.md
├── requirements-dev.txt
└── requirements.txt
```

## Develop and test

From the repository root in Windows PowerShell with Python 3.10 or later on PATH, run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\python.exe main.py
.\.venv\Scripts\python.exe -m pytest tests
```

Run `build_windows.bat` to rebuild the Windows executable. Close Reclaim first. For GitHub, use the extracted Reclaim directory as the repository root and push with Git. Attach the complete ZIP to a release for users who want a single download.

## Versions and documentation

The [original project guide](docs/original-readme.md) describes features, performance and earlier testing. Its build paths refer to the original folder build. This package uses a single executable in setup.

The [standalone application](docs/standalone/main.py), [status notes](docs/standalone/reclaim-status.md) and [History screenshot](docs/standalone/14_history_files.png) document a separate 0.5 implementation. Both supplied copies of the notes are preserved. That version uses a different interface and history format.

See [build details](docs/BUILD.md) for dependencies and verification.
