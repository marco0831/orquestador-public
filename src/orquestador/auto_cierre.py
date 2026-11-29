"""Auto-aprobación de gates: GATE-CIERRE con `gates.cierre = "when_green"` (Etapa 10b) y GATE-PLAN con `gates.plan = "when_low_risk"`
(ADR 0033). GATE-RELEASE y HUMAN-INTERVENTION nunca pasan por aquí (lo impone también `gates_api.decide`).
La decisión usa `gates_api.decide(..., auto=True)`: misma transacción y huella; sin TTY; usuario fijo.
"""
from __future__ import annotations

from .errors import GateError
from .gates_api import HASH_PREFIX_LEN, decide
from .linked import human_only_reason

AUTO_USER = "auto:when_green"
AUTO_PLAN_USER = "auto:low_risk"          # ADR 0033: GATE-PLAN con `gates.plan = "when_low_risk"`
AUTO_RELEASE_USER = "auto:release_green"  # ADR 0035: GATE-RELEASE solo con `gates.chat = true` y evidencia en verde
AUTO_USERS = {AUTO_USER: "GATE-CIERRE", AUTO_PLAN_USER: "GATE-PLAN", AUTO_RELEASE_USER: "GATE-RELEASE"}
CHAT_PREFIX = "chat:"                     # ADR 0035: decisión de la persona dada en el chat (skill /orq), solo GATE-PLAN
LOW_RISK_EFFORTS = ("trivial", "small")
LOW_RISK_MAX_FILES = 3


def plan_risk_blockers(vals: dict) -> list[str]:
    """Motivos por los que el plan NO es de riesgo bajo ([] = se puede auto-aprobar). Solo evidencia validada por el orquestador:
    el análisis (contrato pydantic), los archivos del plan (validados contra el repo) y las reglas deterministas de ADR."""
    from .adr_flow import reasons as adr_reasons
    out: list[str] = []
    a = vals.get("analysis")
    if not isinstance(a, dict) or not a.get("summary"):
        return ["sin análisis validado (p. ej. un marcador por límite de tasa)"]
    if (vals.get("halt") or "").strip():
        out.append("la tarea está detenida (halt)")
    if a.get("estimated_effort") not in LOW_RISK_EFFORTS:
        out.append(f"esfuerzo {a.get('estimated_effort')!r} (se admite {'/'.join(LOW_RISK_EFFORTS)})")
    n = len(vals.get("plan_files") or [])
    if n > LOW_RISK_MAX_FILES:
        out.append(f"{n} archivos en el plan (máximo {LOW_RISK_MAX_FILES})")
    if a.get("open_questions"):
        out.append("hay preguntas abiertas")
    if a.get("needs_api"):
        out.append("necesita cambios de API")
    ux = vals.get("ux") or {}
    if ux.get("verdict") == "changes_needed":
        out.append("UX pide cambios")
    out += [f"ADR: {r}" for r in adr_reasons(a, vals.get("plan_files") or [])]    # incluye riesgo high, rutas, dependencias, API nueva
    return out


async def try_auto_plan(saver, conn, task_id: str, *, release_draft=None) -> bool:
    """Si el gate pendiente es GATE-PLAN y el plan es de riesgo bajo, registra approved como `auto:low_risk`. True = decidió."""
    from .gates_api import show_gate
    info = await show_gate(saver, conn, task_id, None, release_draft)
    if info.get("decided") or info.get("gate") != "GATE-PLAN":
        return False
    if plan_risk_blockers(info.get("vals") or {}):
        return False
    if human_only_reason(conn, task_id, "GATE-PLAN", info.get("vals") or {}):     # Etapa 12 §5: backend / devops = persona
        return False
    prefix = (info.get("plan_hash") or "")[:HASH_PREFIX_LEN]
    if len(prefix) < HASH_PREFIX_LEN:
        raise GateError(f"GATE-PLAN de {task_id}: plan_hash demasiado corto para auto-aprobar")
    await decide(saver, conn, task_id, "approved", tty_ok=False, user=AUTO_PLAN_USER, typed_prefix=prefix,
                 release_draft=release_draft, auto=True)
    return True


def cierre_green(vals: dict) -> bool:
    """Evidencia en verde para auto-cierre: sin halt, build/unit/e2e OK si existen, review no fallida, results sin failed."""
    if (vals.get("halt") or "").strip():
        return False
    if vals.get("lock_timeout"):
        return False
    build = vals.get("build")
    if isinstance(build, dict) and build.get("ok") is False:
        return False
    if vals.get("review_ok") is not True:  # fail-closed: sin revisión OK explícita no hay auto-cierre
        return False
    for key in ("unit_run", "e2e_run"):
        run = vals.get(key)
        if isinstance(run, dict) and "ok" in run and run.get("ok") is False:
            return False
        rep = run.get("report") if isinstance(run, dict) else None
        if isinstance(rep, dict) and rep.get("junit") and rep.get("skipped", 0):   # Etapa 12: omitidas = decide una persona
            return False
    for r in (vals.get("results") or {}).values():
        st = r.get("status") if isinstance(r, dict) else getattr(r, "status", None)
        if st == "failed":
            return False
    return True


async def try_auto_cierre(saver, conn, task_id: str, *, fingerprint, release_draft=None) -> bool:
    """Si el gate pendiente es GATE-CIERRE y la evidencia viva está en verde, registra approved. True = decidió."""
    from .gates_api import show_gate
    info = await show_gate(saver, conn, task_id, None, release_draft)
    if info.get("decided") or info.get("gate") != "GATE-CIERRE":
        return False
    vals = info.get("vals") or {}
    if not cierre_green(vals) or human_only_reason(conn, task_id, "GATE-CIERRE", vals):   # Etapa 12 §5: devops = persona
        return False
    prefix = (info.get("plan_hash") or "")[:HASH_PREFIX_LEN]
    if len(prefix) < HASH_PREFIX_LEN:
        raise GateError(f"GATE-CIERRE de {task_id}: plan_hash demasiado corto para auto-aprobar")
    await decide(saver, conn, task_id, "approved", tty_ok=False, user=AUTO_USER, typed_prefix=prefix,
                 release_draft=release_draft, fingerprint=fingerprint, auto=True)
    return True


def release_blockers(vals: dict) -> list[str]:
    """Motivos por los que GATE-RELEASE NO se aprueba solo en modo chat ([] = verde): evidencia de cierre en verde y sin motivos de ADR."""
    from .adr_flow import reasons as adr_reasons
    out = [] if cierre_green(vals) else ["la evidencia no está en verde (build/unit/e2e/review/halt)"]
    a = vals.get("analysis") if isinstance(vals.get("analysis"), dict) else {}
    out += [f"ADR: {r}" for r in adr_reasons(a, vals.get("plan_files") or [])]
    return out


async def try_auto_release(saver, conn, task_id: str, *, release_draft) -> bool:
    """Modo chat (ADR 0035): si el gate pendiente es GATE-RELEASE y no hay bloqueos, aprueba como `auto:release_green`
    con el release_hash vivo (misma transacción y comprobación de snapshot que una decisión humana). True = decidió."""
    from .gates_api import show_gate
    info = await show_gate(saver, conn, task_id, None, release_draft)
    if info.get("decided") or info.get("gate") != "GATE-RELEASE" or "release_hash" not in info:
        return False
    if release_blockers(info.get("vals") or {}):
        return False
    await decide(saver, conn, task_id, "approved", tty_ok=False, user=AUTO_RELEASE_USER,
                 typed_prefix=info["release_hash"][:HASH_PREFIX_LEN], release_draft=release_draft, auto=True)
    return True
