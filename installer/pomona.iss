; Pomona installer (Inno Setup 6). Built by .github/workflows/release.yml:
;   ISCC.exe /DAppVersion=1.0.0 /DSourceDir=dist\Pomona installer\pomona.iss
; Per-user install, no administrator rights needed. User data in %LOCALAPPDATA%\Pomona is never touched by
; install, update or uninstall.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Pomona"
#endif

[Setup]
AppId={{6E0B3B54-6D5C-4C55-9E57-6A1E5B2F7C11}
AppName=Pomona
AppVersion={#AppVersion}
AppVerName=Pomona {#AppVersion}
AppPublisher=The Pomona authors
AppPublisherURL=https://github.com/gmglaze/pomona-sync
AppSupportURL=https://github.com/gmglaze/pomona-sync/issues
DefaultDirName={localappdata}\Programs\Pomona
DefaultGroupName=Pomona
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Pomona-Setup
SetupIconFile=..\pomona\ui\pomona.ico
UninstallDisplayIcon={app}\Pomona.exe
LicenseFile=..\LICENSE
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "sendto"; Description: "Add Pomona to Explorer's Send to menu (right-click an album folder)"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Pomona"; Filename: "{app}\Pomona.exe"; AppUserModelID: "Pomona.MusicSync"
Name: "{userdesktop}\Pomona"; Filename: "{app}\Pomona.exe"; AppUserModelID: "Pomona.MusicSync"; Tasks: desktopicon
Name: "{usersendto}\Pomona"; Filename: "{app}\Pomona.exe"; Tasks: sendto

[Run]
Filename: "{app}\Pomona.exe"; Description: "Open Pomona"; Flags: nowait postinstall skipifsilent

[Code]
function AppleDeviceServicePresent(): Boolean;
begin
  Result := RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\Apple Mobile Device Service');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpReady) and not AppleDeviceServicePresent() then
    MsgBox('Pomona talks to your device through Apple Mobile Device Service, which is installed with iTunes or the ' +
           'Apple Devices app. It isn''t on this computer yet.' + #13#10#13#10 +
           'You can finish installing Pomona now and add iTunes or Apple Devices (Microsoft Store) afterwards.',
           mbInformation, MB_OK);
end;
