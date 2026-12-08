#define MyAppName "VinaLab Light"
#ifndef MyAppVersion
#define MyAppVersion "1.2.0"
#endif
#define MyAppExeName "VinaLab.exe"
#ifndef MyDistDir
#define MyDistDir "..\..\dist"
#endif

[Setup]
AppId={{B8F4DFE2-68B9-4A44-8D84-67EFAE1CF4E9}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Adriano Marques Goncalves - UNIARA
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=..\..\artifacts
OutputBaseFilename=VinaLab-Light-{#MyAppVersion}-windows-x64-setup
SetupIconFile=..\..\ui\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "{#MyDistDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyDistDir}\tools\protonation\*"; DestDir: "{app}\tools\protonation"; Flags: ignoreversion recursesubdirs skipifsourcedoesntexist
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\VERSION"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\RELEASE_NOTES_{#MyAppVersion}.md"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
