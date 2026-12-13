#define AppName "Keyboard Pet"
#define AppVersion "0.1.0"
#define AppPublisher "Keyboard Pet"
#define AppExe "KeyboardPet.exe"

[Setup]
AppId={{D162C3F7-BF14-4B6D-A63B-55F1244984F1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\Keyboard Pet
DefaultGroupName={#AppName}
OutputDir=..\dist\installer
OutputBaseFilename=KeyboardPet-Setup-{#AppVersion}-Windows-x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\dist\KeyboardPet\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"
