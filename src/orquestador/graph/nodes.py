"""Nodos stub del grafo. Los nodos reales (Etapa 7) llamarán a `claude -p` vía ClaudeRunner."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from langchain_core.runnables import RunnableConfig

from ..errors import ConfigError
from ..journal import checkpoint_is_durable
from ..runner.runner import RateLimited
from ..release_flow import RELEASE_NOT_IMPLEMENTED
from .agents import NODE_AGENTS, WRITING_NODES
from .state import NodeResult, TaskState

if TYPE_CHECKING:
    from .wiring import Wiring

NEVER = 10**9


class ExecLog:
    """Bitácora JSONL de ejecuciones de nodos (evidencia de pruebas; sobrevive a un kill)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def record(self, task_id: str, node: str, event: str) -> None:
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "task": task_id, "node": node,
                                "event": event}) + "\n")

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines() if x]

    def count(self, node: str, event: str = "start", task: str | None = None) -> int:
        return sum(1 for e in self.entries() if e["node"] == node and e["event"] == event
                   and (task is None or e["task"] == task))


@dataclass
class Behavior:
    fail_nodes: set[str] = field(default_factory=set)       # lanzan RuntimeError
    fail_unit_result: bool = False                           # unit devuelve resultado "failed"
    unit_not_run: bool = False                               # unit devuelve "no_ejecutado" (regla del final_validator)
    reject_reviews: int = 0                                  # el reviewer rechaza las N primeras
    delays: dict[str, float] = field(default_factory=dict)  # segundos por nodo
    plan_text: str = "Plan stub"
    plan_files: list[str] = field(default_factory=lambda: ["src/app/example.ts"])
    implementer_hook: Callable[[str], None] | None = None   # simula el run del implementer (pruebas)
    start_hook: Callable[[str, str], None] | None = None    # (task_id, nodo) al iniciar un nodo (pruebas: runs en vuelo)
    after_end_hook: Callable[[str, str], None] | None = None  # (task_id, nodo) tras `node_end`, ANTES del checkpoint (pruebas: caída)
    log: ExecLog | None = None
    fail_tasks: set[str] = field(default_factory=set)       # tareas cuyo analista falla


NodeFn = Callable[[TaskState], Awaitable[dict]]


def plan_hash(plan: str, files: list[str] | tuple[str, ...] = ()) -> str:
    """sha256(plan + archivos): el hash aprobado cubre también la lista de archivos del plan."""
    return hashlib.sha256((plan + "\n" + json.dumps(sorted(files))).encode("utf-8")).hexdigest()


