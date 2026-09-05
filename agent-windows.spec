# -*- mode: python ; coding: utf-8 -*-
"""Empaquetado del agente para Windows.

Sale un ejecutable SIN consola con su carpeta de dependencias, que es lo que
consume el instalador (installer.iss). No es un servicio de Windows, y esa
decisión tiene un motivo técnico que conviene dejar escrito:

    win32print.EnumPrinters(PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS)
    devuelve, entre otras, las impresoras que el USUARIO conectó. Un servicio
    corriendo como SYSTEM ve un catálogo distinto —el de la máquina— y no
    encuentra las colas del operario. Imprimir por cable desde un servicio
    fallaría justo en el caso que el cable existe para resolver.

Por eso el agente vive en la sesión de quien trabaja y arranca al iniciar
sesión (lo registra el instalador).
"""

block_cipher = None

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "netifaces",
    "zeroconf",
    "zeroconf._utils.ipaddress",
    "zeroconf._handlers",
    # Colas locales del spooler: sin esto la impresión por cable revienta en
    # el equipo del cliente y no en el de quien compila.
    "win32print",
    "win32api",
    # Bandeja del sistema.
    "pystray._win32",
    "PIL._tkinter_finder",
    # El trabajador habla con el servidor por HTTP.
    "httpx",
    "httpcore",
]

a = Analysis(
    ["tray_app.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WMSPrintAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Sin consola: en bodega una ventana negra se cierra "por si acaso".
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    # La firma la aplica build_windows.ps1 con signtool cuando hay certificado.
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="WMSPrintAgent",
)
