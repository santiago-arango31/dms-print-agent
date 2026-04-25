"""
WMS Print Agent — menu bar launcher for macOS.

Runs the FastAPI agent (agent.py) in a background thread and exposes
control via a status bar icon. No Dock icon, no Terminal window.
"""

import logging
import os
import threading
import webbrowser
from pathlib import Path

import rumps
import uvicorn

from agent import VERSION, app

PORT = 9200

LOG_DIR = Path.home() / "Library" / "Logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "wms-print-agent.log"

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("wms-print-agent")


class PrintAgentTray(rumps.App):
    def __init__(self):
        super().__init__(name="WMS Print Agent", title="🖨️", quit_button=None)

        self.status_item = rumps.MenuItem("Iniciando…")
        self.version_item = rumps.MenuItem(f"Versión {VERSION}")

        self.menu = [
            self.status_item,
            self.version_item,
            None,
            rumps.MenuItem("Abrir panel (/docs)", callback=self.open_panel),
            rumps.MenuItem("Probar /health", callback=self.open_health),
            rumps.MenuItem("Ver logs", callback=self.open_logs),
            None,
            rumps.MenuItem("Salir", callback=self.quit_app),
        ]

        self.servers: list[uvicorn.Server] = []
        self._start_servers()

        self._status_timer = rumps.Timer(self._update_status, 1)
        self._status_timer.start()

    def _start_servers(self):
        # Bind IPv4 AND IPv6 loopback so browsers resolving "localhost" to ::1
        # still reach us. Each family is a separate socket, same port is fine.
        for host in ("127.0.0.1", "::1"):
            config = uvicorn.Config(
                app,
                host=host,
                port=PORT,
                log_level="info",
                access_log=False,
            )
            server = uvicorn.Server(config)
            threading.Thread(target=server.run, daemon=True).start()
            self.servers.append(server)
            log.info("Server thread started on [%s]:%s", host, PORT)

    def _update_status(self, timer):
        if self.servers and all(s.started for s in self.servers):
            self.status_item.title = f"✓ Activo en localhost:{PORT}"
            self.title = "🖨️"
            timer.stop()
        else:
            self.title = "⏳"

    def open_panel(self, _):
        webbrowser.open(f"http://localhost:{PORT}/docs")

    def open_health(self, _):
        webbrowser.open(f"http://localhost:{PORT}/health")

    def open_logs(self, _):
        os.system(f'open "{LOG_FILE}"')

    def quit_app(self, _):
        log.info("Quit requested by user")
        for server in self.servers:
            server.should_exit = True
        rumps.quit_application()


if __name__ == "__main__":
    PrintAgentTray().run()
