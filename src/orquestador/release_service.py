"""ReleaseService: los pasos REALES de la publicación (Etapa 9 / 9.6) — el `release_manager` DETERMINISTA (sin modelo).

Implementa `ReleaseSteps` (`release_flow`): `commit` → `push` → `open_pr`. Cada paso es IDEMPOTENTE: verifica el estado REAL antes de actuar y, si ya está
hecho, no lo repite (tras una caída se puede volver a correr el release sin duplicar nada):
  - commit: `rev-parse` (HEAD == la base aprobada -> commitea con `RepoManager.commit` y el título como mensaje; HEAD es el commit de publicación -> ya hecho);
  - push:   `ls-remote` (la rama remota == HEAD -> ya hecho; existe y difiere -> se detiene, NUNCA force; no existe -> `RepoManager.push`, solo `orq/*`);
  - PR:     `gh pr list --head <rama> --state all` (lista vacía = sin PR; UN PR borrador abierto -> devuelve su URL; más de uno o uno que no es borrador abierto ->
            aborta y NO crea otro; un error de gh nunca cuenta como «sin PR»; si no hay PR, `gh pr create --draft`).
Antes de `gh pr create`: la cuenta de `gh` es la esperada, el slug destino coincide con el de `origin`, la rama tiene su propio upstream y (en `ReleaseFlow.run`,
justo antes) el release_hash recalculado es el aprobado. Cualquier fallo aborta SIN abrir el PR. Cada paso queda en la bitácora de nodos (`release:<paso>`).
Nada de esto toca GitHub en pruebas: `gh` es un ejecutable falso y el remoto un repo bare local.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from .errors import OrchestratorError
from .git.gh_guard import GH_EXPECTED_LOGIN, GhGuard, GhPolicy
from .git.guard import PUSH_BRANCH, GitBlocked
from .git.repo_manager import Worktree
from .release_flow import ReleaseAbort, ReleaseContext


class ReleaseService:
    def __init__(self, conn, rm, *, journal=None, gh_for: Callable[[str, str], GhGuard] | None = None, expected_login: str = GH_EXPECTED_LOGIN,
                 executable=None, token: str | None = None, env=None) -> None:
        self.conn, self.rm, self.journal, self.expected_login = conn, rm, journal, expected_login
        self._gh_for = gh_for or (lambda slug, base: GhGuard(GhPolicy(slug, base), executable, token=token, env=env))

    # ---- utilidades ------------------------------------------------------------------------------------------------
    @staticmethod
    def _path(ctx: ReleaseContext) -> Path:
        return Path(ctx.meta.worktree_path)

    def _wt(self, ctx: ReleaseContext) -> Worktree:
        return Worktree(ctx.meta.repo_short, self._path(ctx), ctx.draft.branch, ctx.draft.base_sha)

    @contextmanager
    def _journaled(self, ctx: ReleaseContext, step: str):
        """`release:<paso>` en la bitácora de nodos: `node_start` antes; `node_end` ok/error después. Una caída del proceso deja el `node_start` sin `node_end`."""
        jid = self.journal.start(ctx.task_id, f"release:{step}", ctx.approved_hash[:16]) if self.journal is not None else None
        try:
            yield
        except Exception:
            if jid is not None:
                self.journal.end(jid, "error")
            raise
        else:
            if jid is not None:
                self.journal.end(jid, "ok")

    def _remote_sha(self, path: Path, remote: str, branch: str) -> str | None:
        out = self.rm.guard.out(["ls-remote", remote, f"refs/heads/{branch}"], path).strip()
        lines = [ln for ln in out.splitlines() if ln.strip()]
        if not lines:
            return None
        sha, _, ref = lines[0].partition("\t")
        return sha.strip() if ref.strip() == f"refs/heads/{branch}" else None

    # ---- commit ----------------------------------------------------------------------------------------------------
    def commit(self, ctx: ReleaseContext) -> None:
        d, path, g = ctx.draft, self._path(ctx), self.rm.guard
        with self._journaled(ctx, "commit"):
            head = g.out(["rev-parse", "HEAD"], path).strip()
            if head == d.base_sha:
                try:
                    self.rm.commit(self._wt(ctx), d.commit_message)
                except OrchestratorError as e:
                    raise ReleaseAbort("commit", f"no se pudo crear el commit de publicación: {e}") from e
                return
            if g.out(["rev-parse", "HEAD^"], path).strip() == d.base_sha and g.out(["log", "-n", "1", "--format=%B", "HEAD"], path).strip() == d.title:
                return                                                              # YA está hecho: no se repite
            raise ReleaseAbort("commit", "HEAD no es la base aprobada ni el commit de publicación ya hecho: no se commitea")

    # ---- push ------------------------------------------------------------------------------------------------------
    def push(self, ctx: ReleaseContext) -> None:
        d, path, g = ctx.draft, self._path(ctx), self.rm.guard
        with self._journaled(ctx, "push"):                                         # ADR 0034: directo a dev, solo fast-forward
            try:
                head = g.out(["rev-parse", "HEAD"], path).strip()
                remote_sha = self._remote_sha(path, d.remote, PUSH_BRANCH)
            except (OrchestratorError, GitBlocked) as e:
                raise ReleaseAbort("push", str(e)) from e
            if remote_sha == head:
                return                                                              # YA está publicada: no se repite
            if remote_sha != d.base_sha:
                raise ReleaseAbort("push", f"{PUSH_BRANCH} remota apunta a {(remote_sha or 'nada')[:12]}, no a la base aprobada ({d.base_sha[:12]}): "
                                           "avanzó desde el plan; no se hace force, rehaz la tarea sobre el dev actual")
            try:
                self.rm.push(self._wt(ctx))
                after = self._remote_sha(path, d.remote, PUSH_BRANCH)
            except (OrchestratorError, GitBlocked) as e:
                raise ReleaseAbort("push", f"el push falló: {e}") from e
            if after != head:
                raise ReleaseAbort("push", f"tras el push, {PUSH_BRANCH} no apunta al commit aprobado", published=PUSH_BRANCH if after else None)

    # ---- PR --------------------------------------------------------------------------------------------------------
    def open_pr(self, ctx: ReleaseContext) -> str:
        """ADR 0034: ya no se abre PR; el commit está en dev. Devuelve la referencia del commit publicado."""
        head = self.rm.guard.out(["rev-parse", "HEAD"], self._path(ctx)).strip()
        return f"https://github.com/{ctx.draft.slug}/commit/{head}"
