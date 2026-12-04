; Handstream installer (Inno Setup 7). Built by build.ps1:
;   ISCC.exe /DAppVersion=0.1.0 installer\Handstream.iss
; Installs per-user by default (no admin prompt) into %LOCALAPPDATA%\Programs\Handstream. "Install for
; all users" is offered as an option.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#define AppName "Handstream"
#define AppExe "Handstream.exe"
#define SrcDir "..\dist\Handstream"

[Setup]
AppId={{460CB785-A4AE-4A5C-B73A-48458A068C49}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
AppComments=Mirror and control an iPhone from this PC: over USB, over Wi-Fi, or with AirPlay
AppCopyright=GPL-3.0-or-later
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
DisableReadyPage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
UsePreviousPrivileges=yes
OutputDir=..\releases
OutputBaseFilename={#AppName}-Setup-{#AppVersion}
SetupIconFile=..\handstream\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "startmenu"; Description: "Add Handstream to the Start menu"; GroupDescription: "Shortcuts:"
Name: "startmenu\demo"; Description: "With Handstream demo, to try it with a simulated iPhone"; GroupDescription: "Shortcuts:"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "Shortcuts:"

[InstallDelete]
; the previous version's Python runtime and receiver go, so stale files never mix with new ones
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\uxplay"
Type: filesandordirs; Name: "{app}\licenses"
; a shortcut unticked this time goes, even if an earlier install made it
Type: files; Name: "{autoprograms}\{#AppName}.lnk"; Tasks: not startmenu
Type: files; Name: "{autoprograms}\{#AppName} demo.lnk"; Tasks: not startmenu\demo
Type: files; Name: "{autodesktop}\{#AppName}.lnk"; Tasks: not desktopicon

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; The same AppUserModelID the app gives itself, so pinning it to the taskbar keeps one button.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Mirror and control your iPhone"; AppUserModelID: "Handstream"; Tasks: startmenu
Name: "{autoprograms}\{#AppName} demo"; Filename: "{app}\{#AppExe}"; Parameters: "--demo"; Comment: "Try Handstream with a simulated iPhone"; Tasks: startmenu\demo
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "Handstream"

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; An update from inside the app (handstream\core\updates.py) runs Setup with /SILENT and /RELAUNCH=window
; or /RELAUNCH=tray: the app it closed opens again as it was.
Filename: "{app}\{#AppExe}"; Flags: nowait runasoriginaluser; Check: Relaunch('window')
Filename: "{app}\{#AppExe}"; Parameters: "--tray"; Flags: nowait runasoriginaluser; Check: Relaunch('tray')

[Registry]
; "Start with Windows" (in the app's settings) is one value under the user's own Run key: it goes with the app.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "{#AppName}"; Flags: uninsdeletevalue dontcreatekey

[UninstallDelete]
; GStreamer's list of the receiver's plugins, rebuilt whenever it is missing. Settings and the log stay.
Type: files; Name: "{localappdata}\Handstream\gstreamer-registry.bin"
; installers the app downloaded to update itself
Type: filesandordirs; Name: "{localappdata}\Handstream\updates"

[Code]
function Relaunch(How: String): Boolean;
begin
  Result := WizardSilent and (CompareText(ExpandConstant('{param:RELAUNCH|}'), How) = 0);
end;
