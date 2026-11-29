"""Notificaciones ntfy (Etapa 9 / 9.3): "<id> <estado> [gate]" cuando una tarea pasa a waiting_gate, done o failed.

Excepción acotada (ADR 0039): el aviso diario de gasto (`spend.SpendGuard.after_cost`) añade el total del día; es el único mensaje con cifra.

Reglas (cada una tiene prueba):
- el TEMA sale SOLO de la variable de entorno `ORQ_NTFY_TOPIC` (nunca de `config/`, nunca del repo); sin ella no se hace nada y no queda error;
- el texto es solo `<id> <estado> [gate]`: nada del requerimiento, diff, rutas, repo ni costos; el id se sanea (sin espacios ni separadores de ruta);
- solo `urllib` de la stdlib, con tiempo límite de 5 s; best effort: un fallo de red JAMÁS llega a la tarea ni al scheduler (se envía en un hilo
  demonio y solo se registra en el log, sin el tema ni la URL);
- el servidor es un parámetro del constructor (las pruebas usan uno local falso); no se lee de ninguna variable de entorno.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import urllib.request
from collections.abc import Mapping

ENV_TOPIC = "ORQ_NTFY_TOPIC"
DEFAULT_SERVER = "https://ntfy.sh"
TIMEOUT_S = 5.0
FLUSH_S = 6.0
STATES = ("waiting_gate", "done", "failed")
GATES = ("GATE-PLAN", "GATE-CIERRE", "GATE-RELEASE", "HUMAN-INTERVENTION")
_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")
log = logging.getLogger("orquestador.notify")


def clean_id(task_id: str) -> str:
    """El id de la tarea sin nada que parezca ruta, repo o texto libre: solo `[A-Za-z0-9._-]`, máximo 40 caracteres."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(task_id))[:40] or "tarea"


def message(task_id: str, state: str, gate: str | None = None) -> str | None:
    """`<id> <estado> [gate]`. None si el estado no es de los notificables. El gate solo si es uno de los conocidos."""
    if state not in STATES:
        return None
    return " ".join(x for x in (clean_id(task_id), state, gate if state == "waiting_gate" and gate in GATES else None) if x)


class Notifier:
    def __init__(self, env: Mapping[str, str] | None = None, *, server: str = DEFAULT_SERVER, timeout: float = TIMEOUT_S,
                 flush_timeout: float = FLUSH_S) -> None:
        import os
        self._env = os.environ if env is None else env
        self.server = server.rstrip("/")
        self.timeout = timeout
        self.flush_timeout = flush_timeout
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self.last_status: int | None = None

    def topic(self) -> str | None:
        """El tema, solo de la variable de entorno. Vacío o con caracteres raros = sin tema (no se envía nada)."""
        t = (self._env.get(ENV_TOPIC) or "").strip()
        return t if _TOPIC.fullmatch(t) else None

    def notify(self, task_id: str, state: str, gate: str | None = None) -> threading.Thread | None:
        """Envía `<id> <estado> [gate]` en segundo plano. Nunca lanza ni espera. Devuelve el hilo (o None si no hay nada que enviar)."""
        text = message(task_id, state, gate)
        if text is None:
            return None
        return self.send_text(text)

    def send_text(self, text: str) -> threading.Thread | None:
        topic = self.topic()
        if topic is None:
            return None
        t = threading.Thread(target=self._post, args=(topic, text), name="ntfy", daemon=True)
        with self._lock:
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
        try:
            t.start()
        except Exception as e:  # noqa: BLE001 - best effort
            log.warning("ntfy: no se pudo lanzar el envío: %s", type(e).__name__)
            return None
        return t

    def _post(self, topic: str, text: str) -> None:
        try:
            req = urllib.request.Request(f"{self.server}/{topic}", data=text.encode("utf-8"), method="POST",
                                         headers={"Content-Type": "text/plain; charset=utf-8"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:      # noqa: S310 - esquema fijo (https) o servidor de pruebas local
                self.last_status = r.status
                r.read(1024)
        except Exception as e:  # noqa: BLE001 - jamás afecta a la tarea: solo al log, sin el tema ni la URL
            self.last_status = None
            log.warning("ntfy: no se pudo enviar (%s)", type(e).__name__)

    def flush(self) -> None:
        """Espera (con tope) a los envíos en curso: sin esto, el proceso podría terminar antes de mandar el `done` final."""
        with self._lock:
            pending = list(self._threads)
        deadline = time.monotonic() + self.flush_timeout
        for t in pending:
            t.join(max(0.0, deadline - time.monotonic()))
