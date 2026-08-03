#define MyAppName "Plus One Tally Extractor"
#define MyAppVersion "2.0"
#define MyAppPublisher "Plus One Management"
#define MyAppExeName "TallyExtractor.exe"

[Setup]
AppId={{D9A81B5E-379D-42A9-B762-9C8D67F12345}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\Plus One Tally Extractor 2.0
DefaultGroupName={#MyAppName} 2.0
OutputDir=D:\1.Plus One management\Extractor 2.0\release_build
OutputBaseFilename=PlusOne_Tally_Extractor_2.0_Setup
; SetupIconFile=D:\1.Plus One management\Extractor 2.0\icon.ico
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "D:\1.Plus One management\Extractor 2.0\dist\TallyExtractor\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\1.Plus One management\Extractor 2.0\dist\TallyExtractor\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "logs\*"
Source: "D:\1.Plus One management\Extractor 2.0\config\*"; DestDir: "{app}\config"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName} 2.0"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName} 2.0"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
