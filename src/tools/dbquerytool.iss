#define AppVersion "1.2.7"
#define AppExe "DBQueryTool_" + AppVersion + ".exe"
#ifndef ReleaseDir
  #error Specify ReleaseDir pointing to the extracted release ZIP
#endif
#if GetStringFileInfo(ReleaseDir + "\" + AppExe, "ProductVersion") != AppVersion
  #error The application version does not match the installer
#endif

[Setup]
AppId={{246b189e-8a44-4255-9ae2-24b526ee398f}
AppName=DB Query Tool
AppVersion={#AppVersion}
AppPublisher=DBQueryTool
VersionInfoVersion={#AppVersion}.0
VersionInfoDescription=DB Query Tool 数据库查询工具安装程序
DefaultDirName={localappdata}\Programs\DBQueryTool
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
SetupIconFile=..\assets\dbquerytool.ico
UninstallDisplayIcon={app}\{#AppExe}
OutputBaseFilename=DBQueryTool_{#AppVersion}_Setup_x64
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"

[Files]
Source: "{#ReleaseDir}\*"; DestDir: "{app}"; Excludes: "\data\*,*.log,*.bak"; Flags: ignoreversion recursesubdirs

[Dirs]
Name: "{app}\drivers\Oracle"

[InstallDelete]
Type: files; Name: "{app}\DBQueryTool_1.2.5.exe"; Check: FileExists(ExpandConstant('{app}\unins000.dat'))
Type: files; Name: "{app}\DBQueryTool_1.2.6.exe"; Check: FileExists(ExpandConstant('{app}\unins000.dat'))

[Icons]
Name: "{userprograms}\DB Query Tool"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{userdesktop}\DB Query Tool"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "启动 DB Query Tool"; WorkingDir: "{app}"; Flags: postinstall nowait skipifsilent

[Code]
function RunningMessage: String;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\data\.instance.lock')) then
    Result := '请先保存工作并退出 DB Query Tool。若上次异常退出，请先重新打开软件并正常退出。';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := RunningMessage;
  if (Result = '') and (FileExists(ExpandConstant('{app}\{#AppExe}')) or
     FileExists(ExpandConstant('{app}\DBQueryTool_1.2.6.exe')) or
     FileExists(ExpandConstant('{app}\DBQueryTool_1.2.5.exe'))) and
     not FileExists(ExpandConstant('{app}\unins000.dat')) then
    Result := '该目录已有免安装版程序，请选择其他安装目录。';
end;

function InitializeUninstall: Boolean;
var
  WarningText: String;
begin
  WarningText := RunningMessage;
  Result := WarningText = '';
  if not Result then
    SuppressibleMsgBox(WarningText, mbError, MB_OK, IDOK);
end;
