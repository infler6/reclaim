# Reclaim 0.1.0

**Compare. Consolidate. Reclaim.**

Compare two drives or folders by file content. Review matching copies, choose what to keep, and merge files or reclaim space. Reclaim runs locally without an account.

## Install on Windows x64

Download [ReclaimSetup.exe](setup/ReclaimSetup.exe) and double-click it. The wizard includes the application, Python, Qt and the [MIT License](LICENSE.txt). This preview is unsigned.

1. Read the MIT License and choose **I accept the agreement** to continue.
2. Choose an installation folder. The default is `%LOCALAPPDATA%\Programs\Reclaim`.
3. Choose whether to create a desktop shortcut, then select **Install**.
4. Select **Finish** and open **Reclaim** from the Start menu.

You can delete the downloaded `ReclaimSetup.exe` after installation. The shortcuts point to the installed `Reclaim.exe`. To uninstall, open **Settings → Apps → Installed apps → Reclaim → Uninstall**.

The [portable build](setup/Reclaim.exe) also runs directly. Keep that file if you use it without installing.

## First run

**Preview limitation** — Windows tests found merge failures. Use disposable test folders while evaluating this version. See the [test results](docs/BUILD.md#known-limitations).

1. Open **Storage** and choose two separate folders as A and B.
2. Start a scan. Review identical files in **Results** and choose the copies to keep.
3. Review the proposed changes before confirming. Use **Smart Merge** to combine files or **History** to inspect operations.

Scanning reads files. Keep full verification enabled and permanent deletion disabled for the default safeguards. Windows stores app data under `%APPDATA%\Reclaim`.

## Repository layout

```text
Reclaim/
├── assets/                 Application icons
├── docs/                   Original documentation and standalone 0.5 reference
├── reclaim/                Application package
│   ├── core/               Scanning, SHA-256, SQLite, planning and execution
│   └── ui/                 PySide6 windows, pages and shared state
├── setup/                  Windows wizard, portable application and checksums
│   ├── ReclaimSetup.exe    Installer
│   ├── Reclaim.iss         Inno Setup script
│   └── Reclaim.exe         Portable app and installer payload
├── tests/                  Engine and interface tests
├── tools/                  Demo data, benchmark and icon utilities
├── .gitignore
├── build_windows.bat
├── LICENSE.txt             MIT License for Reclaim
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

Run `build_windows.bat` with Python and Inno Setup available to build both Windows executables. See [Windows build instructions](docs/BUILD.md) for the prerequisites and the installer-only build.

## Versions and documentation

The [original project guide](docs/original-readme.md) describes features, performance and earlier testing. Its build paths refer to the original folder build.

The [standalone application](docs/standalone/main.py), [status notes](docs/standalone/reclaim-status.md) and [History screenshot](docs/standalone/14_history_files.png) document a separate 0.5 implementation. Both supplied copies of the notes are preserved. That version uses a different interface and history format.

## License

Reclaim is released under the [MIT License](LICENSE.txt). The installer places a copy of the license next to the installed application. Bundled third-party software has [separate license terms](docs/licenses/NOTICE.txt).
