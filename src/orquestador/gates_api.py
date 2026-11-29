"""Decisiones humanas sobre gates. Solo registra la decisión; el scheduler reanuda el grafo."""
from __future__ import annotations

import json
import re
import sqlite3

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from . import gate_fingerprint
from .db import tasks as T
from .errors import GateError, OrchestratorError  # noqa: F401  (GateError vive en errors.py: la usa también db/tasks.py)
from .gate_snapshot import NO_SNAPSHOT_TEXT, OK, SIN_SNAPSHOT, decided_before_v7, read_snapshot

SNAPSHOT_FAILED_TEXT = "snapshot no disponible: falló al abrir; ver errors"
SNAPSHOT_UNKNOWN_TEXT = "sin snapshot (no se pudo determinar si el gate es anterior a v7: no hay respaldo domain.v6.* junto a la base; ver errors)"
from .persistence import read_state_values

HASH_PREFIX_LEN = 8


def resume_hint(decision: str, task_id: str) -> str:
    """Texto tras registrar la decisión. `gate approve|reject` SOLO registra. Si hay un `run --watch` vivo, ese proceso reanuda solo;
    si no, hace falta otro `run` (con o sin `--watch`)."""
    tid = task_id if re.fullmatch(r"[A-Za-z0-9._-]+", task_id) else json.dumps(task_id)
    effect = "se reanudará" if decision == "approved" else "se cancelará"
    return (f"La tarea {task_id} NO avanza sola: sigue en waiting_gate.\n"
            f"Si ya tienes `orq run --real --watch --tasks {tid}` en otra consola, basta esta decisión ({effect}).\n"
            f"Si no, desde tu consola (tecleas el id una sola vez al arrancar):\n"
            f"    orq run --real --watch --tasks {tid}\n"
            f"o un run puntual: orq run --real --tasks {tid}\n"
            f"(--max-usd N es opcional). Con ese run la decisión registrada {effect}.")

def gate_info(row: tuple, task_id: str, vals: dict) -> dict:
    """`info` de un gate a partir de su fila y del estado del checkpoint (tolerante: el snapshot se toma también al abrir gates sin plan)."""
    return {"gate_id": row[0], "gate": row[1], "task_id": task_id, "plan": vals.get("plan") or "",
            "plan_files": list(vals.get("plan_files") or []), "plan_hash": vals.get("plan_hash") or "", "row_hash": row[2],
            "mode": vals.get("mode", "full")}


def render_gate(info: dict) -> str:
    """El texto completo de `gate show` de un gate pendiente: es EXACTAMENTE lo que se congela en el snapshot."""
    files = "".join(f"\n  - {f}" for f in info["plan_files"]) or " (ninguno)"
    return "\n".join([f"{info['gate']} de {info['task_id']} (modo {info['mode']})\n", info["plan"], "\nArchivos del plan:" + files,
                      info["evidence"], f"\nplan_hash: {info['plan_hash']}"])


def make_gate_snapshotter(conn: sqlite3.Connection, logs_dir, evidence, fingerprint=None):
    """Hook del scheduler: al abrir un gate congela su evidencia (`gate_snapshot.write_snapshot`). `evidence(info, vals) -> str`.
    10a.3: al abrir GATE-CIERRE fija también su huella (`fingerprint(task_id, vals)`, la misma función que usa la decisión)."""
    from .gate_snapshot import write_snapshot

    def hook(task_id: str, gate_id: int, gate: str, vals: dict) -> dict:
        row = T.gate_row(conn, gate_id)
        info = gate_info(row, task_id, vals)
        info["evidence"] = evidence(info, vals)
        snap = write_snapshot(conn, logs_dir, task_id, gate_id, gate, render_gate(info))
        if fingerprint is not None and gate == "GATE-CIERRE":
            gate_fingerprint.record(conn, gate_id, fingerprint(task_id, vals))
        return snap
    return hook


