"""Integridad de TODA la configuración contra Git: cada `config/*.toml` y cada prompt `config/prompts/*.md` debe estar rastreado y
sin cambios respecto a HEAD.

Antes solo se verificaba `permissions.toml`. Pero `scheduler.toml` (topes de gasto, concurrencia, espera de bloqueos), `models.toml`
(modelos y efforts permitidos), `repos.toml` (qué repos son escribibles), `runner.toml` (versión validada de Claude Code), `limits.toml`
(topes por run) y los prompts de rol de los agentes gobiernan igual la seguridad y la conducta: alterarlos sin pasar por un commit debe
abortar el arranque. Se verifica ANTES de cargar ninguna configuración (con una política de Git de solo lectura que no depende de
`repos.toml`) y se informan TODOS los problemas a la vez.

Cubre: archivos modificados (también preparados sin commit), borrados, nuevos sin rastrear, ignorados por `.gitignore` y un repositorio
sin commits. Límite: una persona con el mismo usuario del SO puede hacer `git commit` de una alteración; la barrera es contra
cambios que no pasaron por un commit visible, no contra un atacante con acceso al repositorio.
"""
from __future__ import annotations

import sys
from pathlib import Path

from ..errors import OrchestratorError
from ..git.guard import GitGuard, GitPolicy


class ConfigTamperedError(OrchestratorError):
    """Algún archivo de configuración no está comprometido en Git o tiene cambios sin commit."""


def read_only_guard() -> GitGuard:
    """GitGuard sin repos escribibles: solo sirve para consultar el repositorio del orquestador."""
    return GitGuard(GitPolicy())


def _paths_of(status_line: str) -> list[str]:
    body = status_line[3:]
    parts = body.split(" -> ") if " -> " in body else [body]
    return [p.strip().strip('"') for p in parts]


def _guarded(rel: str) -> bool:
    """`rel` es relativo al directorio de configuración (posix): los .toml de primer nivel y los .md de prompts/."""
    if "/" not in rel:
        return rel.endswith(".toml")
    head, _, name = rel.partition("/")
    return head == "prompts" and "/" not in name and name.endswith(".md")


def verify_config_integrity(config_dir: Path, guard: GitGuard | None = None, *, strict: bool = False) -> list[str]:
    """Devuelve las rutas verificadas (relativas a `config/`). Los cambios sin commit solo se AVISAN en stderr (ADR 0034);
    con `strict=True` lanza ConfigTamperedError con TODOS los problemas. Sin commits o sin .toml siempre lanza."""
    guard = guard or read_only_guard()
    config_dir = Path(config_dir)
    repo_dir, prefix = config_dir.parent, config_dir.name
    disk = sorted([p.name for p in config_dir.glob("*.toml")]
                  + [f"prompts/{p.name}" for p in (config_dir / "prompts").glob("*.md")])
    if not any(d.endswith(".toml") for d in disk):
        raise ConfigTamperedError(f"no hay ningún .toml en {config_dir}")
    try:
        head = guard.run(["rev-parse", "--verify", "--quiet", "HEAD"], repo_dir)
        tracked_out = guard.run(["ls-files", "-z", "--", prefix], repo_dir)
        status = guard.run(["status", "--porcelain", "--untracked-files=all", "--ignored", "--", prefix], repo_dir)
    except OrchestratorError as e:
        raise ConfigTamperedError(f"No se pudo verificar la integridad de {prefix}/: {e}") from e
    if head.returncode != 0:
        raise ConfigTamperedError("el repositorio del orquestador no tiene commits: la configuración no está comprometida")
    lead = prefix + "/"
    tracked = {p[len(lead):] for p in tracked_out.stdout.split("\0") if p.startswith(lead) and _guarded(p[len(lead):])}
    problems: list[str] = []
    for rel in disk:
        if rel not in tracked:
            problems.append(f"{prefix}/{rel}: no está rastreado por Git (hay que comprometerlo)")
    for line in status.stdout.splitlines():
        if len(line) < 4 or line.startswith("!!"):
            continue                                            # los ignorados ya cuentan como 'no rastreados' arriba
        for path in _paths_of(line):
            if path.startswith(lead) and _guarded(path[len(lead):]):
                problems.append(f"{path}: cambios sin commit ({line[:2].strip() or '?'})")
    for rel in sorted(tracked - set(disk)):
        problems.append(f"{prefix}/{rel}: está rastreado pero falta en disco")
    problems = list(dict.fromkeys(problems))
    if problems and strict:
        raise ConfigTamperedError("la configuración no coincide con el commit; " + "; ".join(problems))
    if problems:                                                # ADR 0034: ya no bloquea el arranque, solo avisa
        print("AVISO: la configuración no coincide con el commit; " + "; ".join(problems), file=sys.stderr)
    return disk
