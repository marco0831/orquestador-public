"""`orq auto` (ADR 0033): piloto automático. Toma de Jira SOLO los tickets asignados con la etiqueta de `[auto]` en jira.toml, crea sus
tareas sin tecleo por ticket y las ejecuta con agentes reales dentro de UNA sesión que la persona confirmó en consola real, con tope de gasto
de sesión.

Qué sigue siendo humano: GATE-RELEASE siempre; GATE-PLAN salvo riesgo bajo (`gates.plan`); HUMAN-INTERVENTION siempre. El texto del
ticket sigue siendo DATO NO CONFIABLE (mismo `take.prepare`). Una sesión solo ejecuta tareas que ella misma tomó.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from .jira.config import JiraConfig
from .jira.text import clean_line

LABEL_FIELDS = ["summary", "labels"]
TERMINAL = ("done", "failed", "cancelled")


@dataclass
class AutoSession:
    max_usd: float
    confirmed: bool = False
    started_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    taken: list[str] = field(default_factory=list)          # tareas creadas por ESTA sesión (las únicas que ejecuta)

    def covers(self, ids) -> bool:
        return bool(ids) and set(ids) <= set(self.taken)


@dataclass(frozen=True)
class Pick:
    key: str
    title: str
    repo: str | None
    mode: str
    skip: str = ""                                        # motivo para no tomarlo ('' = se toma)


def auto_jql(cfg: JiraConfig) -> str:
    """El JQL del inbox (asignados a la persona, estados configurados) + la etiqueta del piloto. El ORDER BY se conserva al final."""
    base, sep, order = cfg.inbox.jql.partition(" ORDER BY ")
    jql = f'({base}) AND labels = "{cfg.auto.label}"'
    return jql + (sep + order if sep else "")


def classify(issue: dict, cfg: JiraConfig, repo_modes: dict[str, list[str]], existing: set[str], secrets=()) -> Pick:
    """Decide, sin modelo, si un ticket se toma, en qué repo y modo. Exactamente UNA etiqueta de repo; modo `full` solo con `full_label`."""
    key = str(issue.get("key", ""))
    f = issue.get("fields") or {}
    title = clean_line(f.get("summary", ""), secrets)
    labels = set(f.get("labels") or [])
    repos = sorted({cfg.auto.repo_labels[lb] for lb in labels if lb in cfg.auto.repo_labels})
    mode = "full" if cfg.auto.full_label in labels else cfg.auto.mode
    if key in existing:
        return Pick(key, title, None, mode, "ya existe una tarea con esta clave")
    if len(repos) != 1:
        want = ", ".join(sorted(cfg.auto.repo_labels))
        return Pick(key, title, None, mode, f"{'sin' if not repos else 'varias'} etiqueta(s) de repo ({want})")
    repo = repos[0]
    if repo not in repo_modes:
        return Pick(key, title, repo, mode, f"repo {repo} no autorizado en repos.toml")
    if mode not in repo_modes[repo]:
        return Pick(key, title, repo, mode, f"el repo {repo} no admite el modo {mode}")
    return Pick(key, title, repo, mode)


def fetch_labeled(client, cfg: JiraConfig) -> list[dict]:
    client.verify_identity(cfg.site.email)                # identidad ANTES de leer (un token anónimo daría 0 resultados sin error)
    data = client.search(auto_jql(cfg), LABEL_FIELDS, cfg.inbox.max_results, None)
    return list(data.get("issues") or [])


def intake(client, cfg: JiraConfig, conn, session: AutoSession, *, repo_modes: dict[str, list[str]], prepare, commit,
           secrets=()) -> tuple[list[str], list[Pick]]:
    """Un ciclo de toma: crea hasta `max_new_per_cycle` tareas. Devuelve (creadas, omitidas). `prepare`/`commit` = jira.take (inyectables)."""
    from .db import tasks as T
    existing = {t.id for t in T.list_tasks(conn)}
    created: list[str] = []
    skipped: list[Pick] = []
    for issue in fetch_labeled(client, cfg):
        p = classify(issue, cfg, repo_modes, existing, secrets)
        if p.skip:
            skipped.append(p)
            continue
        if len(created) >= cfg.auto.max_new_per_cycle:
            skipped.append(Pick(p.key, p.title, p.repo, p.mode, "tope de tickets por ciclo; se toma en el siguiente"))
            continue
        try:
            draft = prepare(key=p.key, repo=p.repo, mode=p.mode)
            commit(conn, draft, session=session)
        except Exception as e:  # noqa: BLE001 - un ticket problemático no detiene a los demás; queda reportado
            skipped.append(Pick(p.key, p.title, p.repo, p.mode, f"{type(e).__name__}: {e}"[:200]))
            continue
        created.append(p.key)
        existing.add(p.key)
        session.taken.append(p.key)
    return created, skipped


def runnable(conn, session: AutoSession) -> list[str]:
    """Tareas de la sesión que aún pueden avanzar (no terminales). Las que esperan a la persona también: el scheduler solo las reanuda
    si el gate ya se decidió."""
    from .db import tasks as T
    out = []
    for tid in session.taken:
        m = T.get_meta(conn, tid)
        if m is not None and m.status not in TERMINAL:
            out.append(tid)
    return out
