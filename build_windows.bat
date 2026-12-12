@echo off
rem Builds a double-clickable Reclaim for Windows: setup\Reclaim.exe
rem It is a portable executable you can copy anywhere; no installer is needed.
rem Needs Python 3.10 or newer from python.org (tick "Add python.exe to PATH" when installing).
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.10 or newer from python.org, tick "Add python.exe to PATH", then run this again.
  exit /b 1
)

if not exist ".venv-build\Scripts\python.exe" (
  python -m venv .venv-build || goto :fail
)
call ".venv-build\Scripts\activate.bat" || goto :fail
python -m pip install --quiet --upgrade pip || goto :fail
python -m pip install --quiet -r requirements.txt pyinstaller || goto :fail
python tools\make_icon.py || goto :fail

rem Reclaim never uses the network, so the Qt parts that could are left out of the package.
python -m PyInstaller --noconfirm --clean --onefile --distpath setup --windowed --name Reclaim --icon assets\reclaim.ico ^
  --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.QtQuickWidgets --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.QtWebSockets --exclude-module PySide6.QtWebChannel --exclude-module PySide6.QtBluetooth ^
  --exclude-module PySide6.QtNfc --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtMultimediaWidgets ^
  --exclude-module PySide6.QtSql --exclude-module PySide6.QtTest --exclude-module PySide6.QtPdf ^
  --exclude-module PySide6.QtPdfWidgets --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtCharts ^
  main.py || goto :fail

echo.
powershell -NoProfile -Command "(Get-FileHash setup/Reclaim.exe).Hash.ToLower() + '  Reclaim.exe' | Set-Content setup/Reclaim.exe.sha256 -Encoding ascii" || goto :fail
echo Done. Open setup\Reclaim.exe
exit /b 0

:fail
echo.
echo The build did not finish. Scroll up to the first error message.
exit /b 1


