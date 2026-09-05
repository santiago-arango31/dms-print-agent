"""La cola en disco: lo que el agente ya tomó y todavía no terminó de contar.

Por qué existe. Cuando el agente hala un trabajo, el servidor le entrega los
ZPL una sola vez y da esas etiquetas por despachadas. Si el agente se cae con
el trabajo en memoria —se reinicia el PC, se va la luz—, nadie sabría qué salió
y qué no.

Dos archivos por trabajo, y la división no es capricho:

* ``job-<id>.json`` — el encargo completo, con sus ZPL. Se escribe UNA vez, de
  forma atómica (temporal + rename), antes de tocar la impresora.
* ``job-<id>.outcomes.jsonl`` — el diario: una línea por etiqueta con lo que
  pasó, y líneas de acuse cuando el servidor confirma un lote. Se AÑADE, nunca
  se reescribe.

El diario es lo que hace que ninguna etiqueta impresa se pierda del registro.
Con un solo archivo reescrito habría que elegir entre dos males: anotar el
avance antes de reportar (y perder 25 etiquetas impresas si el corte cae en
medio) o después (y reimprimirlas al volver). Un diario que se añade permite
imprimir, anotar y reportar en ese orden, y al reanudar se sabe exactamente
qué falta reportar y qué falta imprimir.

Una línea a medio escribir por un corte de luz se descarta al leer: es la
última, y su etiqueta se reimprime. Perder una es el peor caso.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from config import agent_home

# Clave de las líneas de acuse: «el servidor ya confirmó las primeras N».
_ACK = "_ack"


def spool_dir() -> Path:
    return agent_home() / "spool"


def _job_path(job_id: int) -> Path:
    return spool_dir() / f"job-{job_id}.json"


def _journal_path(job_id: int) -> Path:
    return spool_dir() / f"job-{job_id}.outcomes.jsonl"


# ------------------------------------------------------------------ el encargo


def save_job(job: Dict[str, Any]) -> None:
    """Escritura atómica. El rename dentro del mismo sistema de archivos es la
    única operación que POSIX garantiza indivisible: o está el archivo viejo o
    está el nuevo, nunca medio archivo."""
    directory = spool_dir()
    directory.mkdir(parents=True, exist_ok=True)
    final = _job_path(int(job["print_job_id"]))
    tmp = final.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, final)


def load_job(job_id: int) -> Optional[Dict[str, Any]]:
    path = _job_path(job_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def drop_job(job_id: int) -> None:
    """Cierra el trabajo: encargo y diario. Idempotente."""
    for path in (_job_path(job_id), _journal_path(job_id)):
        try:
            path.unlink()
        except (FileNotFoundError, OSError):
            pass


def pending_jobs() -> Iterator[Dict[str, Any]]:
    """Los trabajos que quedaron a medias, en orden de llegada.

    Un encargo ilegible se aparta con la extensión .corrupto en vez de tumbar
    el arranque: es preferible perder UN trabajo —que el vigía del servidor
    cerrará solo— a que el agente no vuelva nunca por culpa de un JSON roto.
    """
    directory = spool_dir()
    if not directory.exists():
        return
    for path in sorted(directory.glob("job-*.json")):
        try:
            yield json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            try:
                path.rename(path.with_suffix(".corrupto"))
            except OSError:
                pass


def pending_count() -> int:
    directory = spool_dir()
    if not directory.exists():
        return 0
    return len(list(directory.glob("job-*.json")))


# -------------------------------------------------------------------- el diario


def record_outcome(job_id: int, outcome: Dict[str, Any]) -> None:
    """Anota lo que pasó con UNA etiqueta, justo después de imprimirla."""
    directory = spool_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with _journal_path(job_id).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(outcome, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def record_ack(job_id: int, count: int) -> None:
    """Anota que el servidor ya confirmó las primeras ``count`` etiquetas."""
    directory = spool_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with _journal_path(job_id).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({_ACK: count}) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def read_journal(job_id: int) -> Tuple[List[Dict[str, Any]], int]:
    """Devuelve (resultados anotados, cuántos confirmó el servidor).

    Descarta una última línea a medio escribir: es exactamente lo que deja un
    corte de luz, y su etiqueta se reimprimirá.
    """
    path = _journal_path(job_id)
    if not path.exists():
        return [], 0
    outcomes: List[Dict[str, Any]] = []
    acked = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # línea truncada: se ignora
        if _ACK in entry:
            acked = max(acked, int(entry[_ACK]))
        else:
            outcomes.append(entry)
    return outcomes, min(acked, len(outcomes))


def purge_all() -> List[int]:
    """Vacía la cola local y devuelve los trabajos descartados. Lo usa el
    trabajador cuando el servidor le dice que su credencial ya no vale: seguir
    imprimiendo con un token revocado sería justo lo contrario de revocarlo."""
    dropped: List[int] = []
    for job in pending_jobs():
        job_id = int(job.get("print_job_id", 0))
        if job_id:
            dropped.append(job_id)
            drop_job(job_id)
    return dropped


__all__ = [
    "drop_job",
    "load_job",
    "pending_count",
    "pending_jobs",
    "purge_all",
    "read_journal",
    "record_ack",
    "record_outcome",
    "save_job",
    "spool_dir",
]
