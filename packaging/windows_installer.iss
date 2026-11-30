; Inno Setup script: builds DSP-Tuner-Setup.exe from dist\DSP Tuner
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6E0F3C1A-5B7D-4C2E-9A61-D5F2B8C4E7A9}
AppName=DSP Tuner
AppVersion={#AppVersion}
AppPublisher=DSP Tuner
DefaultDirName={autopf}\DSP Tuner
DefaultGroupName=DSP Tuner
DisableProgramGroupPage=yes
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\installers
OutputBaseFilename=DSP-Tuner-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\DSP Tuner.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
WizardSmallImageFile=wizard-small.bmp
DisableWelcomePage=no
DisableReadyPage=yes
AppPublisherURL=https://github.com/jsalicru/dsp-tuner
AppSupportURL=https://github.com/jsalicru/dsp-tuner#readme
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\DSP Tuner\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\DSP Tuner"; Filename: "{app}\DSP Tuner.exe"
Name: "{group}\Uninstall DSP Tuner"; Filename: "{uninstallexe}"
Name: "{autodesktop}\DSP Tuner"; Filename: "{app}\DSP Tuner.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DSP Tuner.exe"; Description: "{cm:LaunchProgram,DSP Tuner}"; Flags: nowait postinstall skipifsilent

[Messages]
WelcomeLabel2=This installs DSP Tuner, the tuning app for your 8-channel car DSP.%n%nTo connect to the DSP you also need the CH340 USB driver (the "usb drive.EXE" that came with the DSP software). You only install it once.
FinishedLabel=DSP Tuner is installed. Turn the car on, plug in the DSP's USB cable, and open DSP Tuner from the Start menu.
