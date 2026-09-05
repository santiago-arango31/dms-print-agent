"""Lanzador del agente con icono en la bandeja del sistema.

Levanta el servidor local (agent.py) en hilos de fondo y deja un icono que dice
si está vivo. Sin ventana de terminal y sin icono en el Dock: en una bodega
nadie debería tener que mirar una consola para saber si la impresora va a
responder.

Dos implementaciones detrás de la misma puerta porque no hay una biblioteca de
bandeja que sirva en los dos sistemas: ``rumps`` en macOS y ``pystray`` en
Windows y Linux. Lo que se ve es lo mismo — estado, versión, registros y salir.

Si no hay biblioteca de bandeja instalada, el agente NO se niega a arrancar:
corre en primer plano y lo dice. Que falte un adorno no puede dejar a una
bodega sin imprimir.
"""

from __future__ import annotations

import logging
import os
import platform
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import List

import uvicorn

from agent import VERSION, app

PORT = 9200

_IS_MAC = platform.system() == "Darwin"
_IS_WINDOWS = platform.system() == "Windows"


def _log_file() -> Path:
    """Donde el soporte va a buscar cuando algo no imprime.

    Cada sistema tiene su sitio y conviene respetarlo: en macOS la Consola lee
    ~/Library/Logs, y en Windows %LOCALAPPDATA% es lo que sobrevive a los
    perfiles móviles de una red corporativa.
    """
    if _IS_MAC:
        directory = Path.home() / "Library" / "Logs"
    elif _IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        directory = Path(base) / "WMS Print Agent" / "logs"
    else:
        directory = Path.home() / ".wms-print-agent" / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "wms-print-agent.log"


LOG_FILE = _log_file()

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("wms-print-agent")


class AgentRuntime:
    """El servidor local, aparte de la bandeja que lo muestra."""

    def __init__(self) -> None:
        self.servers: List[uvicorn.Server] = []

    def start(self) -> None:
        # Se atan IPv4 e IPv6 de loopback: un navegador que resuelva
        # «localhost» a ::1 tiene que llegar igual. Son sockets distintos, así
        # que compartir puerto no es conflicto.
        for host in ("127.0.0.1", "::1"):
            config = uvicorn.Config(
                app, host=host, port=PORT, log_level="info", access_log=False
            )
            server = uvicorn.Server(config)
            threading.Thread(target=server.run, daemon=True).start()
            self.servers.append(server)
            log.info("Servidor iniciado en [%s]:%s", host, PORT)

    @property
    def running(self) -> bool:
        return bool(self.servers) and all(s.started for s in self.servers)

    def stop(self) -> None:
        log.info("Cierre pedido por la persona")
        for server in self.servers:
            server.should_exit = True

    # ── acciones del menú, iguales en los dos sistemas ────────────────────
    @staticmethod
    def open_panel() -> None:
        webbrowser.open(f"http://localhost:{PORT}/status")

    @staticmethod
    def open_health() -> None:
        webbrowser.open(f"http://localhost:{PORT}/health")

    @staticmethod
    def open_logs() -> None:
        if _IS_MAC:
            subprocess.run(["open", str(LOG_FILE)], check=False)
        elif _IS_WINDOWS:
            os.startfile(str(LOG_FILE))  # type: ignore[attr-defined]  # noqa: S606
        else:
            subprocess.run(["xdg-open", str(LOG_FILE)], check=False)


def _run_macos(runtime: AgentRuntime) -> None:
    import rumps

    class PrintAgentTray(rumps.App):
        def __init__(self) -> None:
            super().__init__(name="WMS Print Agent", title="🖨️", quit_button=None)
            self.status_item = rumps.MenuItem("Iniciando…")
            self.menu = [
                self.status_item,
                rumps.MenuItem(f"Versión {VERSION}"),
                None,
                rumps.MenuItem("Ver estado del agente", callback=lambda _: runtime.open_panel()),
                rumps.MenuItem("Probar /health", callback=lambda _: runtime.open_health()),
                rumps.MenuItem("Ver registros", callback=lambda _: runtime.open_logs()),
                None,
                rumps.MenuItem("Salir", callback=self._quit),
            ]
            self._timer = rumps.Timer(self._tick, 1)
            self._timer.start()

        def _tick(self, timer) -> None:
            if runtime.running:
                self.status_item.title = f"✓ Activo en localhost:{PORT}"
                self.title = "🖨️"
                timer.stop()
            else:
                self.title = "⏳"

        def _quit(self, _) -> None:
            runtime.stop()
            rumps.quit_application()

    PrintAgentTray().run()


def _tray_icon_image():
    """Un icono dibujado en memoria: evita arrastrar un .ico al empaquetado y
    que el instalador falle por un archivo que no viajó."""
    from PIL import Image, ImageDraw

    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([6, 20, 58, 48], radius=6, fill=(16, 15, 14, 255))
    draw.rectangle([18, 8, 46, 22], fill=(236, 48, 19, 255))      # papel que entra
    draw.rectangle([18, 42, 46, 58], fill=(243, 242, 242, 255))   # rótulo que sale
    draw.rectangle([18, 42, 46, 58], outline=(16, 15, 14, 255))
    return image


def _run_pystray(runtime: AgentRuntime) -> None:
    import pystray

    def estado(_item) -> str:
        return f"✓ Activo en localhost:{PORT}" if runtime.running else "⏳ Iniciando…"

    icon = pystray.Icon(
        "wms-print-agent",
        _tray_icon_image(),
        "WMS Print Agent",
        menu=pystray.Menu(
            pystray.MenuItem(estado, None, enabled=False),
            pystray.MenuItem(f"Versión {VERSION}", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Ver estado del agente", lambda: runtime.open_panel()),
            pystray.MenuItem("Ver registros", lambda: runtime.open_logs()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir", lambda: (runtime.stop(), icon.stop())),
        ),
    )
    icon.run()


def main() -> None:
    runtime = AgentRuntime()
    runtime.start()
    try:
        if _IS_MAC:
            _run_macos(runtime)
        else:
            _run_pystray(runtime)
    except ImportError as exc:
        # Sin bandeja el agente sigue sirviendo: el icono es comodidad, no
        # requisito. Se dice por qué y se queda en primer plano.
        log.warning("Sin icono de bandeja (%s); el agente sigue en primer plano", exc)
        print(f"Agente de impresión WMS v{VERSION} — http://localhost:{PORT}")
        print(f"Sin icono de bandeja: {exc}")
        print(f"Registros: {LOG_FILE}")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            runtime.stop()
    sys.exit(0)


if __name__ == "__main__":
    main()
