; Inno Setup 6 — Windows 설치형 만들기
;   iscc packaging\windows\SDI_Monitor.iss
; 미리 dist\SDI_Monitor\ (PyInstaller onedir 결과)가 있어야 한다.

#define MyAppName "SDI 주조정실 출력 감시"
#define MyAppShort "SDI Monitor"
#define MyAppVersion "1.2.3"
#define MyAppExe "SDI_Monitor.exe"
#define MyAppPublisher "울산방송 기술국"

[Setup]
AppId={{8C1B7A54-6E1D-4B2E-9E33-0A6E1D7C4F21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppShort}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; 자동 업데이트 때 이 설치기가 다른 프로그램을 닫거나 다시 띄우지 않는다.
; (앱은 스크립트가 PID로 기다렸다가 이미 스스로 끝난 뒤에 설치된다)
CloseApplications=no
RestartApplications=no
OutputDir=..\..\dist
OutputBaseFilename=SDI_Monitor-Setup-v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\{#MyAppExe}
; v1.2.2 — 설치 마법사·시작 메뉴·바탕화면 바로가기에 앱 아이콘을 쓴다.
SetupIconFile=..\..\packaging\icons\SDI_Monitor.ico
PrivilegesRequired=admin

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면 바로가기 만들기"; GroupDescription: "추가 작업:"; Flags: unchecked

[Files]
Source: "..\..\dist\SDI_Monitor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; IconFilename: "{app}\{#MyAppExe}"; IconIndex: 0
Name: "{group}\{#MyAppName} 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "지금 실행"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExe}"; Parameters: "--self-check"; Description: "설치 점검(자원·라이브러리 확인)"; Flags: postinstall skipifsilent unchecked

[UninstallDelete]
; 설정·클립·이력은 사용자 폴더(%USERPROFILE%\SDI_Monitor_Data)에 있으므로 지우지 않는다.
Type: dirifempty; Name: "{app}"
