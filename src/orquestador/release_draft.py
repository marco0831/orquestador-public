"""Borrador de la publicación y su `release_hash` (Etapa 9 / 9.5). Sin efectos: solo lee Git y el estado.

`release_hash` = sha256 de campos CON PREFIJO DE LONGITUD (`<n>:<bytes>\\n` por campo, sin ambigüedad entre título y cuerpo):
    versión, base_sha, árbol, rama, slug destino, rama base del PR, título, cuerpo.
- `base_sha`: el HEAD del worktree ANTES del commit de publicación. Tras ese commit es su padre (`HEAD^`): el valor no cambia al commitear, por eso
  se recalcula igual antes del push y antes de `gh pr create`.
- `árbol`: el que tendrá el commit (`RepoManager.would_commit_tree`, índice temporal; tras el commit, `HEAD^{tree}`).
- `slug` y `rama base`: salen de `repos.toml` (el slug, de su campo `slug` si existe; si no, del remote sin credenciales). Un cambio ahí cambia el hash.
- título y cuerpo: plantilla Python DETERMINISTA (sin fechas ni rutas absolutas) pasada por `scrub_secrets`. El requerimiento NO va en el cuerpo.
El título es también el mensaje del único commit de la publicación.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .db import tasks as T
from .errors import OrchestratorError
from .git.guard import is_orq_branch
from .git.repo_manager import Worktree
from .memory.sanitize import scrub_secrets

HASH_VERSION = "orq-release-v1"
TITLE_MAX = 72
DRAFT_NOTE = "esto publica en dev (commit + push fast-forward); sin PR"


class ReleaseMismatch(OrchestratorError):
    """El estado real (Git, repos.toml, plantilla) ya no es el que se aprobó, o no se puede determinar."""


def _field(v: str) -> bytes:
    b = str(v).encode("utf-8")
    return f"{len(b)}:".encode("ascii") + b + b"\n"


def compute_release_hash(*, base_sha: str, tree: str, branch: str, slug: str, base_branch: str, title: str, body: str) -> str:
    h = hashlib.sha256()
    for v in (HASH_VERSION, base_sha, tree, branch, slug, base_branch, title, body):
        h.update(_field(v))
    return h.hexdigest()


# ---- plantilla ----------------------------------------------------------------------------------------------------------
def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _safe(text: str) -> str:
    """Texto de agente: sin secretos y sin menciones (`@usuario` notifica a una persona al abrirse el PR)."""
    return scrub_secrets(text or "")[0].replace("@", "＠")


def _status(v) -> str:
    return str(v.get("status") if isinstance(v, dict) else getattr(v, "status", v))


def _starts_with_id(task_id: str, task_title: str) -> bool:
    s = task_title.lstrip()
    return s.startswith(task_id) and (len(s) == len(task_id) or not s[len(task_id)].isalnum())


def make_title(task_id: str, task_title: str) -> str:
    """«<id>: <título>», sin duplicar el id si el título ya empieza por él («V1F: specs», no «V1F: V1F specs»)."""
    t = _safe(_one_line(task_title if _starts_with_id(task_id, task_title) else f"{task_id}: {task_title}"))
    return t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 3].rstrip() + "..."


def make_body(*, task_id: str, mode: str, vals: dict, branch: str, base_branch: str, slug: str) -> str:
    a = vals.get("analysis") or {}
    L = ["## Resumen", _safe(a.get("summary") or "(sin resumen del análisis)"), "", "## Cambios"]
    pf = a.get("plan_files") or []
    if pf:
        for f in pf:
            L.append(f"- `{f.get('path')}` ({f.get('action')}, {f.get('owner')}): {_safe(_one_line(f.get('reason') or ''))}")
    else:
        L += [f"- `{p}`" for p in (vals.get("plan_files") or [])] or ["- (sin archivos en el plan)"]
    res = vals.get("results") or {}
    from .agents.verify import unit_counts
    c = unit_counts(vals.get("unit_baseline"), vals.get("unit_run"))
    unit = f"{_status(res['unit'])}" if "unit" in res else "no ejecutado"
    if c["now"] is not None:
        unit += f" (en verde: {c['now']}; preexistentes: {c['before']}; agregadas: {c['added']})"
    e2e_rep = ((vals.get("e2e_run") or {}).get("report") or {})
    e2e = f"{_status(res['e2e'])}" if "e2e" in res else "no ejecutado"
    if e2e_rep:
        e2e += f" (en verde: {e2e_rep.get('expected')}; fallidas: {e2e_rep.get('unexpected')})"
    rv = vals.get("review") or {}
    L += ["", "## Verificación (ejecutada por el orquestador)",
          f"- build: {_status(res['build']) if 'build' in res else 'no ejecutado'}", f"- pruebas unitarias: {unit}", f"- e2e: {e2e}",
          f"- revisión: {rv.get('verdict', 'n/d')} (hallazgos: {len(rv.get('findings') or [])})", ""]
    adr = vals.get("adr") or {}
    if adr.get("error"):
        L += ["## Decisión de arquitectura", f"- el orquestador NO pudo escribir el ADR: {_safe(adr['error'])}", ""]
    elif adr.get("path"):
        L += ["## Decisión de arquitectura", f"- `{adr['path']}` (ADR {int(adr['number']):04d}, escrito por el orquestador)",
              f"- motivos: {_safe('; '.join(adr.get('reasons') or []))}", ""]
    L += [
          "## Trazabilidad", f"- tarea: `{task_id}` (modo {mode}) | plan_hash: `{vals.get('plan_hash', '')}`",
          f"- rama local: `{branch}` → su commit se publica en `{base_branch}` de `{slug}` (push fast-forward, sin PR)", "",
          "Publicado en dev por el orquestador (ADR 0034)."]
    return "\n".join(L) + "\n"


# ---- slug ---------------------------------------------------------------------------------------------------------------
def slug_from_url(url: str) -> str:
    """`owner/repo` a partir de un remote (https, ssh, scp-like o ruta local). Descarta credenciales; NUNCA las devuelve."""
    u = url.strip()
    u = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", u)           # esquema
    u = re.sub(r"^[^@/\\]*@", "", u)                            # usuario[:token]@
    u = u.replace("\\", "/")
    parts = [p for p in re.split(r"[/:]", u) if p]
    if len(parts) < 2:
        raise ReleaseMismatch(f"no se pudo derivar el slug del remote {url!r}")
    owner, repo = parts[-2], parts[-1]
    repo = repo[:-4] if repo.endswith(".git") else repo
    slug = f"{owner}/{repo}"
    if not re.fullmatch(r"[A-Za-z0-9_.~-]+/[A-Za-z0-9_.~-]+", slug):
        raise ReleaseMismatch(f"slug derivado no válido: {slug!r}")
    return slug


@dataclass(frozen=True)
class ReleaseDraft:
    task_id: str
    base_sha: str
    tree: str
    branch: str
    base_branch: str
    remote: str
    slug: str
    slug_source: str
    title: str
    body: str
    release_hash: str

    @property
    def commit_message(self) -> str:
        return self.title

    def render(self) -> list[str]:
        """Bloque del GATE-RELEASE (y del snapshot). `release_hash:` aparece UNA vez, en su propia línea."""
        body = [f"    | {ln}" for ln in self.body.splitlines()]
        return ["", "-" * 72, "RELEASE: LO QUE SE PUBLICARÍA AL APROBAR", "-" * 72,
                f"  release_hash: {self.release_hash}",
                f"  base (HEAD antes del commit): {self.base_sha} | árbol: {self.tree}",
                f"  rama: {self.branch} | remote: {self.remote} | destino: {self.slug} ({self.slug_source}) | base del PR: {self.base_branch}",
                f"  commits que se crearán: 1, con este mensaje exacto: {self.commit_message}",
                f"  título del PR (exacto): {self.title}", "  cuerpo del PR (exacto):"] + body + [
                f"  ATENCIÓN: {DRAFT_NOTE}. Aprobar teclea los 8 primeros caracteres del release_hash."]


def build_draft(rm, meta: T.TaskMeta, vals: dict, *, phase: str = "before_commit", expected_base: str | None = None) -> ReleaseDraft:
    """Lee el estado REAL (Git, repos.toml) y arma el borrador. `phase`: `before_commit` (HEAD = base, árbol hipotético) o `after_commit` (HEAD = el
    commit de publicación: base = HEAD^, árbol = HEAD^{tree}, mensaje == título, worktree limpio y, si se da `expected_base` (la base aprobada),
    exactamente 1 commit sobre ella)."""
    if not meta.worktree_path or not meta.branch:
        raise ReleaseMismatch(f"la tarea {meta.id} no tiene worktree o rama registrados")
    repo = rm.repo(meta.repo_short)
    path = Path(meta.worktree_path)
    g = rm.guard
    branch = g.out(["rev-parse", "--abbrev-ref", "HEAD"], path).strip()
    if branch != meta.branch or not is_orq_branch(branch):
        raise ReleaseMismatch(f"la rama actual {branch!r} no es la rama orq/ de la tarea ({meta.branch!r})")
    title = make_title(meta.id, meta.title)
    if phase == "before_commit":
        base = g.out(["rev-parse", "HEAD"], path).strip()
        tree = rm.would_commit_tree(Worktree(meta.repo_short, path, branch, ""))
    elif phase == "after_commit":
        head = g.out(["rev-parse", "HEAD"], path).strip()
        base = g.out(["rev-parse", "HEAD^"], path).strip()
        if g.run(["rev-parse", "--verify", "--quiet", "HEAD^2"], path).returncode == 0:
            raise ReleaseMismatch("el commit de publicación es un merge")
        tree = g.out(["rev-parse", "HEAD^{tree}"], path).strip()
        if expected_base is not None:
            commits = [x for x in g.out(["log", "--format=%H", f"{expected_base}..HEAD"], path).split() if x]
            if commits != [head]:
                raise ReleaseMismatch(f"se esperaba exactamente 1 commit sobre la base aprobada y hay {len(commits)}")
        msg = g.out(["log", "-n", "1", "--format=%B", "HEAD"], path).strip()
        if msg != title:
            raise ReleaseMismatch("el mensaje del commit no es el título aprobado")
        if g.out(["status", "--porcelain"], path).strip():
            raise ReleaseMismatch("el worktree tiene cambios sin commitear tras el commit de publicación")
    else:
        raise ValueError(f"fase desconocida: {phase}")
    if repo.slug:
        slug, source = repo.slug, "repos.toml"
    else:
        slug, source = slug_from_url(g.out(["remote", "get-url", repo.remote], repo.path).strip()), f"derivado del remote {repo.remote}"
    body = make_body(task_id=meta.id, mode=meta.mode, vals=vals, branch=branch, base_branch=repo.base_branch, slug=slug)
    h = compute_release_hash(base_sha=base, tree=tree, branch=branch, slug=slug, base_branch=repo.base_branch, title=title, body=body)
    return ReleaseDraft(meta.id, base, tree, branch, repo.base_branch, repo.remote, slug, source, title, body, h)
