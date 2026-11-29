"""Puertos por tarea para servir la app durante las pruebas E2E (Etapa 8), en MEMORIA.

Con `max_concurrent_tasks = 2` dos tareas que sirvan la misma app chocarían en el mismo puerto. Cada tarea recibe uno propio:
`base + sha256(task_id) % count` como punto de partida estable y, si está reservado por otra tarea o lo ocupa un proceso ajeno
(se prueba con un `bind` real a 127.0.0.1), el siguiente libre del rango. Nunca se entrega el puerto de otra tarea.

La reserva vive en memoria, igual que las reservas de gasto (ADR 0022): el candado de instancia garantiza un solo orquestador y la
reserva muere con el proceso, igual que los runs. Límite documentado: entre probar el puerto y que el servidor lo enlace hay una ventana
pequeña; la reserva y `reuseExistingServer: false` en la configuración de Playwright la acotan (un choque falla con un error claro).
"""
from __future__ import annotations

import hashlib
import socket
import threading
from collections.abc import Callable

from .errors import OrchestratorError


class NoFreePort(OrchestratorError):
    pass


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    """True si se puede enlazar el puerto ahora (sin SO_REUSEADDR: en Windows ese flag permite robar un puerto en uso)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


class PortAllocator:
    def __init__(self, base: int = 4400, count: int = 100, is_free: Callable[[int], bool] = port_is_free) -> None:
        if count < 1 or base < 1024 or base + count > 65536:
            raise ValueError("rango de puertos inválido")
        self.base, self.count, self._is_free = base, count, is_free
        self._by_task: dict[str, int] = {}
        self._lock = threading.Lock()

    def start_index(self, task_id: str) -> int:
        return int.from_bytes(hashlib.sha256(task_id.encode("utf-8")).digest()[:8], "big") % self.count

    def acquire(self, task_id: str) -> int:
        """Puerto de la tarea (idempotente: la misma tarea recibe siempre el mismo mientras lo tenga reservado)."""
        with self._lock:
            if task_id in self._by_task:
                return self._by_task[task_id]
            taken = set(self._by_task.values())
            start = self.start_index(task_id)
            for i in range(self.count):
                port = self.base + (start + i) % self.count
                if port not in taken and self._is_free(port):
                    self._by_task[task_id] = port
                    return port
            raise NoFreePort(f"no hay puertos libres en {self.base}-{self.base + self.count - 1} para la tarea {task_id}")

    def release(self, task_id: str) -> None:
        """Libera la reserva (idempotente)."""
        with self._lock:
            self._by_task.pop(task_id, None)

    def held(self) -> dict[str, int]:
        with self._lock:
            return dict(self._by_task)

    def release_all(self) -> None:
        with self._lock:
            self._by_task.clear()
