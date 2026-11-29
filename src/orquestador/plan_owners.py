"""Dueño de cada archivo del plan (Etapa 9 / 9.4a) y delta de cada run con escritura.

El dueño se DERIVA de la ruta (no hay estado nuevo ni cambia el `plan_hash`):
  1. `e2e/**`      -> e2e_tester      (se evalúa ANTES que *.spec.ts: `e2e/x.spec.ts` es del e2e_tester)
  2. `*.spec.ts` y `src/test/**` (Gradle, Etapa 12) -> unit_tester
  3. todo lo demás -> implementer
  (antes que todo, la infraestructura de `INFRA_PATTERNS` -> devops; Etapa 12 F4)

Capa 3 por DELTA: antes de cada run con escritura se toma la huella (hash de contenido) de lo que el worktree ya trae distinto de HEAD;
después, el delta de ESE run debe caer en los archivos de su dueño. Lo que dejaron nodos anteriores no cuenta. La unión total
(plan + zonas de testers) sigue como segunda barrera.
"""
from __future__ import annotations

import fnmatch
import hashlib
from collections.abc import Iterable
from pathlib import Path

IMPLEMENTER, UNIT_TESTER, E2E_TESTER, DEVOPS = "implementer", "unit_tester", "e2e_tester", "devops"
ORCHESTRATOR = "orchestrator"   # `docs/adr/**`: solo lo escribe el orquestador (adr_flow); ningún nodo con agente lo posee
ADR_DIR = "docs/adr"
OWNERS = (IMPLEMENTER, UNIT_TESTER, E2E_TESTER, DEVOPS)
# Etapa 12 F4: infraestructura, SOLO del agente devops. Debe coincidir EXACTAMENTE con permissions.toml [policy.owned_paths].devops (lo
# exige una prueba). devops corre dentro del nodo `implementer` (después del implementer de código): su delta cuenta como de ese nodo.
INFRA_PATTERNS = ("**/Dockerfile*", "**/docker-compose*.yml", "**/docker-compose*.yaml", "**/compose*.yml", "**/compose*.yaml",
                  "docker/**", "**/entrypoint.sh", "**/Jenkinsfile", "scripts/*.sh", ".github/workflows/**", "amplify.yml", "infra/**",
                  "k8s/**", "helm/**")
NODE_OWNER = {"implementer": IMPLEMENTER, "verify_unit": UNIT_TESTER, "verify_e2e": E2E_TESTER}
CLEAN = "<limpio>"          # centinela: el archivo no difiere de HEAD
GONE = "<borrado>"          # centinela: el archivo rastreado ya no existe


def _norm(p: str) -> str:
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def is_infra(path: str) -> bool:
    """`**/X` vale en la raíz y en cualquier subcarpeta; el resto se ancla a la raíz del repo (`**` -> `*` de fnmatch)."""
    p = _norm(path)
    for pat in INFRA_PATTERNS:
        if pat.startswith("**/"):
            if fnmatch.fnmatchcase(p, pat[3:]) or fnmatch.fnmatchcase(p, "*/" + pat[3:]):
                return True
        elif fnmatch.fnmatchcase(p, pat.replace("**", "*")):
            return True
    return False


def owner_of(path: str) -> str:
    p = _norm(path)
    if p.startswith(ADR_DIR + "/"):
        return ORCHESTRATOR
    if is_infra(p):                                              # Etapa 12 F4: infraestructura, solo devops
        return DEVOPS
    if p.startswith("e2e/"):
        return E2E_TESTER
    if p.endswith(".spec.ts") or p.startswith("src/test/"):     # src/test/**: pruebas de un repo Gradle (Etapa 12 F3c)
        return UNIT_TESTER
    return IMPLEMENTER


def files_of(plan_files: Iterable[str], owner: str) -> list[str]:
    return [p for p in plan_files if owner_of(p) == owner]


def fingerprint(worktree: Path, changed: Iterable[str]) -> dict[str, str]:
    """{ruta: sha256 del contenido (o GONE)} de lo que difiere de HEAD, calculado por el orquestador."""
    out: dict[str, str] = {}
    for p in changed:
        f = Path(worktree) / p
        try:
            out[p] = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else GONE
        except OSError:
            out[p] = GONE
    return out


def delta(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Rutas que ESTE run creó, modificó, borró o restauró (huella distinta antes/después)."""
    return sorted(p for p in set(before) | set(after) if before.get(p, CLEAN) != after.get(p, CLEAN))


def delta_violations(node: str, plan_files: Iterable[str], changed: Iterable[str]) -> list[str]:
    """Rutas del delta que NO son del dueño del nodo. implementer: solo los archivos que el plan le asigna;
    unit_tester: `*.spec.ts` (los del plan y los derivados); e2e_tester: `e2e/**`."""
    owner = NODE_OWNER[node]
    plan = {_norm(p) for p in plan_files}
    bad = []
    for p in changed:
        own = owner_of(p)
        # devops corre dentro del nodo implementer: sus archivos del plan también caben en el delta de ese nodo (Etapa 12 F4). Que cada
        # agente solo toque los suyos lo garantizan sus reglas Edit/Write y owned_paths (permissions.toml).
        mine = (own == owner and (owner != IMPLEMENTER or p in plan)) or (owner == IMPLEMENTER and own == DEVOPS and p in plan)
        if not mine:
            bad.append(p)
    return bad
