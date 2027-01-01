Unicode true
Name "ProbeView 1.0.0"
OutFile "ProbeView-1.0.0-Windows-x64-Setup.exe"
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\ProbeView"
SetCompressor zlib
VIProductVersion "1.0.0.0"
VIAddVersionKey "ProductName" "ProbeView"
VIAddVersionKey "FileDescription" "ProbeView Setup"
VIAddVersionKey "FileVersion" "1.0.0"
VIAddVersionKey "LegalCopyright" "ProbeView contributors"
!include "MUI2.nsh"
!include "x64.nsh"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ProbeView"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\ProbeView.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"
Function .onInit
${IfNot} ${RunningX64}
MessageBox MB_OK "Требуется Windows x64"
Abort
${EndIf}
FunctionEnd
Section
SetOutPath "$INSTDIR"
File /r "ProbeView/*"
File "KEIL.md"
File "probeview_trace.h"
File /r "docs"
WriteUninstaller "$INSTDIR\Uninstall.exe"
CreateShortCut "$SMPROGRAMS\ProbeView.lnk" "$INSTDIR\ProbeView.exe"
WriteRegStr HKCU "${KEY}" "DisplayName" "ProbeView"
WriteRegStr HKCU "${KEY}" "DisplayVersion" "1.0.0"
WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\ProbeView.exe"
WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
SectionEnd
Section "Uninstall"
DeleteRegKey HKCU "${KEY}"
Delete "$SMPROGRAMS\ProbeView.lnk"
Delete "$INSTDIR\Uninstall.exe"
