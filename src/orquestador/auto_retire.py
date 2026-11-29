"""Retiro automático de worktrees limpios al `done` (Etapa 10b.4).

Si el worktree tiene cambios sin confirmar, NO se toca (mismo criterio que `wt retire` sin `--save-patch`).
Cualquier otro error se propaga al llamador como texto para `scheduler.errors`, sin tumbar el run.
"""
from __future__ import annotations

from .wt_retire import RetireError, RetireService


def try_retire_clean(svc: RetireService, task_id: str) -> str | None:
    """Intenta retirar. None = omitido (sucio o no aplicable). str = detalle de éxito. Lanza RetireError solo si falló a medias."""
    try:
        plan = svc.plan(task_id, save_patch=False)
    except RetireError as e:
        msg = str(e)
        if "cambios sin confirmar" in msg or "no tiene worktree" in msg or "ya no existe" in msg:
            return None
        if "solo se retiran tareas" in msg or "runs en curso" in msg:
            return None
        return None  # omitir en silencio otros “no aplicables”; el retiro manual sigue disponible
    log = svc.execute(plan)
    return f"worktree retirado ({log.get('branch_deleted') and 'rama borrada' or 'rama conservada'})"
