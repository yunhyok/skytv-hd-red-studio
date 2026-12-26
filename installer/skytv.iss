#define MyAppName "SKYTV HD RED Studio"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "yunhyok"
#define MyAppURL "https://github.com/yunhyok/skytv-hd-red-studio"
#define MyAppExeName "SkyTvHdRedStudio.exe"
#define MyAppAumid "yunhyok.SkyTvHdRedStudio"

[Setup]
AppId={{8F4C7B2E-5D91-4A3E-B8C2-7190E4A5D312}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\installer_out
OutputBaseFilename=SkyTvHdRedStudio_Setup_v{#MyAppVersion}_win64
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "app_only"; Description: "전용 TV 프로그램만 설치 (기존 설치된 드라이버 유지 - 권장)"
Name: "full"; Description: "전용 TV 프로그램 + Windows 11 64-bit 드라이버 함께 설치"
Name: "custom"; Description: "사용자 지정 선택 설치"; Flags: iscustom

[Components]
Name: "app"; Description: "SKYTV HD RED Studio 전용 디지털 TV 수신·녹화 애플리케이션"; Types: app_only full custom; Flags: fixed
Name: "driver"; Description: "SKYTV HD RED Windows 11 64-bit WHQL BDA 드라이버 등록 및 설치 (v6.0.103.2)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 아이콘 만들기"; GroupDescription: "추가 작업:"

[Files]
Source: "..\dist\SkyTvHdRedStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: app
Source: "..\driver\*"; DestDir: "{app}\driver"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: app

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "{#MyAppAumid}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "{#MyAppAumid}"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\driver\Install-SkyTvDriver.ps1"" -Action Install"; StatusMsg: "SKYTV HD RED Windows 11 64-bit WHQL 드라이버 등록 중..."; Flags: runhidden waituntilterminated; Components: driver
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} 실행"; Flags: nowait postinstall skipifsilent

[Code]
function IsSkyTvDriverAlreadyInstalled(): Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\drivers\skytvhdred.sys'));
end;

procedure InitializeWizard();
begin
  { 기존 드라이버가 이미 설치된 PC에서는 애플리케이션만 설치하도록 기본 선택 }
  if IsSkyTvDriverAlreadyInstalled() then
  begin
    WizardForm.TypesCombo.ItemIndex := 0; { app_only }
    WizardForm.TypesCombo.OnChange(WizardForm.TypesCombo);
  end
  else
  begin
    WizardForm.TypesCombo.ItemIndex := 1; { full }
    WizardForm.TypesCombo.OnChange(WizardForm.TypesCombo);
  end;
end;
