"""Cómo sale el ZPL de este equipo hacia el fierro.

Dos caminos y nada más: por RED (socket TCP crudo al 9100 de la impresora) o
por CABLE (cola local del sistema — CUPS en macOS/Linux, spooler en Windows).
Vive aparte de ``agent.py`` porque ahora tiene dos consumidores: el asistente
del navegador, que pide una etiqueta de prueba, y el trabajador que hala los
trabajos del servidor.

Toda función devuelve la misma forma —``{"success", "message", "error_kind"}``—
y ``error_kind`` habla el vocabulario del servidor, para que el reporte del
trabajador no tenga que traducir nada.
"""

from __future__ import annotations

import asyncio
import platform
import subprocess
from typing import Any, Dict, List, Union

# Vocabulario del servidor (printing.schemas.common.ErrorKind). Se repite aquí
# a propósito: el agente se instala suelto en las máquinas de bodega y no
# importa nada del backend.
ERR_PRINTER = "printer_unreachable"
ERR_AGENT = "agent_unreachable"

_TCP_CONNECT_TIMEOUT = 5.0
_TCP_CLOSE_TIMEOUT = 2.0
_QUEUE_TIMEOUT = 20


def _ok(message: str) -> Dict[str, Any]:
    return {"success": True, "message": message, "error_kind": None}


def _fail(message: str, kind: str = ERR_PRINTER) -> Dict[str, Any]:
    return {"success": False, "message": message, "error_kind": kind}


def list_local_queues() -> List[dict]:
    """Colas de impresión de este equipo.

    macOS/Linux: CUPS. Ojo con macOS, que LOCALIZA ``lpstat -p`` e ignora LANG
    («la impresora X está inactiva»): los nombres salen de ``lpstat -e``, que
    no lleva prosa, y el estado se detecta por palabras clave en los dos
    idiomas. Windows: win32print.
    """
    queues: List[dict] = []
    system = platform.system()

    if system == "Windows":
        try:
            import win32print  # type: ignore

            for _flags, _desc, name, _comment in win32print.EnumPrinters(
                win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            ):
                queues.append({"queue": name, "state": "disponible", "backend": "windows"})
        except Exception as exc:  # noqa: BLE001 — se reporta, no se propaga
            return [{"error": f"win32print no disponible: {exc}"}]
        return queues

    try:
        names_out = subprocess.run(
            ["lpstat", "-e"], capture_output=True, text=True, timeout=8
        )
        names = [n.strip() for n in names_out.stdout.splitlines() if n.strip()]
        states_out = subprocess.run(
            ["lpstat", "-p"], capture_output=True, text=True, timeout=8
        )
        state_lines = states_out.stdout.splitlines()
        for name in names:
            line = next((l for l in state_lines if name in l), "")
            paused = any(
                k in line.lower()
                for k in ("disabled", "desactivada", "paused", "detenida")
            )
            queues.append(
                {
                    "queue": name,
                    "state": "pausada" if paused else "disponible",
                    "backend": "cups",
                }
            )
    except FileNotFoundError:
        return [{"error": "lpstat (CUPS) no disponible en este equipo"}]
    except Exception as exc:  # noqa: BLE001
        return [{"error": str(exc)}]
    return queues


def send_zpl_to_queue(queue: str, zpl: Union[str, bytes]) -> Dict[str, Any]:
    """ZPL crudo a una cola local. macOS/Linux: ``lp -d <cola> -o raw``.
    Windows: win32print con tipo de datos RAW."""
    data = zpl.encode("utf-8") if isinstance(zpl, str) else zpl
    system = platform.system()

    if system == "Windows":
        try:
            import win32print  # type: ignore

            handle = win32print.OpenPrinter(queue)
            try:
                win32print.StartDocPrinter(handle, 1, ("WMS ZPL", None, "RAW"))
                win32print.StartPagePrinter(handle)
                win32print.WritePrinter(handle, data)
                win32print.EndPagePrinter(handle)
                win32print.EndDocPrinter(handle)
            finally:
                win32print.ClosePrinter(handle)
            return _ok(f"Enviado a la cola {queue} ({len(data)} bytes)")
        except Exception as exc:  # noqa: BLE001
            return _fail(f"La cola {queue} rechazó el trabajo: {exc}")

    try:
        proc = subprocess.run(
            ["lp", "-d", queue, "-o", "raw", "-"],
            input=data,
            capture_output=True,
            timeout=_QUEUE_TIMEOUT,
        )
        if proc.returncode == 0:
            return _ok(f"Enviado a la cola {queue} ({len(data)} bytes)")
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
        return _fail(f"La cola {queue} rechazó el trabajo: {err or 'error de lp'}")
    except FileNotFoundError:
        return _fail("lp (CUPS) no disponible en este equipo", ERR_AGENT)
    except subprocess.TimeoutExpired:
        return _fail(f"Timeout al entregar a la cola {queue}")
    except Exception as exc:  # noqa: BLE001
        return _fail(str(exc))


async def send_zpl_tcp(host: str, port: int, zpl: Union[str, bytes]) -> Dict[str, Any]:
    """ZPL por socket crudo. Es fuego y olvido por naturaleza: la impresora no
    contesta nada, así que «enviado» significa que el socket aceptó los bytes,
    no que el rótulo saliera en papel. Quien quiera certeza usa la etiqueta de
    prueba y mira la impresora."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=_TCP_CONNECT_TIMEOUT
        )
        data = zpl.encode("utf-8") if isinstance(zpl, str) else zpl
        writer.write(data)
        await writer.drain()
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=_TCP_CLOSE_TIMEOUT)
        except Exception:  # noqa: BLE001 — cerrar tarde no invalida el envío
            pass
        return _ok(f"Enviado a {host}:{port} ({len(data)} bytes)")
    except asyncio.TimeoutError:
        return _fail(f"Timeout al conectar con {host}:{port}")
    except ConnectionRefusedError:
        return _fail(f"Conexión rechazada por {host}:{port}")
    except OSError as exc:
        return _fail(str(exc))


__all__ = [
    "ERR_AGENT",
    "ERR_PRINTER",
    "list_local_queues",
    "send_zpl_to_queue",
    "send_zpl_tcp",
]
