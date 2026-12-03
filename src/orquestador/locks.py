"""FileLockManager: dos tareas no escriben sobre los mismos archivos de un repo (criterio bloqueante 8).

- Bloquea por `(repo, ruta)` usando `plan_files` del plan aprobado (cubierto por el `plan_hash`) más los `.spec.ts` derivados
  (el Unit Tester escribe specs que el plan no lista).
- Toma TODO o NADA en una transacción `BEGIN IMMEDIATE`: nunca queda una tarea con bloqueos parciales.
- Una ruta es un conflicto si es igual a otra, o si una contiene a la otra (directorio contra archivo), sin distinguir
  mayúsculas (Windows).
- Los bloqueos son **por tarea, no por run**: se toman antes del primer nodo con escritura y se mantienen entre reintentos.
  Se liberan cuando la tarea termina (`done`, `failed`, `cancelled`). **Una tarea `interrupted`/en revisión humana los conserva**:
  un run con escritura interrumpido deja archivos a medias y otra tarea no debe entrar antes de que una persona decida.
- Viven en `domain.sqlite`: sobreviven a una caída del proceso.
- Espera máxima (`max_wait_s`, 60 min por defecto; `inf` = sin tope): pasada, la tarea va a HUMAN-INTERVENTION, salvo que
  `wait_while_holder_active` (por defecto sí) y TODAS las tareas que retienen los bloqueos sigan en un estado no terminal:
  el bloqueo se liberará solo, así que no vence. Si algún holder ya terminó, aplica el tope normal.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from .errors import OrchestratorError

TERMINAL = ("done", "failed", "cancelled")
HOLDER_TERMINAL = ("done", "failed", "blocked", "cancelled")   # un holder en estos estados ya no liberará solo la espera
_ABS = re.compile(r"^([A-Za-z]:|/|\\\\)")


class LockBusy(OrchestratorError):
    """Hay otra tarea escribiendo esos archivos: la tarea espera (no es un fallo)."""

    def __init__(self, conflicts: list["Conflict"]) -> None:
        self.conflicts = conflicts
        super().__init__("archivos en uso por otra tarea: " + ", ".join(
            f"{c.path} (tarea {c.holder})" for c in conflicts[:5]))


@dataclass(frozen=True)
class Conflict:
    path: str
    holder: str
    held_path: str


def normalize(path: str) -> str:
    """Ruta relativa canónica (posix, minúsculas, sin `./`, `..` ni barras dobles). Rechaza lo ambiguo."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise OrchestratorError(f"ruta de bloqueo inválida: {path!r}")
    p = path.strip().replace("\\", "/")
    if _ABS.match(p):
        raise OrchestratorError(f"ruta de bloqueo absoluta no permitida: {path!r}")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if not parts or any(s == ".." for s in parts):
        raise OrchestratorError(f"ruta de bloqueo inválida: {path!r}")
    return "/".join(parts).lower()


def overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def with_derived_specs(files: list[str]) -> list[str]:
    """`x/y.ts` -> también `x/y.spec.ts` (lo escribe el Unit Tester)."""
    out = list(files)
    for f in files:
        n = f.replace("\\", "/")
        if n.lower().endswith(".ts") and not n.lower().endswith((".spec.ts", ".d.ts")):
            out.append(n[:-3] + ".spec.ts")
    return out


FMT = "%Y-%m-%dT%H:%M:%SZ"


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, FMT).replace(tzinfo=timezone.utc)


