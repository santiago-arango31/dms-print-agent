# Construir y distribuir el agente de impresión

El agente corre en el equipo de la bodega, hala sus trabajos del WMS y manda el
ZPL a la impresora. Este documento es para quien lo empaqueta; para quien lo
usa está el asistente de alta de impresora en el WMS, que descarga el
instalador y registra el equipo con un clic.

## Qué se entrega

| Sistema | Artefacto | Cómo se construye |
|---|---|---|
| Windows | `dist\CET-Agente-Setup-<versión>.exe` | `.\build_windows.ps1` (en una máquina Windows) |
| macOS | `dist/CET-Agente-macOS-<versión>.zip` | `./build_mac.sh` (en un Mac) |

No hay compilación cruzada: PyInstaller empaqueta el intérprete del sistema en
el que corre. Cada instalador se construye en su plataforma.

La versión sale de `VERSION` en `agent.py`. Es el único sitio donde se cambia;
los dos guiones la leen de ahí.

---

## Windows

```powershell
cd C:\ruta\print-agent
.\build_windows.ps1
```

Requiere [Inno Setup](https://jrsoftware.org/isdl.php) en el `PATH` para
producir el instalador. Sin él, el guion deja el ejecutable y lo dice.

### Por qué NO es un servicio de Windows

Parece la opción obvia y es la equivocada. `win32print.EnumPrinters` con
`PRINTER_ENUM_CONNECTIONS` devuelve, entre otras, las impresoras que conectó
**el usuario**. Un servicio corriendo como SYSTEM ve el catálogo de la máquina,
que es otro: no encontraría las colas del operario y la impresión por cable
fallaría justo en el caso para el que el cable existe.

Por eso el agente vive en la sesión de quien trabaja, y el instalador lo
registra en el arranque del usuario (`{userstartup}`), no de la máquina.

### Qué hace el instalador

- Instala en `%LOCALAPPDATA%\CET\AgenteImpresion` — **sin pedir administrador**,
  que en una bodega es lo que frena una instalación tres días esperando a
  sistemas.
- Crea el acceso de arranque al iniciar sesión (casilla marcada por defecto).
- Abre el puerto 9200 en el firewall **solo para 127.0.0.1**: el agente no
  atiende a nadie de la red.
- Al desinstalar borra los registros pero **no la configuración**: si se
  reinstala, el equipo sigue emparejado y nadie tiene que volver a registrarlo.

---

## macOS

```bash
cd ~/wms/print-agent
./build_mac.sh
```

Sale `dist/CET-Agente-macOS-<versión>.zip`. Para instalar: descomprimir, mover
`WMS Print Agent.app` a `/Applications` y abrirla.

Arranque automático: **Ajustes del Sistema → General → Ítems de inicio de
sesión → +**.

---

## Firma de código

Los dos guiones ya la aplican; falta el certificado, que es un trámite externo
y una decisión con costo (P3 del plan de cierre).

```bash
# macOS
WMS_AGENT_SIGN_ID="Developer ID Application: … (TEAMID)" \
WMS_AGENT_NOTARY_PROFILE=cet-notary ./build_mac.sh
```

```powershell
# Windows
.\build_windows.ps1 -CertThumbprint "A1B2C3…"
```

Sin firma el agente funciona igual, pero:

- **Windows** muestra «editor desconocido» y hay que dar *Más información →
  Ejecutar de todas formas*.
- **macOS** bloquea la primera apertura y hay que hacer clic derecho → *Abrir*.

Las dos son advertencias de seguridad reales, y la consecuencia de enseñarle a
una bodega a saltárselas no es que este agente se instale: es que el siguiente
programa que las muestre también se instale. Vale la pena el certificado.

---

## El icono de la bandeja

`tray_app.py` despacha según el sistema: `rumps` en macOS, `pystray` en Windows
y Linux. Si no hay ninguna de las dos, el agente **igual arranca** en primer
plano y lo dice: que falte un adorno no puede dejar a una bodega sin imprimir.

El menú es el mismo en los dos: estado, versión, ver estado del agente, ver
registros y salir.

Registros:

| Sistema | Ruta |
|---|---|
| Windows | `%LOCALAPPDATA%\WMS Print Agent\logs\wms-print-agent.log` |
| macOS | `~/Library/Logs/wms-print-agent.log` |
| Linux | `~/.wms-print-agent/logs/wms-print-agent.log` |

## Configuración y credencial

`~/.wms-print-agent/config.json` (permisos 600) guarda a qué servidor hablarle
y con qué token. Lo escribe el asistente del WMS con `POST /pair`; nadie tiene
que copiar un token a mano. El servidor solo conserva su sha256: si se pierde,
no se recupera — se revoca el agente desde Impresoras y se registra otro.

## Si algo no imprime

| Síntoma | Dónde mirar |
|---|---|
| El WMS dice «agente sin conexión» | ¿Está el icono en la bandeja? Si no, revisar los registros. |
| El icono está pero el WMS dice «degradado» | El trabajador murió: `http://localhost:9200/status` da el error. Reiniciar el agente. |
| «En línea, sin emparejar» | Falta el registro: asistente de Impresoras → *Registrar este equipo*. |
| Los trabajos quedan en cola | El agente no tiene esa impresora asignada, o su credencial fue revocada (`/status` lo dice). |
| Puerto 9200 ocupado | Hay otra instancia corriendo; salir desde la bandeja. |

## Actualizar

Cambiar `VERSION` en `agent.py`, reconstruir y redistribuir. El agente reporta
su versión en cada sondeo, así que la flota se ve al día —o no— en el riel de
Impresoras del WMS.
