"""
Agente de impresión del WMS — corre en el equipo del usuario, fuera de Docker.

Lo importante de esta versión: el agente HALA su trabajo del servidor en vez de
esperar a que el navegador se lo empuje. El bucle vive en ``worker.py`` y
arranca con el proceso; si el supervisor cierra la pestaña a mitad de una orden
de 300 rótulos, la orden termina igual. Lo que queda aquí es el servidor local
que necesita el ASISTENTE del navegador para tres cosas que solo se pueden
hacer desde este equipo: mirar la subred, listar las colas del sistema y sacar
una etiqueta de prueba.

  GET  /health          → estado, versión y resumen del sondeo
  GET  /status          → detalle: emparejado, cola local pendiente, último error
  POST /pair            → recibe servidor + token del asistente (emparejamiento)
  GET  /subnet          → subred detectada
  GET  /printers        → último escaneo
  GET  /local-printers  → colas del sistema (cable/USB)
  POST /discover        → escanea la subred
  POST /print           → etiqueta de PRUEBA (solo desde el asistente)

Sobre /print: sigue existiendo porque registrar una impresora exige verla
imprimir antes de darla de alta, y eso ocurre cuando todavía no existe del lado
del servidor. Ya NO es por donde salen los trabajos reales. Y el origen está
acotado: antes el agente aceptaba CUALQUIER origen, de modo que cualquier
pestaña abierta en ese PC podía escanear la subred e imprimir; ahora solo los
orígenes declarados en la configuración.
"""

import asyncio
import contextlib
import threading
import logging
import platform
import time
from typing import Optional

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import config
import spool
from scanner import discover_printers as _scan, detect_local_subnet as _detect_subnet
from sending import list_local_queues, send_zpl_to_queue, send_zpl_tcp
from worker import PullWorker

VERSION = "1.4.0"

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("wms.agent")

CONFIG = config.load()
WORKER = PullWorker(CONFIG, VERSION)

app = FastAPI(title="WMS Print Agent", version=VERSION, docs_url="/docs")

