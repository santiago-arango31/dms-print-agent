; Instalador del agente de impresión CET para Windows.
;
; Lo que resuelve: que una persona en bodega lo instale con doble clic y no
; vuelva a pensar en él. Tres decisiones que valen la pena explicar:
;
;   · Instalación POR USUARIO (PrivilegesRequired=lowest). No pide
;     administrador, que en una bodega es lo que frena una instalación tres
;     días esperando a sistemas.
;
;   · Arranque al INICIAR SESIÓN, no como servicio de Windows. El agente tiene
;     que ver las colas de impresión del operario, y un servicio corriendo como
;     SYSTEM ve otro catálogo: imprimir por cable fallaría justo en el caso
;     para el que existe el cable.
;
;   · Regla de firewall solo para LOOPBACK. El agente escucha en 127.0.0.1 y
;     nadie de la red tiene por qué alcanzarlo.
;
; Compilar: iscc /DAppVersion=1.4.0 installer.iss   (lo hace build_windows.ps1)

#ifndef AppVersion
  #define AppVersion "1.4.0"
#endif

#define AppName "Agente de impresión CET"
#define AppExe "WMSPrintAgent.exe"

[Setup]
AppId={{8E2C1F4A-7B3D-4E5F-9A6B-C7D8E9F0A1B2}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=CET · Core Enterprise Technologies
DefaultDirName={localappdata}\CET\AgenteImpresion
DefaultGroupName=CET
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=CET-Agente-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#AppName}
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Files]
Source: "dist\WMSPrintAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
; Arranque al iniciar sesión: la carpeta de inicio del USUARIO, no la de la máquina.
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: autostart

[Tasks]
Name: "autostart"; Description: "Iniciar el agente al encender el equipo"; GroupDescription: "Puesta en marcha:"

[Run]
; Solo loopback: el agente no atiende a nadie de la red.
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""CET Agente de impresión"" dir=in action=allow protocol=TCP localport=9200 remoteip=127.0.0.1 profile=any"; \
  Flags: runhidden; StatusMsg: "Permitiendo el acceso local…"
Filename: "{app}\{#AppExe}"; Description: "Iniciar el agente ahora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "netsh"; \
  Parameters: "advfirewall firewall delete rule name=""CET Agente de impresión"""; \
  Flags: runhidden

[UninstallDelete]
; Los registros se van; la configuración con el token NO se borra sola: si se
; reinstala, el equipo sigue emparejado y nadie tiene que volver a registrarlo.
Type: filesandordirs; Name: "{localappdata}\WMS Print Agent\logs"
