; The installer for Windows (Inno Setup 6). It makes only the FIRST installation: it puts the release folder (launcher, current.json,
; versions\<version>\) into the user's own program folder. Updates after that are done by the app itself (CLAUDE.md "Updates"), which writes
; into the same folder: that is why this installs per user, without administrator rights.
; Built by packaging/installer/build.py (it passes AppVersion, VersionNumber, SourceDir, IconFile, PlainIconFile and OutputDir).

#ifndef AppVersion
  #error AppVersion is missing: build with packaging/installer/build.py
#endif

#define AppName "LabOrchestra"
; only the shortcuts say what the program is: the dashboard (a web app) may be in the same menu as "LabOrchestra"
#define ShortcutName "LabOrchestra Server"
#define AppExe "LabOrchestra.exe"

[Setup]
AppId={{FAFA3C21-E6DD-465F-B23A-87BECA496731}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=LabOrchestra
AppPublisherURL=https://laborchestra.com
AppSupportURL=https://github.com/stephtr/LabOrchestra/issues
VersionInfoVersion={#VersionNumber}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} setup

; per user, no administrator rights: the updater must be able to write here without asking
PrivilegesRequired=lowest
; the folder keeps the short name: no space in the path
DefaultDirName={autopf}\LabOrchestra
DisableDirPage=auto
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

OutputDir={#OutputDir}
OutputBaseFilename=LabOrchestra-{#AppVersion}-win-x64-setup
Compression=lzma2/max
SolidCompression=yes

SetupIconFile={#PlainIconFile}
UninstallDisplayIcon={app}\LabOrchestra.ico
UninstallDisplayName={#AppName}
WizardStyle=modern
WizardImageFile=wizard-large.bmp
WizardSmallImageFile=wizard-small.bmp

; a running LabOrchestra (tray app, server) is asked to close, so that its files can be replaced
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked
Name: "preview"; Description: "Also offer &test versions (new things earlier, more bugs)"; GroupDescription: "Updates:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; the plain logo for the uninstall entry, the server icon for the shortcuts
Source: "{#PlainIconFile}"; DestDir: "{app}"; DestName: "LabOrchestra.ico"; Flags: ignoreversion
Source: "{#IconFile}"; DestDir: "{app}"; DestName: "LabOrchestra-Server.ico"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#ShortcutName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\LabOrchestra-Server.ico"
Name: "{autodesktop}\{#ShortcutName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\LabOrchestra-Server.ico"; Tasks: desktopicon

[Registry]
; the autostart entry that the app makes itself (its settings): gone with the program
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "LabOrchestra"; Flags: dontcreatekey uninsdeletevalue

[Run]
; the first start asks where recordings and the workspace go
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; the tray app and its server keep their files in use
Filename: "{cmd}"; Parameters: "/C taskkill /F /IM LabOrchestra.exe /IM LabOrchestra.Server.exe"; Flags: runhidden; RunOnceId: "StopLabOrchestra"

[UninstallDelete]
; what updates added: other versions, the staging folder, the pointer to the current version, the installer's hint
Type: filesandordirs; Name: "{app}\versions"
Type: filesandordirs; Name: "{app}\.update"
Type: files; Name: "{app}\current.json"
Type: files; Name: "{app}\install.json"

[Code]
function VersionOfCurrent(): String;
var
  Text: AnsiString;
  Start, Stop: Integer;
begin
  Result := '';
  if LoadStringFromFile(ExpandConstant('{app}\current.json'), Text) then
  begin
    Start := Pos('"version"', Text);
    if Start > 0 then
    begin
      Text := Copy(Text, Start + 9, Length(Text));
      Start := Pos('"', Text);
      if Start > 0 then
      begin
        Text := Copy(Text, Start + 1, Length(Text));
        Stop := Pos('"', Text);
        if Stop > 0 then Result := Copy(Text, 1, Stop - 1);
      end;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Installed: String;
begin
  // ({app} is only known from here on, not in InitializeSetup)
  Result := '';
  Installed := VersionOfCurrent();
  // an installation that has been updated since: this would put its version back to the one of this installer
  if (Installed <> '') and (Installed <> '{#AppVersion}') and not WizardSilent() then
    if MsgBox('LabOrchestra ' + Installed + ' is installed already (the app updates itself).' + #13#10#13#10 +
      'Install version {#AppVersion} over it? Your settings, workspace and recordings stay as they are.',
      mbConfirmation, MB_YESNO) <> IDYES then
      Result := 'Nothing was changed.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Hint: String;
begin
  if CurStep = ssPostInstall then
  begin
    // only a hint for the first start (the settings dialog), never a setting itself
    Hint := ExpandConstant('{app}\install.json');
    if WizardIsTaskSelected('preview') then
      SaveStringToFile(Hint, '{"update_channel": "preview"}' + #10, False)
    else
      DeleteFile(Hint);
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := UninstallSilent() or (MsgBox('Remove {#AppName}?' + #13#10#13#10 +
    'It is stopped first (also a running recording). Your recordings, workspace and settings are not deleted.',
    mbConfirmation, MB_YESNO) = IDYES);
end;
