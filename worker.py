"""El trabajador que hala: sondea el servidor, imprime y cuenta cómo le fue.

Este bucle es el que cumple la promesa de la oferta —«un operario completa el
proceso en su turno sin que nadie esté mirando»—. Antes el navegador empujaba
el ZPL, así que cerrar la pestaña dejaba la orden a medias; ahora el agente
pide su trabajo con credencial propia y termina solo.

Cuatro decisiones que valen más que el código:

· **Reportar por lotes, no al final.** Cada lote es a la vez progreso visible
  en la pantalla del supervisor y señal de vida para el vigía del servidor. Una
  orden de 1.400 rótulos que solo reportara al terminar parecería un agente
  muerto y la cerrarían por huérfana a mitad de camino.

· **Guardar en disco ANTES de imprimir.** El servidor entrega los ZPL una sola
  vez y da esas etiquetas por despachadas. Si el agente se cayera con el
  trabajo solo en memoria, nadie sabría qué salió.

· **La cancelación llega por la respuesta del reporte.** No hace falta un canal
  aparte: si el trabajo vuelve «cancelado», se purga la cola local y se para.
  El peor retraso es un lote.

· **Un 401 purga la cola.** Revocar una credencial tiene que detener la
  impresión de verdad; seguir imprimiendo con un token revocado sería
  exactamente lo contrario de revocarlo.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import socket
from typing import Any, Dict, List, Optional

import httpx

import spool
from config import AgentConfig
from sending import ERR_AGENT, send_zpl_tcp, send_zpl_to_queue

log = logging.getLogger("wms.agent.worker")

# Cada cuántas etiquetas se reporta el avance. 25 es el equilibrio medido entre
# ruido de red y granularidad útil en pantalla: en una orden de 1.400 rótulos
# son 56 reportes, uno cada pocos segundos.
_REPORT_EVERY = 25

# Espera tras un error de red, con techo. Si el servidor está caído el agente
# no lo martillea, pero tampoco tarda minutos en volver cuando regresa.
_BACKOFF_START = 2
_BACKOFF_MAX = 60

_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

# Con la credencial rechazada el agente no se queda mudo para siempre: vuelve a
# preguntar quién es cada minuto. Un 401 puede ser pasajero (una base de
# desarrollo recién restaurada, un despliegue a medias) y el agente que ya no
# pregunta nunca se entera de que lo volvieron a registrar.
_UNAUTHORIZED_RETRY_SECONDS = 60


class Unauthorized(Exception):
    """El servidor rechazó la credencial (401): revocada o inexistente."""


class PullWorker:
    def __init__(self, cfg: AgentConfig, version: str):
        self.cfg = cfg
        self.version = version
        self.last_error: Optional[str] = None
        self.unauthorized = False
        # 401 seguidos. La cola local se descarta al SEGUNDO, no al primero:
        # con uno solo, un tropiezo del servidor tiraba trabajos a medias.
        self._unauthorized_strikes = 0
        self.crashed: Optional[str] = None
        # Quién es este agente PARA EL SERVIDOR. El asistente del WMS lo
        # necesita para amarrar a este equipo la impresora que acaba de probar;
        # sin ese amarre la impresora queda registrada pero ningún agente puede
        # tomar sus trabajos, y todo lo que se le mande se queda en la cola.
        self.identity: Optional[Dict[str, Any]] = None
        # El evento NACE DENTRO del bucle, no aquí. En Python 3.9 —la versión
        # que corre en los equipos de bodega— un asyncio.Event() creado al
        # importar el módulo queda atado al bucle de ese momento, y esperar en
        # él desde el bucle real revienta con «attached to a different loop».
        # Costó un diagnóstico: el agente respondía «ok» mientras su trabajador
        # llevaba muerto desde el primer sondeo.
        self._stop: Optional[asyncio.Event] = None

    # ------------------------------------------------------------------ ciclo
    async def run(self) -> None:
        """Bucle principal. No termina por su cuenta: lo para ``stop()``."""
        self._stop = asyncio.Event()
        backoff = _BACKOFF_START
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            await self._resume_spool(client)
            while not self._stopping():
                if not self.cfg.is_paired:
                    # Sin credencial no hay nada que sondear. Se espera a que
                    # el asistente empareje (POST /pair) en vez de gritar.
                    await self._sleep_until(
                        lambda: self.cfg.is_paired, self.cfg.poll_interval_seconds * 4
                    )
                    continue
                if self.unauthorized:
                    # Rechazado: se vuelve a preguntar cada minuto, no cada 5 s.
                    # Pero si alguien lo empareja de nuevo (POST /pair baja la
                    # bandera) se despierta al segundo: esperar el minuto
                    # entero dejaba al asistente diciendo «aún no confirma».
                    await self._sleep_until(
                        lambda: not self.unauthorized, _UNAUTHORIZED_RETRY_SECONDS
                    )
                    if self._stopping():
                        continue
                try:
                    if self.identity is None:
                        await self._identify(client)
                        self.unauthorized = False
                        self._unauthorized_strikes = 0
                    job = await self._next_job(client)
                    self.last_error = None
                    backoff = _BACKOFF_START
                    if job is None:
                        await self._sleep(self.cfg.poll_interval_seconds)
                        continue
                    await self._process(client, job)
                except Unauthorized:
                    self._on_unauthorized()
                except (httpx.HTTPError, OSError) as exc:
                    self.last_error = f"Sin conexión con el servidor: {exc}"
                    log.warning(self.last_error)
                    await self._sleep(backoff)
                    backoff = min(backoff * 2, _BACKOFF_MAX)

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()

    def _stopping(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    async def _sleep_until(self, done, seconds: float) -> None:
        """Espera hasta ``seconds`` mirando cada segundo si ya pasó lo que se
        esperaba. POST /pair corre en otro hilo del servidor local, así que se
        lee una bandera en vez de compartir un evento de asyncio entre hilos."""
        waited = 0.0
        while waited < seconds and not done() and not self._stopping():
            await self._sleep(1)
            waited += 1

    async def _sleep(self, seconds: float) -> None:
        """Espera interrumpible: al parar el agente no se queda colgado el
        tiempo que faltara del sondeo."""
        if self._stop is None:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ------------------------------------------------------------ servidor
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.cfg.token}"}

    def _check(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 401:
            raise Unauthorized()
        return response

    async def _identify(self, client: httpx.AsyncClient) -> None:
        """Pregunta al servidor quién es este agente. Una sola vez por
        credencial: la respuesta no cambia mientras el token sea el mismo."""
        response = self._check(
            await client.get(
                f"{self.cfg.api_base}/labels/agents/me", headers=self._headers()
            )
        )
        response.raise_for_status()
        data = response.json()
        self.identity = {
            "print_agent_id": data.get("print_agent_id"),
            "agent_code": data.get("agent_code"),
            "agent_name": data.get("agent_name"),
            "warehouse_id": data.get("warehouse_id"),
        }
        log.info(
            "Identificado como %s (id %s)",
            self.identity.get("agent_code"),
            self.identity.get("print_agent_id"),
        )

    async def _next_job(self, client: httpx.AsyncClient) -> Optional[Dict[str, Any]]:
        """Pide trabajo. 204 = no hay, que es el caso normal."""
        response = self._check(
            await client.post(
                f"{self.cfg.api_base}/labels/agents/me/next-job",
                headers=self._headers(),
                json={
                    "hostname": socket.gethostname(),
                    "platform": platform.system().lower(),
                    "agent_version": self.version,
                },
            )
        )
        if response.status_code == 204:
            return None
        response.raise_for_status()
        job = response.json()
        # En disco antes de tocar la impresora: si el equipo se apaga ahora, al
        # volver se sabe exactamente qué había que imprimir.
        spool.save_job(job)
        return job

    async def _report(
        self,
        client: httpx.AsyncClient,
        job_id: int,
        items: List[Dict[str, Any]],
        *,
        finish: bool,
    ) -> Dict[str, Any]:
        response = self._check(
            await client.patch(
                f"{self.cfg.api_base}/labels/agents/me/jobs/{job_id}/report",
                headers=self._headers(),
                json={"items": items, "finish": finish},
            )
        )
        if response.status_code == 409:
            # El servidor ya cerró el trabajo (lo barrió el vigía, o llegó otro
            # reporte). No es un fallo del agente: se suelta y se sigue.
            return {"status": "cerrado por el servidor"}
        response.raise_for_status()
        return response.json()

    # -------------------------------------------------------------- impresión
    async def _process(self, client: httpx.AsyncClient, job: Dict[str, Any]) -> None:
        """Imprime un trabajo entero y lo reporta por lotes.

        El orden por etiqueta es imprimir → anotar en el diario → (al cerrar el
        lote) reportar → acusar. Ese orden es el que garantiza que ninguna
        etiqueta impresa se pierda del registro: si el corte llega entre
        imprimir y anotar se reimprime UNA; si llega entre anotar y reportar, al
        reanudar se reporta sin reimprimir nada.
        """
        job_id = int(job["print_job_id"])
        printer = job.get("printer") or {}
        copies = max(int(job.get("copies") or 1), 1)
        items = job.get("items") or []

        # Lo que ya se sabe de un intento anterior.
        recorded, acked = spool.read_journal(job_id)
        printed = {int(o["entity_id"]) for o in recorded}

        # Primero se salda la deuda con el servidor: lo impreso y no reportado.
        if len(recorded) > acked:
            result = await self._report(client, job_id, recorded[acked:], finish=False)
            spool.record_ack(job_id, len(recorded))
            acked = len(recorded)
            if self._cancelled(result):
                return self._purge_cancelled(job_id)

        for item in items:
            if int(item["entity_id"]) in printed:
                continue
            outcome = await self._print_one(printer, item["zpl"], copies)
            entry = {
                "entity_id": item["entity_id"],
                "status": "sent" if outcome["success"] else "failed",
                "error": None if outcome["success"] else outcome["message"],
                "error_kind": outcome.get("error_kind"),
            }
            spool.record_outcome(job_id, entry)
            recorded.append(entry)
            printed.add(int(item["entity_id"]))

            if len(recorded) - acked >= _REPORT_EVERY:
                result = await self._report(client, job_id, recorded[acked:], finish=False)
                spool.record_ack(job_id, len(recorded))
                acked = len(recorded)
                if self._cancelled(result):
                    return self._purge_cancelled(job_id)

        await self._report(client, job_id, recorded[acked:], finish=True)
        spool.drop_job(job_id)

    @staticmethod
    def _purge_cancelled(job_id: int) -> None:
        log.info("Trabajo %s cancelado por el supervisor; se purga la cola local", job_id)
        spool.drop_job(job_id)

    async def _print_one(
        self, printer: Dict[str, Any], zpl: str, copies: int
    ) -> Dict[str, Any]:
        """Una etiqueta, con sus copias. Basta que UNA copia falle para dar la
        etiqueta por fallida: media etiqueta impresa no es media verdad."""
        for _ in range(copies):
            if (printer.get("connection_type") or "network") == "usb":
                queue = printer.get("queue_name")
                if not queue:
                    return {
                        "success": False,
                        "message": "La impresora de cable no tiene cola configurada",
                        "error_kind": ERR_AGENT,
                    }
                outcome = send_zpl_to_queue(queue, zpl)
            else:
                host, port = printer.get("host"), int(printer.get("port") or 9100)
                if not host:
                    return {
                        "success": False,
                        "message": "La impresora de red no tiene dirección configurada",
                        "error_kind": ERR_AGENT,
                    }
                outcome = await send_zpl_tcp(host, port, zpl)
            if not outcome["success"]:
                return outcome
        return {"success": True, "message": "ok", "error_kind": None}

    @staticmethod
    def _cancelled(result: Dict[str, Any]) -> bool:
        return str(result.get("status") or "") == "cancelled"

    # ----------------------------------------------------------- arranque
    async def _resume_spool(self, client: httpx.AsyncClient) -> None:
        """Retoma lo que quedó a medias en un arranque anterior."""
        for job in list(spool.pending_jobs()):
            job_id = int(job.get("print_job_id", 0))
            if not job_id:
                continue
            log.info("Retomando el trabajo %s que quedó en la cola local", job_id)
            try:
                await self._process(client, job)
            except Unauthorized:
                self._on_unauthorized()
                return
            except (httpx.HTTPError, OSError) as exc:
                # Se queda en la cola y se reintenta en el siguiente arranque o
                # cuando vuelva la red; el vigía del servidor es la última red.
                log.warning("No se pudo retomar el trabajo %s: %s", job_id, exc)
                return

    def _on_unauthorized(self) -> None:
        self.unauthorized = True
        self._unauthorized_strikes += 1
        # La identidad pertenecía a la credencial que acaban de rechazar.
        self.identity = None
        self.last_error = (
            "El servidor rechazó la credencial de este agente. "
            "Vuelve a emparejarlo desde Impresoras en el WMS."
        )
        if self._unauthorized_strikes < 2:
            log.error("%s Se reintenta en %ss.", self.last_error, _UNAUTHORIZED_RETRY_SECONDS)
            return
        dropped = spool.purge_all()
        log.error("%s Trabajos descartados: %s", self.last_error, dropped or "ninguno")

    # ------------------------------------------------------------- estado
    def snapshot(self) -> Dict[str, Any]:
        """Lo que la bandeja del sistema y el asistente muestran."""
        return {
            "paired": self.cfg.is_paired,
            "unauthorized": self.unauthorized,
            # authorized = el servidor YA reconoció la credencial. paired solo
            # dice que hay un token guardado, no que sirva.
            "authorized": self.identity is not None and not self.unauthorized,
            # Si el trabajador murió, el agente NO está sano por más que su
            # servidor local conteste. Sale en /status para que la bandeja del
            # sistema y el asistente lo digan en vez de aparentar normalidad.
            "worker_alive": self.crashed is None,
            "crashed": self.crashed,
            "server_url": self.cfg.server_url,
            "pending_jobs": spool.pending_count(),
            "last_error": self.last_error,
            # Con esto el asistente del WMS sabe a qué agente amarrar la
            # impresora que acaba de registrar. Es identidad, no credencial:
            # el token no sale de aquí nunca.
            "identity": self.identity,
        }


__all__ = ["PullWorker", "Unauthorized"]
