"""Etapa 12 F5: tareas ligadas (front -> back / devops) SIN estado nuevo (variante aprobada; diseño §4 y §5).

Reutiliza `task_dependencies` (la tarea ORIGEN depende de la ligada) y el estado `blocked`:
- Una dependencia está CUMPLIDA si la tarea está `done` o tiene un GATE-CIERRE aprobado.
- Una dependencia es MALA si está `failed`/`cancelled` o `blocked` sin estar esperando (bloqueo terminal).
- Una tarea `blocked` con dependencias, ninguna mala y alguna sin cumplir, está ESPERANDO (no es terminal): vuelve a `pending` cuando
  todas se cumplen. `blocked` sin dependencias (o con una mala) conserva su sentido de siempre (terminal, `TERMINAL_BAD`).
- Origen en `waiting_gate` (p. ej. GATE-PLAN pendiente): NO cambia de estado (el gate sigue visible y decidible); el scheduler retiene la
  reanudación tras un approve hasta que se cumplan las dependencias. Un reject sí se reanuda (cancela).
- Origen `running`/`waiting_lock`: se registra la dependencia sin tocar el estado; se retiene en su siguiente gate.
- Una dependencia mala: la origen NO avanza y queda pendiente de intervención humana (mensaje en `errors`/consola y en `orq ls`);
  no se abre un gate HUMAN-INTERVENTION real porque ese gate vive dentro del grafo (una tarea `pending` aún no tiene checkpoint).
"""
from __future__ import annotations

import sqlite3

from .db import tasks as T
from .db.domain import _now
from .errors import OrchestratorError
from .plan_owners import DEVOPS, owner_of

BAD = ("failed", "cancelled")
TERMINAL_OK = ("done",)
LINKABLE = ("pending", "blocked", "waiting_gate", "running", "waiting_lock")


def _deps(conn: sqlite3.Connection, task_id: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? ORDER BY depends_on_task_id",
                                       (task_id,))]


def satisfied(conn: sqlite3.Connection, dep: str, st: dict[str, str]) -> bool:
    if st.get(dep) == "done":
        return True
    return conn.execute("SELECT 1 FROM gates WHERE task_id=? AND gate='GATE-CIERRE' AND status='approved' LIMIT 1",
                        (dep,)).fetchone() is not None


def is_bad(conn: sqlite3.Connection, dep: str, st: dict[str, str], _seen: frozenset = frozenset()) -> bool:
    s = st.get(dep)
    if s in BAD:
        return not satisfied(conn, dep, st)      # un GATE-CIERRE aprobado ya cumplió aunque luego falle la publicación
    return s == "blocked" and not is_waiting(conn, dep, st, _seen)


def is_waiting(conn: sqlite3.Connection, task_id: str, st: dict[str, str] | None = None, _seen: frozenset = frozenset()) -> bool:
    """`blocked` recuperable: tiene dependencias, ninguna mala y alguna sin cumplir."""
    st = T.statuses(conn) if st is None else st
    if st.get(task_id) != "blocked" or task_id in _seen:
        return False
    ds = _deps(conn, task_id)
    seen = _seen | {task_id}
    return bool(ds) and not any(is_bad(conn, d, st, seen) for d in ds) and not all(satisfied(conn, d, st) for d in ds)


def unmet(conn: sqlite3.Connection, task_id: str, st: dict[str, str] | None = None) -> list[str]:
    st = T.statuses(conn) if st is None else st
    return [d for d in _deps(conn, task_id) if not satisfied(conn, d, st)]


def bad_deps(conn: sqlite3.Connection, task_id: str, st: dict[str, str] | None = None) -> list[str]:
    st = T.statuses(conn) if st is None else st
    return [d for d in _deps(conn, task_id) if is_bad(conn, d, st, frozenset({task_id}))]


def wait_label(conn: sqlite3.Connection, task_id: str, status: str, st: dict[str, str] | None = None) -> str:
    """Texto de `orq ls` para el estado: «blocked (esperando T-2)» o «… (dependencia T-2 cancelled: intervención humana)»."""
    if status not in ("blocked", "waiting_gate", "pending", "running", "waiting_lock"):
        return status
    st = T.statuses(conn) if st is None else st
    bad = bad_deps(conn, task_id, st)
    if bad:
        return f"{status} (dependencia {', '.join(f'{d} {st.get(d)}' for d in bad)}: intervención humana)"
    left = unmet(conn, task_id, st)
    return f"{status} (esperando {', '.join(left)})" if left else status


def release_ready(conn: sqlite3.Connection) -> list[str]:
    """`blocked` en espera cuyas dependencias se cumplieron TODAS -> `pending`. Devuelve los ids liberados."""
    st = T.statuses(conn)
    out = []
    for tid, s in st.items():
        ds = _deps(conn, tid) if s == "blocked" else []
        if ds and all(satisfied(conn, d, st) for d in ds):
            T.set_status(conn, tid, "pending")
            out.append(tid)
    return out


def hold_resume(conn: sqlite3.Connection, task_id: str, decision: str) -> bool:
    """True = el scheduler NO reanuda este waiting_gate aunque el gate esté decidido (approve con dependencias sin cumplir)."""
    return decision == "approved" and bool(unmet(conn, task_id))