class FileLockManager:
    def __init__(self, conn: sqlite3.Connection, *, max_wait_s: float = 3600.0,
                 wait_while_holder_active: bool = False,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.conn = conn
        self.max_wait_s = max_wait_s
        self.wait_while_holder_active = wait_while_holder_active
        self._now = now

    def _stamp(self) -> str:
        return self._now().strftime(FMT)           # un solo reloj (inyectable en pruebas) para `since` y la expiración

    # ---- consulta -----------------------------------------------------------------------
    def _requested(self, files: list[str]) -> dict[str, str]:
        return {normalize(f): f for f in with_derived_specs(files)}

    def conflicts(self, task_id: str, repo_short: str, files: list[str]) -> list[Conflict]:
        want = self._requested(files)
        held = self.conn.execute("SELECT path_norm, path, task_id FROM file_locks WHERE repo_short=? AND task_id<>?",
                                 (repo_short, task_id)).fetchall()
        return [Conflict(orig, holder, hp) for norm, orig in want.items()
                for hn, hp, holder in held if overlaps(norm, hn)]

    def held_by(self, task_id: str) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT path FROM file_locks WHERE task_id=? ORDER BY path_norm",
                                                (task_id,))]

    # ---- toma y liberación ----------------------------------------------------------------
    def try_acquire(self, task_id: str, repo_short: str, files: list[str]) -> list[Conflict]:
        """Todo o nada. Devuelve los conflictos (lista vacía = bloqueos tomados). Idempotente para la misma tarea."""
        want = self._requested(files)
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            conflicts = self.conflicts(task_id, repo_short, files)
            if conflicts:
                since = self.conn.execute("SELECT since FROM lock_waits WHERE task_id=?", (task_id,)).fetchone()
                holders = ", ".join(sorted({c.holder for c in conflicts}))
                self.conn.execute(
                    "INSERT INTO lock_waits (task_id, repo_short, files_json, since, holders) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(task_id) DO UPDATE SET files_json=excluded.files_json, holders=excluded.holders",
                    (task_id, repo_short, json.dumps(sorted(want.values())), since[0] if since else self._stamp(), holders))
            else:
                now = self._stamp()
                for norm, orig in want.items():
                    self.conn.execute("INSERT OR IGNORE INTO file_locks VALUES (?, ?, ?, ?, ?)",
                                      (repo_short, norm, orig, task_id, now))
                self.conn.execute("DELETE FROM lock_waits WHERE task_id=?", (task_id,))
            self.conn.commit()
            return conflicts
        except BaseException:
            self.conn.rollback()
            raise

    def release(self, task_id: str) -> int:
        n = self.conn.execute("DELETE FROM file_locks WHERE task_id=?", (task_id,)).rowcount
        self.conn.execute("DELETE FROM lock_waits WHERE task_id=?", (task_id,))
        self.conn.commit()
        return n

    def release_finished_tasks(self) -> list[str]:
        """Libera los bloqueos de tareas terminadas (p. ej. tras una caída). Las demás los conservan."""
        rows = self.conn.execute(
            "SELECT DISTINCT l.task_id FROM file_locks l JOIN tasks t ON t.id=l.task_id "
            f"WHERE t.status IN ({','.join('?' * len(TERMINAL))})", TERMINAL).fetchall()
        freed = [r[0] for r in rows]
        for t in freed:
            self.release(t)
        self.conn.execute("DELETE FROM lock_waits WHERE task_id IN (SELECT id FROM tasks WHERE status IN (%s))"
                          % ",".join("?" * len(TERMINAL)), TERMINAL)
        self.conn.commit()
        return freed

    # ---- espera ---------------------------------------------------------------------------
    def _statuses(self, task_ids: list[str]) -> dict[str, str]:
        if not task_ids:
            return {}
        rows = self.conn.execute(
            f"SELECT id, status FROM tasks WHERE id IN ({','.join('?' * len(task_ids))})", task_ids).fetchall()
        return {r[0]: r[1] for r in rows}

    def waiting_expired(self, task_id: str) -> bool:
        if math.isinf(self.max_wait_s):
            return False
        row = self.conn.execute("SELECT since, repo_short, files_json FROM lock_waits WHERE task_id=?",
                                (task_id,)).fetchone()
        if row is None:
            return False
        if (self._now() - _parse(row[0])).total_seconds() < self.max_wait_s:
            return False
        if self.wait_while_holder_active:
            holders = sorted({c.holder for c in self.conflicts(task_id, row[1], json.loads(row[2]))})
            if holders:
                st = self._statuses(holders)
                # un holder sin fila en `tasks` no cuenta como vivo
                if all(st.get(h) is not None and st[h] not in HOLDER_TERMINAL for h in holders):
                    return False
        return True

    def reset_wait(self, task_id: str) -> None:
        self.conn.execute("DELETE FROM lock_waits WHERE task_id=?", (task_id,))
        self.conn.commit()

    def ready(self, task_id: str) -> bool:
        """¿Vale la pena reintentar la tarea en espera? (ya se pueden tomar los bloqueos, o venció la espera)."""
        row = self.conn.execute("SELECT repo_short, files_json FROM lock_waits WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            return True
        return not self.conflicts(task_id, row[0], json.loads(row[1])) or self.waiting_expired(task_id)

    def acquire_for_task(self, task_id: str, plan_files: list[str]) -> str:
        """Usado por el nodo `acquire_locks`. Devuelve 'acquired' o 'expired'; lanza LockBusy si hay que esperar."""
        row = self.conn.execute("SELECT repo_short FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise OrchestratorError(f"tarea desconocida para bloquear archivos: {task_id}")
        conflicts = self.try_acquire(task_id, row[0], plan_files)
        if not conflicts:
            return "acquired"
        if self.waiting_expired(task_id):
            self.reset_wait(task_id)               # tras la decisión humana la espera empieza de nuevo
            return "expired"
        raise LockBusy(conflicts)
