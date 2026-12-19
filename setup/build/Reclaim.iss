; Build with Inno Setup 6.7 or later. All input paths are relative to this file.
#define AppVersion "0.1.0"

[Setup]
AppId={{E0256A9F-C07A-492C-9151-FC10BAEBEB90}
AppName=Reclaim
AppVersion={#AppVersion}
AppPublisher=infler6
VersionInfoVersion={#AppVersion}.0
VersionInfoDescription=Reclaim Setup
VersionInfoCopyright=Copyright (c) 2026 infler6
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Reclaim
DisableDirPage=no
DisableProgramGroupPage=yes
DisableWelcomePage=no
WizardStyle=modern
SetupIconFile=..\..\assets\reclaim.ico
WizardImageFile=..\..\assets\setup-panel.png
WizardSmallImageFile=..\..\assets\reclaim.png
LicenseFile=..\..\LICENSE.txt
UninstallDisplayIcon={app}\Reclaim.exe
OutputDir=..
OutputBaseFilename=ReclaimSetup
Compression=lzma2

[Messages]
WelcomeLabel2=This wizard will install [name/ver] for your Windows account.%n%nReclaim compares folders and helps you review duplicate files. This preview has known issues with merging files. Use disposable folders for testing.
WizardLicense=MIT License Agreement
LicenseLabel3=Read the MIT License for Reclaim. To continue, select "I accept the agreement" and click Next.
FinishedLabel=Reclaim is installed. Open it from the Start menu whenever you need it.%n%nYou can now delete ReclaimSetup.exe. Windows keeps the installed copy in the folder you selected.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "Reclaim.exe"; DestDir: "{app}"; Flags: ignoreversion nocompression
Source: "..\..\LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\docs\licenses\*.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Reclaim"; Filename: "{app}\Reclaim.exe"; WorkingDir: "{app}"; AppUserModelID: "reclaim.app"
Name: "{userdesktop}\Reclaim"; Filename: "{app}\Reclaim.exe"; WorkingDir: "{app}"; AppUserModelID: "reclaim.app"; Tasks: desktopicon

[Run]
Filename: "{app}\Reclaim.exe"; Description: "Launch Reclaim"; Flags: nowait postinstall unchecked skipifsilent

[Code]
function InitializeSetup(): Boolean;
begin
  { Every install must show the license and receive an explicit choice. }
  Result := not WizardSilent;
  if not Result then
    Log('Run ReclaimSetup.exe interactively to review and accept the MIT License.');
end;
