[Setup]
AppId=de.appcreation.mobileslicer.helper
AppName=Mobile Slicer Helper
AppVersion={#Release}
AppPublisher=Mobile Slicer contributors
AppSupportURL=https://github.com/SvenCarstensen/Mobile-Slicer-Core
DefaultDirName={localappdata}\Programs\Mobile Slicer Helper
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\Mobile Slicer Helper.exe
DisableProgramGroupPage=yes
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
MinVersion=10.0.18362

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Files]
Source: "{#InputDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Mobile Slicer Helper"; Filename: "{app}\Mobile Slicer Helper.exe"

[Run]
Filename: "{app}\Mobile Slicer Helper.exe"; Description: "{cm:LaunchProgram,Mobile Slicer Helper}"; Flags: nowait postinstall skipifsilent

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "de.appcreation.mobileslicer.helper"; ValueType: none; Flags: dontcreatekey uninstallDeleteValue
