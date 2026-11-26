#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef AppDistDir
  #define AppDistDir "..\dist\GeoTagStudio"
#endif

[Setup]
AppId={{9A3BF65E-F5F8-4BC8-A2A7-2D90B6B762D4}
AppName=GeoTag Studio
AppVersion={#AppVersion}
AppPublisher=GeoTag Studio
DefaultDirName={autopf}\GeoTag Studio
DefaultGroupName=GeoTag Studio
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
UsePreviousAppDir=yes
UninstallDisplayIcon={app}\GeoTagStudio.exe
OutputDir=..\dist
OutputBaseFilename=GeoTagStudio-Setup
SetupIconFile=..\resources\icons\geotag-studio.ico
LicenseFile=..\resources\licenses\THIRD_PARTY_NOTICES.txt
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
Uninstallable=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: checkedonce

[Files]
Source: "{#AppDistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\GeoTag Studio"; Filename: "{app}\GeoTagStudio.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\GeoTag Studio"; Filename: "{app}\GeoTagStudio.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\GeoTagStudio.exe"; Description: "Launch GeoTag Studio"; Flags: postinstall nowait skipifsilent

; Deliberately no UninstallDelete entries: user settings, photos, exports, and
; backups are stored outside {app} and are never removed by this installer.
