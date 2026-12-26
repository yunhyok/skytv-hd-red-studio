#define MyAppName "SKYTV HD RED Studio"
; The release workflow passes the version of src/skytv/__init__.py with /DMyAppVersion=x.y.z
#ifndef MyAppVersion
  #define MyAppVersion "1.2.0"
#endif
#define MyAppPublisher "yunhyok"
#define MyAppURL "https://github.com/yunhyok/skytv-hd-red-studio"
#define MyAppExeName "SkyTvHdRedStudio.exe"
#define MyAppAumid "yunhyok.SkyTvHdRedStudio"
; Must match __instance_mutex__ in src/skytv/__init__.py
#define MyAppMutex "SkyTvHdRedStudio_Running"

[Setup]
AppId={{8F4C7B2E-5D91-4A3E-B8C2-7190E4A5D312}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
; Refuse to install/uninstall over a running copy (it may be recording)
AppMutex={#MyAppMutex}
VersionInfoVersion={#MyAppVersion}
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
Name: "driver"; Description: "SKYTV HD RED Windows 11 64-bit BDA 드라이버 등록 및 설치 (v6.0.103.2, 제조사 서명)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 아이콘 만들기"; GroupDescription: "추가 작업:"

[Files]
Source: "..\dist\SkyTvHdRedStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: app
Source: "..\driver\*"; DestDir: "{app}\driver"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: app

[UninstallDelete]
Type: files; Name: "{app}\driver\last_install_result.txt"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "{#MyAppAumid}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; AppUserModelID: "{#MyAppAumid}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} 실행"; Flags: nowait postinstall skipifsilent

[Code]
function IsSkyTvDriverAlreadyInstalled(): Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\drivers\skytvhdred.sys'));
end;

procedure InitializeWizard();
begin
  { /TYPE= or /COMPONENTS= on the command line is an explicit choice: leave it alone }
  if (ExpandConstant('{param:TYPE|}') <> '') or (ExpandConstant('{param:COMPONENTS|}') <> '') then
    Exit;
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

{ The driver is installed here instead of in [Run] so that a failure is reported:
  a [Run] entry ignores the exit code and Setup would end with "completed" either way. }
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Started: Boolean;
begin
  if (CurStep <> ssPostInstall) or (not WizardIsComponentSelected('driver')) then
    Exit;
  WizardForm.StatusLabel.Caption := '드라이버 등록 중... Windows 보안 창이 나타나면 [설치]를 선택하십시오.';
  Started := Exec('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\driver\Install-SkyTvDriver.ps1') + '" -Action Install',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if not Started then
    ResultCode := -1;
  Log('SKYTV driver installation exit code: ' + IntToStr(ResultCode));
  SaveStringToFile(ExpandConstant('{app}\driver\last_install_result.txt'), IntToStr(ResultCode), False);
  if ResultCode <> 0 then
    SuppressibleMsgBox(
      '드라이버 설치를 완료하지 못했습니다 (종료 코드 ' + IntToStr(ResultCode) + ').' + #13#10 + #13#10 +
      '프로그램은 정상 설치되었습니다. 프로그램의 [드라이버 관리] 메뉴에서 다시 설치할 수 있습니다.',
      mbError, MB_OK, IDOK);
end;
