; Inno Setup 6 script: wraps dist\PiManager into a normal Windows installer with a Start menu entry
; and an uninstaller. The last page asks whether to put a shortcut on the desktop and whether to start the app.
; Built by packaging\build.bat. User data (%LOCALAPPDATA%\PiManager) is kept on uninstall.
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

[Files]
Source: "..\dist\PiManager\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"

[Run]
; Both are checkboxes on the last page of the installer, after the files are installed.
; The desktop shortcut is made here (not in [Icons]) so the question comes after installing.
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{autodesktop}\{#AppName}.lnk'); $s.TargetPath = '{app}\{#AppExe}'; $s.WorkingDirectory = '{app}'; $s.Save()"""; Description: "Put a shortcut to {#AppName} on the desktop"; Flags: postinstall runhidden runascurrentuser skipifsilent
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{autodesktop}\{#AppName}.lnk"
