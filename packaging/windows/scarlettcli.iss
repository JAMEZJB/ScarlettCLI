; SPDX-License-Identifier: GPL-2.0-only
; Inno Setup script for the Scarlett CLI double-click installer (built by packaging/build.py).
; Installs for the current user only (no administrator rights), into %LOCALAPPDATA%\Programs\scarlettcli,
; and adds that folder to the user's PATH so "scarlettcli" works in any new terminal. Uninstall removes both.
; Pass /DAppVersion=..., /DSourceDir=<the PyInstaller folder> and /DOutputDir=... on the command line.

#ifndef AppVersion
  #error AppVersion is required
#endif

[Setup]
AppId={{6F0B5F43-5A55-4C1E-9C55-2D0E5C8C4B71}
AppName=Scarlett CLI
AppVersion={#AppVersion}
AppPublisher=Scarlett CLI
AppPublisherURL=https://github.com/JAMEZJB/ScarlettCLI
AppSupportURL=https://github.com/JAMEZJB/ScarlettCLI/issues
DefaultDirName={localappdata}\Programs\scarlettcli
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes
LicenseFile={#SourceDir}\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=ScarlettCLI-Windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=Scarlett CLI

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
    ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}'))

[Messages]
FinishedLabel=Scarlett CLI is installed. Open a new terminal and run:%n%n    scarlettcli doctor%n%nFocusrite Control 2 must be closed while scarlettcli runs.

[Code]
function PathHas(Paths, Dir: string): Boolean;
begin
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') > 0;
end;

function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    Paths := '';
  Result := not PathHas(Paths, Dir);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Paths, Dir: string;
  P: Integer;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    exit;
  Dir := ExpandConstant('{app}');
  P := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';');
  if P = 0 then
    exit;
  { P is 1-based in ';' + Paths + ';', so the entry starts at P in Paths, with its ';' before it (if any) at P - 1 }
  if P > 1 then
    Delete(Paths, P - 1, Length(Dir) + 1)
  else
    Delete(Paths, 1, Length(Dir) + 1);
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths);
end;
