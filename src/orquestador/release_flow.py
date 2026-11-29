"""Publicación ligada al `release_hash` aprobado (Etapa 9 / 9.5): verificación, recálculo, aborto y recuperación.

Qué hay hoy (9.5): el RECÁLCULO y el ABORTO (completos y probados) y el esqueleto `run` con tres pasos inyectables (`commit`, `push`, `open_pr`).
Los pasos reales (commit/push de `RepoManager`, `gh pr create`) llegan con 9.6; mientras no haya pasos, `release` verifica y falla cerrado con
«publicación no implementada».

Contrato: el hash APROBADO es el `release_hash:` del snapshot inmutable del GATE-RELEASE aprobado (v7; el archivo se verifica contra su fila). Antes de
cada paso con efecto se recalcula el hash del estado REAL (Git, repos.toml, plantilla) y debe ser idéntico; si no, se aborta sin publicar. Si el
aborto ocurre DESPUÉS del push, el resultado indica la rama publicada sin PR y el procedimiento exacto para recuperarse.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from .db import tasks as T
from .errors import OrchestratorError
from .gate_snapshot import OK, read_snapshot
from .release_draft import ReleaseDraft, ReleaseMismatch, build_draft

RELEASE_NOT_IMPLEMENTED = "publicación no implementada (9.6); no se publicó nada"
PHASES = {"before_commit": "before_commit", "before_push": "after_commit", "before_pr": "after_commit"}
HASH_LINE = re.compile(r"^  release_hash: ([0-9a-f]{64})$", re.M)


class ReleaseAbort(OrchestratorError):
    """El release se detiene SIN publicar (o, si ya hubo push, sin abrir el PR)."""

    def __init__(self, phase: str, reason: str, *, published: str | None = None, recovery: str = "") -> None:
        self.phase, self.reason, self.published, self.recovery = phase, reason, published, recovery
        super().__init__(f"release abortado ({phase}): {reason}")

    def render(self) -> str:
        if not self.published:
            return f"release abortado antes de publicar ({self.phase}): {self.reason}. No se publicó nada."
        return f"release abortado ({self.phase}): {self.reason}\n{self.recovery}"


def release_hash_in(text: str) -> str | None:
    """El `release_hash:` de un texto de evidencia, o None si no hay EXACTAMENTE uno (texto de agentes que imite la línea => ambiguo => no confiable)."""
    found = HASH_LINE.findall(text or "")
    return found[0] if len(found) == 1 else None


def snapshot_release_hash(conn, gate_id: int) -> tuple[str, str | None]:
    """(estado del snapshot, release_hash que contiene). El hash solo se devuelve con el snapshot OK (hash del archivo == su fila inmutable)."""
    s = read_snapshot(conn, gate_id)
    if s["status"] != OK:
        return s["status"], None
    return OK, release_hash_in(s["text"])


class ReleaseSteps(Protocol):
    def commit(self, ctx: "ReleaseContext") -> None: ...
    def push(self, ctx: "ReleaseContext") -> None: ...
    def open_pr(self, ctx: "ReleaseContext") -> str: ...


@dataclass(frozen=True)
class ReleaseContext:
    task_id: str
    meta: T.TaskMeta
    approved_hash: str
    draft: ReleaseDraft


class ReleaseFlow:
    def __init__(self, conn, rm, steps: ReleaseSteps | None = None) -> None:
        self.conn, self.rm, self.steps = conn, rm, steps

    # ---- borrador y aprobado ---------------------------------------------------------------------------------------
    def _meta(self, task_id: str) -> T.TaskMeta:
        meta = T.get_meta(self.conn, task_id)
        if meta is None:
            raise ReleaseMismatch(f"no existe la tarea {task_id}")
        return meta

    def draft_for_gate(self, task_id: str, vals: dict) -> ReleaseDraft:
        """El borrador EN VIVO que ve la persona (antes del commit). Lo usan `gate show`, el snapshot y `gate approve`."""
        return build_draft(self.rm, self._meta(task_id), vals, phase="before_commit")

    def approved_hash(self, task_id: str) -> str:
        row = self.conn.execute("SELECT id FROM gates WHERE task_id=? AND gate='GATE-RELEASE' AND status='approved' ORDER BY id DESC LIMIT 1",
                                (task_id,)).fetchone()
        if row is None:
            raise ReleaseAbort("gate", "no hay un GATE-RELEASE aprobado")
        status, h = snapshot_release_hash(self.conn, row[0])
        if status != OK:
            raise ReleaseAbort("gate", f"el snapshot del GATE-RELEASE no es confiable (estado {status}): no se puede saber qué se aprobó")
        if h is None:
            raise ReleaseAbort("gate", "el snapshot del GATE-RELEASE no contiene UN release_hash (o hay líneas que lo imitan)")
        return h

    # ---- verificación ----------------------------------------------------------------------------------------------
    def verify(self, task_id: str, vals: dict, phase: str, expected_base: str | None = None) -> ReleaseDraft:
        """Recalcula el release_hash del estado REAL y exige que sea el aprobado. `phase`: before_commit | before_push | before_pr.
        `expected_base`: la base aprobada (tras el commit, el commit de publicación debe ser el ÚNICO commit sobre ella)."""
        if phase not in PHASES:
            raise ValueError(f"fase desconocida: {phase}")
        approved = self.approved_hash(task_id)
        try:
            d = build_draft(self.rm, self._meta(task_id), vals, phase=PHASES[phase], expected_base=expected_base)
        except (ReleaseMismatch, OrchestratorError) as e:      # incluye un `git` que falla (p. ej. no hay commit de publicación: HEAD^ no existe)
            raise ReleaseAbort(phase, str(e)) from e
        if d.release_hash != approved:
            raise ReleaseAbort(phase, f"el release_hash cambió desde la aprobación (aprobado {approved[:12]}…, ahora {d.release_hash[:12]}…): "
                                      "el diff, el título, el cuerpo, la rama, el destino o la base ya no son lo que se aprobó")
        return d

    def check(self, state, decision) -> tuple[bool, str]:
        """Extra del verificador del gate_release (se ejecuta DESPUÉS de interrupt()): solo lee."""
        try:
            self.verify(state.task_id, state.model_dump(), "before_commit")
        except ReleaseAbort as a:
            return False, a.render()
        return True, "ok"

    # ---- ejecución -------------------------------------------------------------------------------------------------
    def recovery_text(self, draft: ReleaseDraft, meta: T.TaskMeta, reason: str) -> str:
        from .requirements import requirement_path
        repo = self.rm.repo(meta.repo_short)
        return "\n".join([
            f"RAMA PUBLICADA SIN PR: la rama {draft.branch} YA está en {draft.remote} ({draft.slug}) con el commit de la publicación, pero el PR NO se abrió "
            f"porque {reason}.",
            "Para recuperarte, elige UNA (las dos las haces tú; el orquestador no borra ramas remotas ni abre el PR por su cuenta):",
            f"  1) Retirar la rama remota: git -C \"{repo.path}\" push {draft.remote} --delete {draft.branch}",
            f"  2) Reabrir el gate: revisa qué cambió con `orq gate show {meta.id}` (muestra el snapshot que aprobaste) y compáralo con el estado actual; "
            f"si el cambio es legítimo, retira antes la rama remota (opción 1) y crea una tarea nueva con el mismo requerimiento: "
            f"`orq tasks create --repo {meta.repo_short} --mode full --id {meta.id}-2 --title \"{meta.title}\" "
            f"--requirement-file \"{requirement_path(meta.id)}\"`; su GATE-RELEASE calculará el release_hash del estado actual y tendrás que aprobarlo."])

    def _entry(self, task_id: str, vals: dict) -> ReleaseDraft:
        """El estado de entrada: antes del commit (HEAD == la base aprobada) o, tras una caída, YA commiteado (el commit de publicación aprobado). Cada
        paso es idempotente, así que reanudar desde cualquiera de los dos no duplica nada. Si ninguno coincide con lo aprobado, aborta con el primer motivo."""
        try:
            return self.verify(task_id, vals, "before_commit")
        except ReleaseAbort as first:
            if first.phase == "gate":
                raise
            try:
                return self.verify(task_id, vals, "before_push")
            except ReleaseAbort:
                raise first from None

    def run(self, task_id: str, vals: dict, steps: ReleaseSteps | None = None) -> dict:
        """Verifica y, si hay pasos, ejecuta commit -> push -> PR recalculando el hash ANTES de cada uno. Devuelve {status, detail, ...}."""
        steps = steps if steps is not None else self.steps
        pushed: ReleaseDraft | None = None
        draft: ReleaseDraft | None = None
        try:
            draft = self._entry(task_id, vals)
            if steps is None:
                return {"status": "failed", "detail": RELEASE_NOT_IMPLEMENTED}
            ctx = ReleaseContext(task_id, self._meta(task_id), self.approved_hash(task_id), draft)
            steps.commit(ctx)
            self.verify(task_id, vals, "before_push", draft.base_sha)
            steps.push(ctx)
            pushed = draft
            self.verify(task_id, vals, "before_pr", draft.base_sha)
            url = steps.open_pr(ctx)
            return {"status": "done", "detail": f"publicado en dev: {url}", "pr_url": url}
        except ReleaseAbort as a:
            if pushed is not None or (a.published and draft is not None):
                a.published = (pushed or draft).branch
                a.recovery = self.recovery_text(pushed or draft, self._meta(task_id), a.reason)
            return {"status": "failed", "detail": a.render(), "published_branch": a.published, "recovery": a.recovery}


def attach_release(wiring, conn, rm, steps: ReleaseSteps | None = None):
    """Cablea el release real: la pieza `release_flow` y el verificador del GATE-RELEASE con el recálculo del hash."""
    from .release_check import make_release_verifier
    flow = ReleaseFlow(conn, rm, steps)
    return wiring.with_parts(release_flow=flow, release_verifier=make_release_verifier(conn, extra=flow.check))
