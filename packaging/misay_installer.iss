; Inno Setup script for Misay 小米遥控器语音桥 (clean installer, no proprietary blobs)
#define MyAppName "Misay 小米遥控器语音桥"
#ifndef MyAppVersion
  #define MyAppVersion "1.2.0"
#endif
#ifndef LangFile
  #define LangFile "compiler:Languages\ChineseSimplified.isl"
#endif
#define MyAppExeName "Misay.exe"

[Setup]
AppId={{8D6E7F2A-31C4-4F92-9A51-7E6B0C4D1120}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Misay
DefaultDirName={autopf}\Misay
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Misay-Setup-{#MyAppVersion}
SetupIconFile=..\resources\misay.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=force

[Languages]
Name: "chinesesimplified"; MessagesFile: "{#LangFile}"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
Source: "..\dist\Misay\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "安装完成后立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM Misay.exe"; Flags: runhidden; RunOnceId: "KillMisay"

[Code]
procedure DeleteMisayScheduledTask();
var
  TaskService, RootFolder: Variant;
begin
  try
    TaskService := CreateOleObject('Schedule.Service');
    TaskService.Connect();
    RootFolder := TaskService.GetFolder('\');
    RootFolder.DeleteTask('MisayRemoteBridge', 0);
  except
    // Task may not exist or Task Scheduler COM may be unavailable.
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM Misay.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  DeleteMisayScheduledTask();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    DeleteMisayScheduledTask();
end;
