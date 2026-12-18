; Inno Setup 6 script: wraps dist\PiManager into a normal Windows installer with a Start menu entry
; and an uninstaller. Built by packaging\build.bat. User data (%LOCALAPPDATA%\PiManager) is kept on uninstall.
#define AppName "Raspberry Pi Provisioning Manager"
#define AppVersion "1.0.0"
#define AppExe "PiManager.exe"

[Setup]
AppId={{6B7C2E0A-4F1D-4C8E-9B3A-2D5E8F1A7C40}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=TI3 Stage Onderzoek
DefaultDirName={autopf}\PiManager
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=PiManager-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\PiManager\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent
