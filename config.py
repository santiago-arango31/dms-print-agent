"""Dónde vive la credencial del agente y cómo llega.

Un archivo JSON en la carpeta del usuario (``~/.wms-print-agent/config.json``)
con tres datos: a qué servidor hablarle, con qué token y qué orígenes del
navegador pueden pedirle una etiqueta de prueba. Se crea con permisos 600 —el
token es una credencial, no una preferencia— y admite emparejamiento en
caliente desde el asistente del navegador, para que nadie tenga que abrir un
editor de texto en una bodega.

Las variables de entorno mandan sobre el archivo. Sirven para instalaciones
desatendidas y para las pruebas, que no deben tocar la carpeta del usuario real.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

_ENV_HOME = "WMS_AGENT_HOME"
_ENV_SERVER = "WMS_AGENT_SERVER_URL"
_ENV_TOKEN = "WMS_AGENT_TOKEN"

# El navegador del propio equipo es el único que puede pedir una etiqueta de
# prueba. Antes el agente aceptaba CUALQUIER origen, así que cualquier pestaña
# abierta en ese PC podía escanear la subred e imprimir.
_DEFAULT_UI_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

_DEFAULT_SERVER_URL = "http://localhost:8001/api"


def agent_home() -> Path:
    return Path(os.environ.get(_ENV_HOME) or (Path.home() / ".wms-print-agent"))


def config_path() -> Path:
    return agent_home() / "config.json"


@dataclass
class AgentConfig:
    """Configuración viva del agente. ``is_paired`` es la pregunta que hace
    todo lo demás: sin token no hay sondeo, y el asistente lo dice en pantalla
    en vez de fallar en silencio."""

    server_url: str = _DEFAULT_SERVER_URL
    token: Optional[str] = None
    ui_origins: List[str] = field(default_factory=lambda: list(_DEFAULT_UI_ORIGINS))
    poll_interval_seconds: int = 5

    @property
    def is_paired(self) -> bool:
        return bool(self.token)

    @property
    def api_base(self) -> str:
        return self.server_url.rstrip("/")

    def redacted(self) -> dict:
        """Para /status y los registros: nunca el token, solo si lo hay."""
        return {
            "server_url": self.server_url,
            "paired": self.is_paired,
            "ui_origins": self.ui_origins,
            "poll_interval_seconds": self.poll_interval_seconds,
        }


def load() -> AgentConfig:
    """Archivo primero, entorno encima. Un archivo ilegible o corrupto no
    tumba el agente: arranca sin emparejar y lo dice."""
    data: dict = {}
    path = config_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}

    cfg = AgentConfig(
        server_url=os.environ.get(_ENV_SERVER) or data.get("server_url") or _DEFAULT_SERVER_URL,
        token=os.environ.get(_ENV_TOKEN) or data.get("token"),
        ui_origins=data.get("ui_origins") or list(_DEFAULT_UI_ORIGINS),
        poll_interval_seconds=int(data.get("poll_interval_seconds") or 5),
    )
    return cfg


def save(cfg: AgentConfig) -> None:
    """Guarda solo lo que el usuario configuró. El archivo queda en 600: el
    token da derecho a imprimir en la bodega."""
    home = agent_home()
    home.mkdir(parents=True, exist_ok=True)
    path = config_path()
    payload = {
        "server_url": cfg.server_url,
        "token": cfg.token,
        "ui_origins": cfg.ui_origins,
        "poll_interval_seconds": cfg.poll_interval_seconds,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        # Sistemas de archivos sin permisos POSIX (algunos recursos de red en
        # Windows). No es motivo para dejar al agente sin configurar.
        pass


__all__ = ["AgentConfig", "agent_home", "config_path", "load", "save"]
