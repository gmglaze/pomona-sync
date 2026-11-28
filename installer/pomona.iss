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
; a silent update started by Pomona itself (/RELAUNCH=1) reopens the app when it is done
Filename: "{app}\Pomona.exe"; Flags: nowait; Check: IsRelaunch

[Code]
function IsRelaunch(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function AppleDeviceServicePresent(): Boolean;
var
  Names: TArrayOfString;
  I: Integer;
begin
  { iTunes or Apple Mobile Device Support installed from Apple's site register a classic Windows service }
  Result := RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\Apple Mobile Device Service') or
            RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\AppleMobileDeviceService');
  if Result then Exit;
  { the Microsoft Store versions of iTunes and Apple Devices carry the service inside their app package }
  if RegGetSubkeyNames(HKCU, 'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages', Names) then
    for I := 0 to GetArrayLength(Names) - 1 do
      if (Pos('AppleInc.iTunes', Names[I]) = 1) or (Pos('AppleInc.AppleDevices', Names[I]) = 1) or
         (Pos('AppleInc.AppleMobileDeviceSupport', Names[I]) = 1) then
      begin
        Result := True;
        Exit;
      end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpReady) and not AppleDeviceServicePresent() then
    MsgBox('Setup could not find iTunes or the Apple Devices app on this computer. Pomona talks to your device through ' +
           'Apple Mobile Device Service, which comes with either of them.' + #13#10#13#10 +
           'If one of them is installed, you can ignore this. Otherwise you can finish installing Pomona now and add ' +
           'iTunes or Apple Devices (Microsoft Store) afterwards.',
           mbInformation, MB_OK);
end;
