"""Cableado de producción del grafo: verificación cruzada, bloqueos de archivos, capa 3, interrupciones y memoria.

`build_graph` EXIGE un `Wiring`. Un `Wiring` de producción debe tener todas sus piezas (`require_complete`); solo
`Wiring.for_tests()` (marcado `unwired`) permite omitirlas, y una prueba verifica que ningún código de `src/` lo use.
Así no existe un camino de producción que construya el grafo sin verificador, sin bloqueos o sin capa 3.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from ..errors import ConfigError
from ..git.changes import changed_paths, verify_changes
from ..git.guard import GitGuard
from ..journal import NodeJournal
from ..locks import FileLockManager
from ..memory.retrieval import select
from ..memory.safety import verify_memory_excluded, verify_memory_not_tracked
from ..memory.store import MemoryStore
from ..plan_owners import NODE_OWNER, delta, delta_violations, fingerprint
from ..recovery import unresolved_interruption
from .gates import ReleaseVerifier
from .state import TaskState

if TYPE_CHECKING:
    from ..agents.nodes import AgentRuntime

WriteVerifier = Callable[..., list[str]]                      # (estado, nodo[, huella previa]) -> violaciones de la capa 3
InterruptionGuard = Callable[[str, str], str | None]        # (task_id, agente) -> motivo si no debe reejecutarse

# Segunda barrera (unión total): los cambios del worktree entero deben caer en el plan o en las zonas de los testers. Vale lo mismo para todo
# nodo con escritura porque el worktree ARRASTRA lo que dejaron los nodos anteriores (p. ej. el reintento del implementer tras los testers en
# `verify`). La barrera por nodo es el DELTA del run (`plan_owners`): cada nodo solo puede cambiar archivos de su dueño.
TESTER_ZONES = ["*.spec.ts", "e2e/*", "src/test/*"]     # src/test/*: pruebas de un repo Gradle (Etapa 12 F3c)
NODE_EXTRA_PATTERNS = {n: list(TESTER_ZONES) for n in ("implementer", "verify_unit", "verify_e2e", "release")}
# El ADR del modo full lo escribe el ORQUESTADOR tras final_validator (adr_flow); solo la barrera del cierre lo admite. Ningún nodo con
# agente lo posee (`owner_of` = orchestrator), así que su delta nunca puede tocarlo.
NODE_EXTRA_PATTERNS["release"].append("docs/adr/*")


class Layer3:
    """Capa 3: (1) DELTA del run ⊆ archivos del dueño del nodo (huella tomada ANTES del run) y (2) unión total ⊆ plan + zonas de testers.
    Nunca revierte. Sin worktree conocido, o sin huella previa en un nodo con escritura, es una violación (no se puede verificar = no se aprueba)."""

    def __init__(self, guard: GitGuard, worktree_of: Callable[[str], Path | None]) -> None:
        self.guard, self.worktree_of = guard, worktree_of

    def snapshot(self, state: TaskState) -> dict[str, str] | None:
        """Huella (hash de contenido) de lo que el worktree ya trae distinto de HEAD. None si no se puede tomar."""
        wt = self.worktree_of(state.task_id)
        if wt is None:
            return None
        try:
            return fingerprint(Path(wt), changed_paths(self.guard, Path(wt)))
        except Exception:  # noqa: BLE001 - sin huella no hay delta: el verificador lo reporta como violación
            return None

    def __call__(self, state: TaskState, node: str, before: dict[str, str] | None = None) -> list[str]:
        wt = self.worktree_of(state.task_id)
        if wt is None:
            return [f"no se conoce el worktree de la tarea {state.task_id}: no se puede verificar"]
        out: list[str] = []
        if node in NODE_OWNER:
            if before is None:
                out.append(f"sin la huella previa al run de {node}: no se puede calcular su delta")
            else:
                changed = changed_paths(self.guard, Path(wt))
                bad = delta_violations(node, state.plan_files, delta(before, fingerprint(Path(wt), changed)))
                out += [f"cambio fuera de los archivos de su dueño ({NODE_OWNER[node]}): {p}" for p in bad]
        allowed = list(state.plan_files) + NODE_EXTRA_PATTERNS.get(node, [])
        rep = verify_changes(self.guard, Path(wt), allowed)
        return out + [f"cambio fuera del plan: {p}" for p in rep.unexpected]


def make_layer3_verifier(guard: GitGuard, worktree_of: Callable[[str], Path | None]) -> WriteVerifier:
    return Layer3(guard, worktree_of)


def make_interruption_guard(conn: sqlite3.Connection) -> InterruptionGuard:
    return lambda task_id, agent: unresolved_interruption(conn, task_id, agent)


class MemoryWiring:
    """Memoria local: contexto para los agentes y resumen de tarea (solo el orquestador escribe)."""

    def __init__(self, conn: sqlite3.Connection, repo_path_of: Callable[[str], Path], guard: GitGuard) -> None:
        self.conn = conn
        self.repo_path_of = repo_path_of
        self.guard = guard

    def _repo(self, task_id_or_short: str, *, by_task: bool) -> Path:
        short = task_id_or_short
        if by_task:
            row = self.conn.execute("SELECT repo_short FROM tasks WHERE id=?", (task_id_or_short,)).fetchone()
            if row is None:
                raise ConfigError(f"tarea desconocida: {task_id_or_short}")
            short = row[0]
        return Path(self.repo_path_of(short))

    def context_for(self, repo_short: str, plan_files: list[str], keywords: list[str] | tuple[str, ...] = ()) -> str:
        """Texto para `LaunchSpec.memory_context` ('' si no hay nada relevante). Las 'proposed' nunca se inyectan."""
        from ..adr_flow import adr_context
        repo = self.repo_path_of(repo_short)
        adrs = adr_context(Path(repo))                     # ADR 0032: decisiones aceptadas, también como DATOS NO CONFIABLES
        if not (Path(repo) / ".orchestrator").is_dir():
            return adrs
        mem = select(MemoryStore(Path(repo)), list(plan_files), list(keywords)).text
        return "\n".join(x for x in (adrs, mem) if x)

    def record_summary(self, state: TaskState) -> str | None:
        """Resumen de la tarea en `.orchestrator/memory`. SOLO tras superar la capa 3 (lo exige el llamador) y solo si
        la memoria no está rastreada por Git. Devuelve el id de la entrada o None si la memoria no está inicializada."""
        repo = self._repo(state.task_id, by_task=True)
        if not (repo / ".orchestrator").is_dir():
            return None
        verify_memory_excluded(self.guard, repo)          # exclusión EN VIGOR (con el directorio vacío Git no ve nada)
        verify_memory_not_tracked(self.guard, repo)
        store = MemoryStore(repo)
        entry = store.write_task_summary(
            state.task_id, summary=state.plan.splitlines()[0] if state.plan else "(sin plan)",
            files_changed=list(state.plan_files), results={k: v.status for k, v in state.results.items()},
            decisions=[], pitfalls=[], agent="orquestador")
        return entry.id


@dataclass(frozen=True)
class Wiring:
    release_verifier: ReleaseVerifier | None = None
    locks: FileLockManager | None = None
    write_verifier: WriteVerifier | None = None
    interruption_guard: InterruptionGuard | None = None
    memory: MemoryWiring | None = None
    node_journal: NodeJournal | None = None
    cierre_verifier: ReleaseVerifier | None = None   # GATE-CIERRE (modo experiment)
    agents: "AgentRuntime | None" = None            # agentes REALES; None = nodos stub (solo ensayos con --stub-nodes)
    release_flow: object | None = None              # ReleaseFlow (9.5): recálculo del release_hash y aborto; obligatorio con agentes REALES
    adr: object | None = None                       # AdrWiring (ADR 0032): ADR automático; None = no se escriben ADR
    unwired: bool = False          # SOLO pruebas: permite piezas ausentes

    @staticmethod
    def for_tests(**parts) -> "Wiring":
        return Wiring(unwired=True, **parts)

    def require_complete(self) -> None:
        missing = [n for n in ("release_verifier", "locks", "write_verifier", "interruption_guard", "memory", "node_journal", "cierre_verifier")
                   if getattr(self, n) is None]
        if missing and not self.unwired:
            raise ConfigError("el grafo de producción exige todas sus piezas; faltan: " + ", ".join(missing))
        if self.agents is not None and self.release_flow is None and not self.unwired:
            raise ConfigError("con agentes REALES el grafo exige `release_flow` (recálculo del release_hash antes de publicar)")

    def with_parts(self, **parts) -> "Wiring":
        return replace(self, **parts)
