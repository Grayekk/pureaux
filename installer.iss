; PureAux - instalator (Inno Setup 6). Wynik: dist\PureAux-Setup.exe
;
;   ISCC.exe /DAppVersion=1.4.0 installer.iss
;
; Najpierw zbuduj aplikacje PyInstallerem do dist\PureAux.
; Instaluje bez uprawnien administratora, w to samo miejsce co install.ps1.

#ifndef AppVersion
  #error Podaj wersje: ISCC.exe /DAppVersion=x.y.z installer.iss
#endif

[Setup]
AppId={{B7C6B0F4-3E0B-4B0E-9C57-6D1F0A5E8C21}
AppName=PureAux
AppVersion={#AppVersion}
AppVerName=PureAux {#AppVersion}
AppPublisher=Grayekk
AppPublisherURL=https://github.com/Grayekk/pureaux
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\PureAux
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
CloseApplications=force
RestartApplications=no
SetupIconFile=ikona.ico
UninstallDisplayIcon={app}\PureAux.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
OutputDir=dist
OutputBaseFilename=PureAux-Setup

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "pl"; MessagesFile: "compiler:Languages\Polish.isl"

[CustomMessages]
en.RemoveSettings=Also delete PureAux settings (devices, volume, filters)?%n%nRecordings in Documents are kept either way.
pl.RemoveSettings=Usunąć też ustawienia PureAux (urządzenia, głośność, filtry)?%n%nNagrania w Dokumentach zostają w obu przypadkach.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; aktualizacja na czysto - bez starych bibliotek
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\PureAux\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\PureAux"; Filename: "{app}\PureAux.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\PureAux"; Filename: "{app}\PureAux.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\PureAux.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,PureAux}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if (Step = usPostUninstall) and DirExists(ExpandConstant('{userappdata}\PureAux')) then
    if SuppressibleMsgBox(CustomMessage('RemoveSettings'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(ExpandConstant('{userappdata}\PureAux'), True, True, True);
end;