async def show_gate(saver: AsyncSqliteSaver, conn: sqlite3.Connection, task_id: str, evidence=None, release_draft=None) -> dict:
    """Gate PENDIENTE: plan completo y hash leídos del checkpoint (estado actual) + evidencia calculada (`evidence.py`).
    Gate DECIDIDO (p. ej. la tarea ya está `done` y el worktree no existe): decisión, quién y cuándo, y el snapshot inmutable
    (`info["decided"]` True; `info["snapshot"]` = `read_snapshot`)."""
    row = T.latest_gate(conn, task_id)
    if row is None:
        raise GateError(f"La tarea {task_id} no tiene gates")
    if row[3] != "pending":
        g = T.gate_row(conn, row[0])
        snap = read_snapshot(conn, g[0])
        return {"decided": True, "gate_id": g[0], "gate": g[1], "task_id": task_id, "plan_hash": g[2], "status": g[3],
                "requested_at": g[4], "decided_at": g[5], "decided_by": g[6], "snapshot": snap,
                "current_status": T.get_status(conn, task_id),
                "pre_v7": decided_before_v7(conn, g[5]) if snap["status"] == SIN_SNAPSHOT else None}
    vals = await read_state_values(saver, task_id)
    if not vals or not vals.get("plan_hash"):
        raise GateError(f"Sin plan en el checkpoint de {task_id}")
    info = gate_info(row, task_id, vals)
    info["vals"] = vals                                    # 10a.3: la decisión recalcula la huella con el estado vivo
    info["plan_hash"] = vals["plan_hash"]
    info["evidence"] = evidence(info, vals) if evidence is not None else ""
    if info["gate"] == "GATE-RELEASE" and release_draft is not None:        # 9.5: el hash de la publicación, EN VIVO (lo que se tecleará y se ligará)
        try:
            info["release_draft"] = release_draft(task_id, vals)          # 10a.2: la confirmación muestra slug, ramas y hash del mismo borrador
            info["release_hash"] = info["release_draft"].release_hash
        except Exception as e:  # noqa: BLE001
            raise GateError(f"no se pudo calcular el release_hash de la publicación: {type(e).__name__}: {e}") from e
    return info


def render_snapshot(s: dict, pre_v7: bool | None) -> list[str]:
    """Bloque del snapshot de un gate decidido: el texto solo si está OK; FALTA, ALTERADO o sin snapshot se dicen sin mostrar nada.
    Lo usan `gate show` y la TUI (10a.1): un único formato de verificación."""
    if s["status"] == OK:
        return [f"Snapshot de la evidencia (inmutable, sha256 {s['expected']} verificado): {s['path']}", "", s["text"]]
    if s["status"] == "FALTA":
        return [f"FALTA el snapshot de la evidencia: {s['path']} (hash registrado {s['expected']})"]
    if s["status"] == "ALTERADO":
        return [f"ALTERADO: el snapshot {s['path']} ya no coincide con su hash. Registrado {s['expected']}, actual {s['actual']}.",
                "No se muestra su contenido: no es confiable."]
    return [{True: NO_SNAPSHOT_TEXT, False: SNAPSHOT_FAILED_TEXT}.get(pre_v7, SNAPSHOT_UNKNOWN_TEXT)]


def render_decided(info: dict) -> str:
    """Texto de `gate show` para un gate ya decidido."""
    verb = "APROBADO" if info["status"] == "approved" else "RECHAZADO"
    L = [f"{info['gate']} de {info['task_id']}: {verb} por {info['decided_by']} el {info['decided_at']} (pedido el {info['requested_at']})",
         f"plan_hash: {info['plan_hash']}",
         f"ESTADO ACTUAL de la tarea: {info.get('current_status', '?')} (lo de abajo es la evidencia CONGELADA al abrir el gate)", ""]
    return "\n".join(L + render_snapshot(info["snapshot"], info.get("pre_v7")))


def _cierre_check(gate_id: int, task_id: str, vals: dict, fingerprint):
    """10a.3: comprobación de GATE-CIERRE dentro de la transacción: la huella fijada al abrir el gate frente a la viva."""
    def check(c: sqlite3.Connection) -> None:
        fixed = gate_fingerprint.stored(c, gate_id)
        if fixed is None:
            raise GateError("GATE-CIERRE sin huella fijada (gate abierto antes de la v8 o sin cálculo al abrir): rechaza el gate y crea "
                            "una tarea nueva con el mismo requerimiento (recuperación de GATE-RELEASE)")
        live = fingerprint(task_id, vals)
        moved = gate_fingerprint.changed(fixed, live)
        if moved:
            raise GateError("cambió " + ", ".join(gate_fingerprint.NAMES[k] for k in moved) + " desde que se abrió el gate: "
                            "rechaza el gate y crea una tarea nueva con el mismo requerimiento (recuperación de GATE-RELEASE)")
    return check


