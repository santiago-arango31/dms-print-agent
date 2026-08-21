"""
WMS Print Agent — runs on the user's machine (outside Docker).
Serves on http://localhost:9200

Endpoints:
  GET  /health          → { status, version }
  GET  /subnet          → { subnet }
  GET  /printers        → { printers: [...] }   (last discovered set)
  GET  /local-printers  → { printers: [...] }   (colas locales: CUPS/Windows)
  POST /discover        → { printers: [...], scan_time_ms }
  POST /print           → { success, message }

/print accepts two formats:
  • Content-Type: application/json  body: { host, port, zpl } | { queue, zpl }
  • Content-Type: text/plain        body: <raw ZPL>
    query params: ?printer=<name>  OR  ?host=<ip>&port=<n>  OR  ?queue=<cola>

F4 (cable/USB): una impresora conectada por cable al PC del agente vive como
COLA local (CUPS en macOS/Linux, spooler en Windows). /local-printers las
lista y /print con {queue} envía el ZPL crudo (raw) a esa cola.
"""

import asyncio
import os
import platform
import subprocess
import time
from typing import Optional

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from scanner import discover_printers as _scan, detect_local_subnet as _detect_subnet

VERSION = "1.1.0"

app = FastAPI(title="WMS Print Agent", version=VERSION, docs_url="/docs")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory printer registry populated by /discover
# key: host IP, value: printer dict
_registry: dict = {}


# ── Request schemas ───────────────────────────────────────────────────────────

class DiscoverRequest(BaseModel):
    subnet: Optional[str] = None          # "192.168.1.0/24" | "auto" | None
    timeout: float = Field(1.5, ge=0.2, le=10.0)
    concurrency: int = Field(100, ge=10, le=250)
    mdns_timeout: float = Field(4.0, ge=1.0, le=15.0)
    scan_all_ports: bool = False          # True → also probe 631 (IPP), 515 (LPD)


class PrintRequest(BaseModel):
    host: Optional[str] = None
    port: int = 9100
    queue: Optional[str] = None
    zpl: str


# ── Colas locales (cable/USB) ────────────────────────────────────────────────

def _list_local_queues() -> list:
    """Colas de impresión del PC del agente.
    macOS/Linux: CUPS vía `lpstat -p` (+ estado). Windows: win32print."""
    queues = []
    system = platform.system()
    if system == "Windows":
        try:
            import win32print  # type: ignore
            for flags, desc, name, comment in win32print.EnumPrinters(
                win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            ):
                queues.append({"queue": name, "state": "disponible", "backend": "windows"})
        except Exception as e:
            return [{"error": f"win32print no disponible: {e}"}]
        return queues
    # macOS / Linux — CUPS. OJO: macOS LOCALIZA lpstat -p e ignora LANG
    # ("la impresora X está inactiva"), así que los NOMBRES salen de
    # `lpstat -e` (solo nombres, sin prosa) y el estado se detecta por
    # palabras clave en inglés y español sobre `lpstat -p`.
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
            paused = any(k in line.lower() for k in ("disabled", "desactivada", "paused", "detenida"))
            queues.append({
                "queue": name,
                "state": "pausada" if paused else "disponible",
                "backend": "cups",
            })
    except FileNotFoundError:
        return [{"error": "lpstat (CUPS) no disponible en este equipo"}]
    except Exception as e:
        return [{"error": str(e)}]
    return queues


def _send_zpl_to_queue(queue: str, zpl) -> dict:
    """ZPL crudo a la cola local. macOS/Linux: `lp -d <cola> -o raw`.
    Windows: win32print con RAW datatype."""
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
            return {"success": True, "message": f"Enviado a la cola {queue} ({len(data)} bytes)"}
        except Exception as e:
            return {"success": False, "message": f"La cola {queue} rechazó el trabajo: {e}"}
    try:
        proc = subprocess.run(
            ["lp", "-d", queue, "-o", "raw", "-"],
            input=data, capture_output=True, timeout=20
        )
        if proc.returncode == 0:
            return {"success": True, "message": f"Enviado a la cola {queue} ({len(data)} bytes)"}
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
        return {"success": False, "message": f"La cola {queue} rechazó el trabajo: {err or 'error de lp'}"}
    except FileNotFoundError:
        return {"success": False, "message": "lp (CUPS) no disponible en este equipo"}
    except subprocess.TimeoutExpired:
        return {"success": False, "message": f"Timeout al entregar a la cola {queue}"}
    except Exception as e:
        return {"success": False, "message": str(e)}


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": VERSION,
        "printers_in_registry": len(_registry),
    }