# Origen acotado: solo el WMS de este equipo. Ver la nota del encabezado.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CONFIG.ui_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _worker_died(task: "asyncio.Task") -> None:
    """Una tarea de fondo cuya excepción nadie recoge muere en silencio y deja
    al agente aparentando salud. Aquí se registra y se marca, para que /status
    y la bandeja del sistema digan la verdad."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        WORKER.crashed = f"{type(exc).__name__}: {exc}"
        log.exception("El trabajador de impresión se detuvo por un error", exc_info=exc)


# El trabajador es UNO por proceso. tray_app.py levanta dos servidores —IPv4 e
# IPv6—, cada uno en su hilo y con su propio bucle, y cada uno dispara el
# startup. Con dos trabajadores sobre el mismo PullWorker, el segundo le
# cambiaba el evento de parada al primero y este moría con «attached to a
# different loop»: el agente se declaraba degradado aunque el otro siguiera
# sondeando. El bucle que lo arranca es su dueño; el otro servidor no lo toca.
_worker_lock = threading.Lock()
_worker_loop: Optional[asyncio.AbstractEventLoop] = None


@app.on_event("startup")
async def _start_worker() -> None:
    global _worker_loop
    with _worker_lock:
        if _worker_loop is not None:
            return
        _worker_loop = asyncio.get_running_loop()
    app.state.worker_task = asyncio.create_task(WORKER.run())
    app.state.worker_task.add_done_callback(_worker_died)
    log.info(
        "Agente v%s · servidor %s · %s",
        VERSION,
        CONFIG.server_url,
        "emparejado" if CONFIG.is_paired else "SIN EMPAREJAR (esperando al asistente)",
    )


@app.on_event("shutdown")
async def _stop_worker() -> None:
    if _worker_loop is not None and asyncio.get_running_loop() is not _worker_loop:
        # El otro servidor se cierra: la parada se le pide al bucle dueño.
        _worker_loop.call_soon_threadsafe(WORKER.stop)
        return
    WORKER.stop()
    task = getattr(app.state, "worker_task", None)
    if task is not None:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=5)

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

# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    """Lo mínimo que el asistente pregunta para decir «agente en línea».

    ``status`` refleja el TRABAJADOR, no el servidor local: un agente que
    contesta pero no hala trabajo no está en línea para nadie."""
    alive = WORKER.crashed is None
    return {
        "status": "ok" if alive else "degradado",
        "version": VERSION,
        "printers_in_registry": len(_registry),
        "paired": CONFIG.is_paired,
        "worker_alive": alive,
        # El servidor reconoce la credencial (no basta con tenerla guardada).
        "authorized": WORKER.identity is not None and not WORKER.unauthorized,
        "unauthorized": WORKER.unauthorized,
        # «pull» = este agente hala los trabajos del servidor. Un agente sin
        # esta marca es de antes del sondeo: imprime la prueba del asistente
        # pero NUNCA toma un trabajo, y la pantalla tiene que poder decirlo.
        "capabilities": ["pull", "pair", "local-printers"],
    }


@app.get("/status")
def status():
    """Detalle para la bandeja del sistema y para soporte. Nunca el token."""
    return {"version": VERSION, "config": CONFIG.redacted(), **WORKER.snapshot()}


class PairRequest(BaseModel):
    """Emparejamiento desde el asistente: el navegador acaba de dar de alta el
    agente en el servidor y le pasa la credencial recién emitida, para que
    nadie tenga que copiar un token a mano en una bodega."""

    server_url: str = Field(..., min_length=8)
    token: str = Field(..., min_length=8)


@app.post("/pair")
def pair(req: PairRequest):
    """Guarda servidor y token, y despierta el sondeo sin reiniciar nada."""
    CONFIG.server_url = req.server_url.rstrip("/")
    CONFIG.token = req.token
    config.save(CONFIG)
    WORKER.unauthorized = False
    WORKER.last_error = None
    # Credencial nueva, identidad nueva: la anterior podía ser de otro agente.
    WORKER.identity = None
    log.info("Agente emparejado con %s", CONFIG.server_url)
    return {"paired": True, "server_url": CONFIG.server_url}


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
    return {"printers": list_local_queues(), "platform": platform.system()}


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
    """Etiqueta de PRUEBA desde el asistente — no es la vía de los trabajos.

    Los trabajos reales los hala el trabajador con la credencial del agente. Esto
    existe para el paso del asistente en que hay que ver imprimir a la impresora
    ANTES de darla de alta, cuando todavía no existe del lado del servidor.

    Cuerpo JSON:  { "host": "...", "port": 9100, "zpl": "^XA..." }
                  { "queue": "ZT411_USB", "zpl": "^XA..." }
    Cuerpo plano: ZPL crudo, con ?printer=nombre | ?host=ip&port=n | ?queue=cola
    """
    content_type = request.headers.get("content-type", "")

    if "application/json" in content_type:
        body = await request.json()
        target_queue = body.get("queue") or queue
        zpl = body.get("zpl", "")
        if target_queue:
            if not zpl.strip():
                return {"success": False, "message": "ZPL vacío."}
            return send_zpl_to_queue(target_queue, zpl)
        target_host = body.get("host") or host
        target_port = int(body.get("port") or port)
    else:
        # text/plain — raw ZPL body
        raw = await request.body()
        zpl = raw.decode("utf-8", errors="ignore")
        if queue:
            if not zpl.strip():
                return {"success": False, "message": "ZPL vacío."}
            return send_zpl_to_queue(queue, zpl)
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

    return await send_zpl_tcp(target_host, target_port, zpl)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"Agente de impresión WMS v{VERSION} — http://localhost:9200")
    print(f"Configuración: {config.config_path()}")
    print(f"Cola local pendiente: {spool.pending_count()} trabajo(s)")
    uvicorn.run(app, host="127.0.0.1", port=9200, reload=False)
