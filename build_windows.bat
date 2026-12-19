@echo off
rem Build the portable app and the Windows setup wizard.
rem Pass "installer" to package the existing setup\build\Reclaim.exe only.
setlocal
cd /d "%~dp0"
rem Use the Windows PowerShell modules even when called from PowerShell 7.
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"

if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC for %%I in (ISCC.exe) do set "ISCC=%%~$PATH:I"
if not exist "%ISCC%" (
  echo Install Inno Setup 6.7 or later, or set ISCC to the full path of ISCC.exe.
  exit /b 1
)
if /i "%~1"=="installer" goto :installer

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
python -m PyInstaller --noconfirm --clean --onefile --distpath setup\build --windowed --name Reclaim --icon assets\reclaim.ico ^
  --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.QtQuickWidgets --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.QtWebSockets --exclude-module PySide6.QtWebChannel --exclude-module PySide6.QtBluetooth ^
  --exclude-module PySide6.QtNfc --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtMultimediaWidgets ^
  --exclude-module PySide6.QtSql --exclude-module PySide6.QtTest --exclude-module PySide6.QtPdf ^
  --exclude-module PySide6.QtPdfWidgets --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtCharts ^
  main.py || goto :fail

echo.
powershell -NoProfile -Command "(Get-FileHash setup/build/Reclaim.exe).Hash.ToLower() + '  Reclaim.exe' | Set-Content setup/build/Reclaim.exe.sha256 -Encoding ascii" || goto :fail

:installer
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; if ((Get-FileHash setup/build/Reclaim.exe).Hash -ne (Get-Content setup/build/Reclaim.exe.sha256).Split(' ')[0]) { throw 'Reclaim.exe checksum mismatch' }" || goto :fail
"%ISCC%" "setup\build\Reclaim.iss" || goto :fail
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; (Get-FileHash setup/ReclaimSetup.exe).Hash.ToLower() + '  ReclaimSetup.exe' | Set-Content setup/checksums/ReclaimSetup.exe.sha256 -Encoding ascii" || goto :fail
echo Done. Run setup\ReclaimSetup.exe to install Reclaim.
exit /b 0

:fail
echo.
echo The build did not finish. Scroll up to the first error message.
exit /b 1


