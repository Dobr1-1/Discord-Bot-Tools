#define MyAppName "Discord Bot Tools"
#define MyAppVersion "1.3.0"
#define MyAppPublisher "Discord Bot Tools"
#define MyAppExeName "DiscordBotTools.exe"

[Setup]
AppId={{8EBC4F31-53D6-4D26-9E2C-0B35BFB72C13}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\Discord Bot Tools
DefaultGroupName={#MyAppName}
OutputDir=dist
OutputBaseFilename=DiscordBotTools-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
CloseApplications=yes
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\{#MyAppExeName}

[Files]
Source: "dist\DiscordBotTools.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "monitor_agent.py"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "README_RU.md"; DestDir: "{app}\tools"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительные значки:"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Запустить {#MyAppName}"; Flags: nowait postinstall