def make_nodes(b: Behavior, w: "Wiring | None" = None, checkpointer=None) -> dict[str, NodeFn]:
    """Nodos del grafo. `w` (Wiring) aporta bloqueos de archivos, capa 3, guarda de interrupciones y memoria."""
    def wrap(name: str, fn: Callable[[TaskState], dict]) -> NodeFn:
        async def node(state: TaskState, config: RunnableConfig) -> dict:
            writes = name in WRITING_NODES
            journal = w.node_journal if (writes and w is not None) else None
            if writes and w is not None and w.interruption_guard is not None:
                # Un nodo con escritura NUNCA se reejecuta solo tras una caída (criterio 1 de la Etapa 7):
                # se comprueba ANTES de lanzar nada, y un nodo detenido así no cuenta como iniciado.
                why = next((r for r in (w.interruption_guard(state.task_id, ag) for ag in NODE_AGENTS[name]) if r), None)
                if why:
                    if b.log:
                        b.log.record(state.task_id, name, "halt-interrupted")
                    return {"halt": f"interrumpido ({name}): {why}"}
            jid = None
            if journal is not None:
                # Criterio 13: node_start sin node_end, o node_end sin checkpoint => HUMAN-INTERVENTION, nunca reejecutar.
                conf = config.get("configurable") or {}
                # `checkpoint_map[""]` = checkpoint desde el que arranca ESTE paso (el que lo tiene en `next`); es estable al reanudar.
                ckpt = conf.get("checkpoint_id") or (conf.get("checkpoint_map") or {}).get("") or ""
                why = journal.check_resume(state.task_id, name, ckpt)
                if not why and checkpointer is not None and not await checkpoint_is_durable(checkpointer, conf, ckpt):
                    why = (f"el checkpoint de LangGraph desde el que arranca '{name}' no es durable (¿durabilidad no `sync`?): "
                           "una caída podría reejecutarlo sin que la bitácora lo detecte; no se lanza el agente")
                if why:
                    if b.log:
                        b.log.record(state.task_id, name, "halt-journal")
                    return {"halt": f"bitácora ({name}): {why}"}
                jid = journal.start(state.task_id, name, ckpt)            # ANTES de lanzar el agente
            if b.log:
                b.log.record(state.task_id, name, "start")
            if b.start_hook:
                b.start_hook(state.task_id, name)
            if b.delays.get(name):
                await asyncio.sleep(b.delays[name])
            if name in b.fail_nodes or (name == "analista" and state.task_id in b.fail_tasks):
                if jid is not None:
                    journal.end(jid, "error")
                raise RuntimeError(f"fallo simulado en {name}")
            snap = getattr(w.write_verifier, "snapshot", None) if (writes and w is not None) else None
            before = snap(state) if snap is not None else None         # huella del worktree ANTES del run (capa 3 por delta, 9.4a)
            try:
                out = fn(state)
                if inspect.isawaitable(out):          # los nodos reales son asíncronos (ClaudeRunner)
                    out = await out
            except RateLimited as e:
                # Límite de tasa con los reintentos agotados: NO es un fallo del agente ni gasta los reintentos reviewer->implementer;
                # la tarea va a HUMAN-INTERVENTION con el motivo y, al aprobar, se retoma en ESTE nodo.
                out = {"halt": f"límite de tasa ({name}): {e}", "rate_limited_node": name}
                if not state.plan_hash:
                    # Aún no hay plan (p. ej. el analista agotó los reintentos): el gate humano necesita un hash que `gate show`
                    # lea del checkpoint y que la decisión verifique. Es un marcador; cuando el analista termine, lo sustituye.
                    marker = f"(todavía no hay plan: '{name}' no pudo completarse)\n{out['halt']}"
                    out.update(plan=marker, plan_files=[], plan_hash=plan_hash(marker, []))
                if b.log:
                    b.log.record(state.task_id, name, "halt-rate-limit")
            except Exception:
                if jid is not None:
                    journal.end(jid, "error")           # un error normal queda registrado; una caída del proceso NO
                raise
            if state.rate_limited_node and "rate_limited_node" not in out:
                out = {**out, "rate_limited_node": ""}  # el nodo retomado terminó bien
            if jid is not None:
                journal.end(jid, "ok")                  # node_end con el hash del worktree al terminar
            if writes and b.after_end_hook:
                b.after_end_hook(state.task_id, name)   # pruebas: caída entre node_end y el checkpoint
            if writes and w is not None and w.write_verifier is not None:
                # Capa 3 tras CADA run con escritura: un fallo detiene el run y manda la tarea a revisión humana.
                viol = w.write_verifier(state, name, before) if snap is not None else w.write_verifier(state, name)
                if viol:
                    out = {**out, "halt": f"capa3 ({name}): " + "; ".join(viol[:5])}
                    if b.log:
                        b.log.record(state.task_id, name, "halt-layer3")
            if name in ("release", "cierre") and w is not None and not state.halt:
                out = _release_with_memory(state, out, w)
            if w is not None and w.adr is not None and not state.halt and not out.get("halt") and out.get("status") != "failed":
                out = _with_adr(name, state, out, w.adr)
            if b.log:
                b.log.record(state.task_id, name, "end")
            return out
        return node

    def _release_with_memory(state: TaskState, out: dict, w: "Wiring") -> dict:
        """El resumen de la tarea se escribe SOLO si la capa 3 sigue pasando al cierre."""
        if w.write_verifier is not None:
            viol = w.write_verifier(state, "release")
            if viol:
                return {"status": "failed", "detail": "capa 3 falló al cierre: " + "; ".join(viol[:3])}
        if w.memory is not None and out.get("status") != "failed":
            w.memory.record_summary(state)         # un release que falla cerrado (9.4b: sin publicación) NO deja resumen de tarea en memoria
        return out

    def _with_adr(name: str, state: TaskState, out: dict, adr) -> dict:
        """ADR 0032. full: tras final_validator, en el worktree (antes de GATE-RELEASE, entra en el release_hash). Sin publicación: al cerrar,
        en `.orchestrator/adr/` como proposed. Un fallo NO bloquea la tarea: queda visible en `adr.error` (y en el cuerpo del PR)."""
        if name == "final_validator" and state.mode == "full":
            fn = adr.for_release
        elif name in ("cierre", "finish_analysis"):
            fn = adr.for_local
        else:
            return out
        try:
            res = fn(state)
        except Exception as e:  # noqa: BLE001 - el ADR es documentación: no tumba la tarea, pero el fallo queda registrado
            res = {"error": f"{type(e).__name__}: {e}"[:300]}
        if b.log:
            b.log.record(state.task_id, name, "adr" if res and "error" not in res else "adr-none" if not res else "adr-error")
        return {**out, "adr": res} if res else out

    def acquire_locks(s: TaskState) -> dict:
        if w is None or w.locks is None:
            return {}
        # LockBusy (hay que esperar) lo atiende el scheduler: la tarea pasa a `waiting_lock`, no falla.
        if w.locks.acquire_for_task(s.task_id, list(s.plan_files)) == "expired":
            return {"lock_timeout": True,
                    "detail": "espera de bloqueos de archivos vencida: requiere intervención humana"}
        return {"lock_timeout": False}

    def analista(s: TaskState) -> dict:
        plan = f"{b.plan_text}\nTarea: {s.task_id}"
        files = list(b.plan_files)
        return {"plan": plan, "plan_files": files, "plan_hash": plan_hash(plan, files)}

    def implementer(s: TaskState) -> dict:
        if b.implementer_hook:
            b.implementer_hook(s.task_id)
        return {"review_ok": None}

    def reviewer(s: TaskState) -> dict:
        if s.retries < b.reject_reviews:
            return {"review_ok": False, "retries": s.retries + 1}
        return {"review_ok": True}

    def verify_unit(s: TaskState) -> dict:
        if b.unit_not_run:                                     # pruebas: el unit no se ejecutó
            return {"results": {"unit": NodeResult(status="no_ejecutado")}}
        ok = not b.fail_unit_result
        return {"results": {"unit": NodeResult(status="ok" if ok else "failed")}}

    def verify_e2e(s: TaskState) -> dict:
        if s.e2e_applicable and not s.e2e_available:
            return {"results": {"e2e": NodeResult(status="no_ejecutado", detail="e2e requerido pero no disponible en este repo")}}
        r = NodeResult(status="ok" if s.e2e_applicable else "no_aplica")
        return {"results": {"e2e": r}}

    def verify_final(s: TaskState) -> dict:
        """Modos verify y full: decide Python, solo con lo que EJECUTÓ el orquestador (agents/verify.py::decide_verify); sin modelo.
        `verify_final` cierra en GATE-CIERRE y `final_validator` (full) en GATE-RELEASE: dos nodos, UNA sola decisión. Regla de la persona
        responsable: unit NO ejecutado = NO aprobado (nunca se interpreta como "no aplica" ni como OK)."""
        from ..agents.verify import decide_verify
        why = decide_verify(s, require_evidence=w is not None and w.agents is not None)
        if why:
            return {"status": "failed", "detail": "verificación no aprobada: " + "; ".join(why)}
        return {"detail": "verificación aprobada: build, revisión, unit y e2e en verde según el orquestador"}

    final_validator = verify_final

    def release(s: TaskState) -> dict:
        """FAIL-CLOSED: la publicación NO existe hasta 9.6. Con `release_flow` (9.5) primero RECALCULA el release_hash y aborta si cambió; sin pasos
        reales deja la tarea en `failed` («publicación no implementada»). Aprobar GATE-RELEASE no publica nada."""
        if w is not None and w.release_flow is not None:
            out = w.release_flow.run(s.task_id, s.model_dump())
            return {"status": out["status"], "detail": out["detail"]}
        return {"status": "failed", "detail": RELEASE_NOT_IMPLEMENTED}

    def prepare_worktree(s: TaskState) -> dict:          # stub: sin repo real no hay worktree que preparar
        return {}

    def build_check(s: TaskState) -> dict:               # stub: el build real lo ejecuta el orquestador (agents/build.py)
        return {}

    def cierre(s: TaskState) -> dict:
        """Cierra un experimento tras GATE-CIERRE: NO publica nada (ni commit ni push); la rama local queda sin publicar."""
        return {"status": "done", "detail": "experimento cerrado: rama local sin publicar"}

    def finish_analysis(s: TaskState) -> dict:
        return {"status": "done", "detail": "análisis aceptado: no se implementa nada"}

    fns = dict(prepare_worktree=prepare_worktree, analista=analista, acquire_locks=acquire_locks, implementer=implementer,
               build_check=build_check, reviewer=reviewer, verify_unit=verify_unit, verify_e2e=verify_e2e,
               verify_final=verify_final, final_validator=final_validator, release=release, cierre=cierre,
               finish_analysis=finish_analysis)
    if w is not None and w.agents is not None:
        # Agentes REALES: solo si TODOS los que usan los nodos están registrados (graph/registry.py); nunca una mezcla silenciosa.
        from .registry import REAL_AGENTS
        from ..agents.nodes import make_real_nodes
        needed = {"analista", "ux_validator", "frontend_implementer", "code_reviewer", "unit_tester", "e2e_tester", "final_validator"}
        if not needed <= REAL_AGENTS:
            raise ConfigError(f"agentes reales sin registrar en REAL_AGENTS: {sorted(needed - REAL_AGENTS)}")
        fns.update(make_real_nodes(w.agents))
    return {name: wrap(name, fn) for name, fn in fns.items()}