@app.get("/subnet")
def get_subnet():
    """Return the local subnet detected by the agent's machine."""
    try:
        subnet = _detect_subnet()
        return {"subnet": subnet}
    except Exception as e:
        return {"subnet": None, "error": str(e)}


@app.get("/printers")
def list_printers():
    """Return the printer list from the last /discover call."""
    return {"printers": list(_registry.values())}


@app.get("/local-printers")
def local_printers():
    """Colas de impresión locales del PC (cable/USB): CUPS o Windows."""
    return {"printers": _list_local_queues(), "platform": platform.system()}


@app.post("/discover")
async def discover(req: DiscoverRequest):
    """
    Scan the local network for printers on TCP port 9100.
    Updates the in-memory registry and returns all found printers.
    """
    global _registry
    start = time.monotonic()

    subnet = None
    if req.subnet and req.subnet.lower() != "auto":
        subnet = req.subnet

    printers = await _scan(
        subnet=subnet,
        timeout=req.timeout,
        concurrency=req.concurrency,
        mdns_timeout=req.mdns_timeout,
        scan_all_ports=req.scan_all_ports,
    )

    _registry = {p["host"]: p for p in printers}

    elapsed_ms = int((time.monotonic() - start) * 1000)
    return {
        "printers": printers,
        "scan_time_ms": elapsed_ms,
        "subnet_scanned": subnet or "auto-detected",
    }


@app.post("/print")
async def print_label(
    request: Request,
    printer: Optional[str] = Query(None, description="Printer name from registry"),
    host: Optional[str] = Query(None, description="Override: printer IP"),
    port: int = Query(9100, description="Override: printer port"),
    queue: Optional[str] = Query(None, description="Cola local (cable/USB)"),
):
    """
    Send ZPL to a printer via TCP socket, or to a LOCAL QUEUE (cable/USB).

    JSON body:   { "host": "...", "port": 9100, "zpl": "^XA..." }
                 { "queue": "ZT411_USB", "zpl": "^XA..." }
    Plain body:  raw ZPL text, use ?printer=name or ?host=ip&port=n or ?queue=q
    """
    content_type = request.headers.get("content-type", "")

    if "application/json" in content_type:
        body = await request.json()
        target_queue = body.get("queue") or queue
        zpl = body.get("zpl", "")
        if target_queue:
            if not zpl.strip():
                return {"success": False, "message": "ZPL vacío."}
            return _send_zpl_to_queue(target_queue, zpl)
        target_host = body.get("host") or host
        target_port = int(body.get("port") or port)
    else:
        # text/plain — raw ZPL body
        raw = await request.body()
        zpl = raw.decode("utf-8", errors="ignore")
        if queue:
            if not zpl.strip():
                return {"success": False, "message": "ZPL vacío."}
            return _send_zpl_to_queue(queue, zpl)
        target_host = host
        target_port = port

        # Resolve printer by name from registry
        if not target_host and printer:
            entry = _registry.get(printer) or next(
                (p for p in _registry.values() if p.get("name") == printer), None
            )
            if entry:
                target_host = entry["host"]
                target_port = entry.get("port", 9100)

    if not target_host:
        return {
            "success": False,
            "message": (
                "No se especificó impresora. "
                "Llama /discover primero o pasa ?host=<ip>&port=<n>."
            ),
        }
    if not zpl.strip():
        return {"success": False, "message": "ZPL vacío."}

    return await _send_zpl(target_host, target_port, zpl)


# ── TCP send helper ───────────────────────────────────────────────────────────

async def _send_zpl(host: str, port: int, zpl: str) -> dict:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=5.0
        )
        data = zpl.encode("utf-8") if isinstance(zpl, str) else zpl
        writer.write(data)
        await writer.drain()
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
        except Exception:
            pass
        return {"success": True, "message": f"Enviado a {host}:{port} ({len(data)} bytes)"}
    except asyncio.TimeoutError:
        return {"success": False, "message": f"Timeout al conectar con {host}:{port}"}
    except ConnectionRefusedError:
        return {"success": False, "message": f"Conexión rechazada por {host}:{port}"}
    except OSError as e:
        return {"success": False, "message": str(e)}


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"WMS Print Agent v{VERSION} — http://localhost:9200")
    print("Docs: http://localhost:9200/docs")
    uvicorn.run(app, host="127.0.0.1", port=9200, reload=False)