# ---- CLI `tasks create --linked-to` ---------------------------------------------------------
def check_origin(conn: sqlite3.Connection, origin: str) -> str:
    """Valida la tarea origen (existe y no es terminal). Devuelve su estado."""
    m = T.get_meta(conn, origin)
    if m is None:
        raise OrchestratorError(f"--linked-to {origin}: la tarea no existe")
    if m.status not in LINKABLE or (m.status == "blocked" and not is_waiting(conn, origin)):
        raise OrchestratorError(f"--linked-to {origin}: la tarea está en estado terminal '{m.status}'; no se puede ligar")
    return m.status


def link(conn: sqlite3.Connection, origin: str, new_task: str) -> str:
    """Registra que `origin` depende de `new_task` y, si la origen está `pending`, la pone en `blocked`. Devuelve el mensaje para la persona."""
    status = check_origin(conn, origin)
    conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)", (origin, new_task))
    if status == "pending":
        conn.execute("UPDATE tasks SET status='blocked', updated_at=? WHERE id=? AND status='pending'", (_now(), origin))
    conn.commit()
    if status in ("pending", "blocked"):
        return f"{origin} queda blocked (esperando {new_task}); se reanuda cuando {new_task} tenga GATE-CIERRE aprobado o esté done."
    if status == "waiting_gate":
        return (f"{origin} sigue en waiting_gate: puedes decidir su gate, pero tras aprobarlo NO se reanuda hasta que {new_task} tenga "
                "GATE-CIERRE aprobado o esté done.")
    return f"{origin} está {status}: no se interrumpe; en su siguiente gate esperará a {new_task}."


# ---- §5: gates que nunca se aprueban solos ----------------------------------------------------
def plan_has_devops(vals: dict) -> bool:
    a = vals.get("analysis") if isinstance(vals.get("analysis"), dict) else {}
    return bool(a.get("needs_devops")) or any(owner_of(p) == DEVOPS for p in (vals.get("plan_files") or []) if isinstance(p, str))


def human_only_reason(conn: sqlite3.Connection, task_id: str, gate: str, vals: dict) -> str | None:
    """Motivo por el que este gate SOLO lo decide una persona en consola (ni when_low_risk/when_green ni modo chat), o None."""
    a = vals.get("analysis") if isinstance(vals.get("analysis"), dict) else {}
    backend = a.get("_repo_kind") == "backend" or T.write_grant(conn, task_id) is not None
    devops = plan_has_devops(vals)
    if gate == "GATE-PLAN" and (backend or devops):
        return f"GATE-PLAN de {'un repo backend' if backend else 'un plan con devops'}: siempre lo decide una persona en consola"
    if gate == "GATE-CIERRE" and devops:
        return "GATE-CIERRE de un plan con devops: siempre lo decide una persona en consola"
    return None


# ---- salida del analista: validación y propuesta (entra en el texto del plan -> plan_hash) ----------------
def validate_links(a, kinds: dict[str, str]) -> None:
    """`needs_backend.repo` debe ser un repo kind=backend de repos.toml; `needs_devops.repo`, un repo de repos.toml. `kinds` = {short: kind}."""
    from .agents.contracts import ContractViolation
    problems = []
    nb, nd = getattr(a, "needs_backend", None), getattr(a, "needs_devops", None)
    if nb is not None and kinds.get(nb.repo) != "backend":
        problems.append(f"needs_backend.repo {nb.repo!r} no es un repo kind=backend de repos.toml"
                        + (f" ({nb.repo} es {kinds[nb.repo]})" if nb.repo in kinds else ""))
    if nd is not None and nd.repo not in kinds:
        problems.append(f"needs_devops.repo {nd.repo!r} no está en repos.toml")
    if problems:
        raise ContractViolation("tarea ligada inválida: " + "; ".join(problems))


def suggested_command(task_id: str, repo: str, what: str) -> str:
    return (f'orq tasks create --linked-to {task_id} --repo {repo} --mode verify --allow-write {repo} '
            f'--title "{what} para {task_id}" --requirement-file <archivo-requerimiento>')


def render_links(a, task_id: str) -> str:
    """Bloque «PROPUESTA DE TAREA LIGADA» del plan ('' si no hay). Nada se crea solo: la persona corre el comando."""
    nb, nd = getattr(a, "needs_backend", None), getattr(a, "needs_devops", None)
    if nb is None and nd is None:
        return ""
    L = ["PROPUESTA DE TAREA LIGADA (no se crea sola; esta tarea esperará a la ligada si la creas)"]
    if nb is not None:
        L += [f"- BACKEND en {nb.repo}: {nb.contract}"] + [f"    archivo: {f}" for f in nb.files]
        L += ["  comando sugerido:", "    " + suggested_command(task_id, nb.repo, "Backend")]
    if nd is not None:
        L += [f"- DEVOPS en {nd.repo}: {nd.file}", "  comando sugerido:", "    " + suggested_command(task_id, nd.repo, "Devops")]
    return "\n".join(L)