async def decide(saver: AsyncSqliteSaver, conn: sqlite3.Connection, task_id: str, decision: str,
                 *, tty_ok: bool, user: str, typed_prefix: str | None = None, release_draft=None, fingerprint=None,
                 allow_no_fingerprint: bool = False, auto: bool = False, chat: bool = False) -> dict:
    """Registra approve/reject. Exige TTY salvo `auto=True` (solo GATE-CIERRE when_green, usuario `auto:when_green`).
    Approve exige el prefijo del hash ACTUAL (en GATE-RELEASE, el del `release_hash` de la publicación)."""
    if decision not in ("approved", "rejected"):
        raise GateError(f"Decisión inválida: {decision}")
    if auto:
        from .auto_cierre import AUTO_USERS
        if decision != "approved" or user not in AUTO_USERS:
            raise GateError("auto solo permite approved por un usuario automático (auto:when_green | auto:low_risk | auto:release_green)")
    elif chat:                                              # ADR 0035: el que habilita `gates.chat` es el CLI; aquí, usuario y gate
        from .auto_cierre import CHAT_PREFIX
        if not user.startswith(CHAT_PREFIX) or len(user) <= len(CHAT_PREFIX):
            raise GateError(f"una decisión desde el chat exige un usuario {CHAT_PREFIX}<persona>")
    elif not tty_ok:
        raise GateError("Las decisiones de gate exigen una terminal interactiva (TTY)")
    if not user:
        raise GateError("No se pudo determinar el usuario del SO")
    info = await show_gate(saver, conn, task_id, None, release_draft)
    if info.get("decided"):
        raise GateError(f"La tarea {task_id} no tiene un gate pendiente")
    if auto and info["gate"] != AUTO_USERS[user]:          # cada usuario automático, SOLO su gate; RELEASE y HUMAN nunca
        raise GateError(f"auto no aplica a {info['gate']} con {user}: solo {AUTO_USERS[user]}")
    if chat and info["gate"] != "GATE-PLAN":                # RELEASE (salvo auto en verde), CIERRE y HUMAN siguen en consola
        raise GateError(f"desde el chat solo se decide GATE-PLAN; {info['gate']} se decide en consola (`gate approve`)")
    if auto or chat:                                        # Etapa 12 §5: backend/devops nunca por auto ni chat (defensa en profundidad)
        from .linked import human_only_reason
        why = human_only_reason(conn, task_id, info["gate"], info.get("vals") or {})
        if why:
            raise GateError(why)
    if info["row_hash"] != info["plan_hash"]:
        raise GateError("El plan cambió después de abrirse el gate; revisa con `gate show`")
    check = None
    if decision == "approved" and info["gate"] == "GATE-RELEASE":
        if "release_hash" not in info:
            raise GateError("GATE-RELEASE exige el release_hash de la publicación: sin él no se puede aprobar")
        if typed_prefix != info["release_hash"][:HASH_PREFIX_LEN]:
            raise GateError("Hash incorrecto: teclea los primeros 8 caracteres del release_hash actual (el de «RELEASE» en `gate show`)")

        def check(c: sqlite3.Connection) -> None:       # corre DENTRO de la transacción de la decisión (db.tasks.decide_gate)
            from .release_flow import snapshot_release_hash
            status, snap_hash = snapshot_release_hash(c, info["gate_id"])
            if status in ("ALTERADO", "FALTA"):
                raise GateError(f"el snapshot del GATE-RELEASE no es confiable ({status}): no se puede aprobar")
            if snap_hash is not None and snap_hash != info["release_hash"]:
                raise GateError("la publicación cambió desde que se abrió el gate (el release_hash del snapshot no es el actual): rechaza el gate y reábrelo")
    elif decision == "approved" and typed_prefix != info["plan_hash"][:HASH_PREFIX_LEN]:
        raise GateError("Hash incorrecto: teclea los primeros 8 caracteres del plan_hash actual")
    if decision == "approved" and info["gate"] == "GATE-CIERRE":
        if fingerprint is not None:
            check = _cierre_check(info["gate_id"], task_id, info["vals"], fingerprint)   # 10a.3: huella fijada frente a la viva
        elif not allow_no_fingerprint:       # fail-closed: la huella es OBLIGATORIA; la bandera es solo de pruebas heredadas (ningún módulo de src/ la pasa)
            raise GateError("GATE-CIERRE exige la huella de estado: sin ella no se puede aprobar")
    # Una sola transacción (BEGIN IMMEDIATE): sigue `pending`, mismo plan_hash que se mostró, evidencia confiable y UPDATE de 1 fila.
    T.decide_gate(conn, info["gate_id"], decision, user, expected_hash=info["row_hash"], check=check)
    return info
