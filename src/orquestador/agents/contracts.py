"""Contratos de salida de los agentes (pydantic) y validaciones del orquestador sobre lo que dicen.

Mecanismo (verificado con una sonda de haiku, Etapa 7): `claude -p --json-schema <esquema> --output-format stream-json` entrega la
salida en el campo `structured_output` del evento `result`; si faltara, se intenta `result_text` como JSON. SIEMPRE se valida con
pydantic (`extra="forbid"`): una salida inválida hace fallar el run y no muta el estado.

Un contrato dice lo que el agente AFIRMA. Lo que importa lo vuelve a comprobar el orquestador con evidencia propia: los archivos del plan
contra el repo, los cambios contra la capa 3 (git), el build ejecutado por el orquestador, el diff calculado por el orquestador.
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..errors import OrchestratorError
from ..plan_owners import DEVOPS, E2E_TESTER, IMPLEMENTER, UNIT_TESTER, owner_of

MAX_PLAN_FILES = 10


class ContractViolation(OrchestratorError):
    """La salida del agente no cumple su contrato (o contradice la evidencia del orquestador)."""


class _C(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- analista ------------------------------------------------------------------------------
class PlanFile(_C):
    path: str = Field(min_length=1, max_length=200)
    action: Literal["modify", "create"]
    owner: Literal["implementer", "unit_tester", "e2e_tester", "devops"]    # quién lo escribe; se contrasta con `owner_of(path)` (9.4a)
    reason: str = Field(min_length=1, max_length=300)


class Risk(_C):
    description: str = Field(min_length=1, max_length=400)
    severity: Literal["low", "medium", "high"]
    mitigation: str = Field(default="", max_length=300)


class ContextRequest(_C):
    """Etapa 11 (ADR 0038): contexto que el planificador (sin herramientas) pide al explorador. Una ruta, una pregunta o ambas."""
    path: str | None = Field(default=None, max_length=200)
    question: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _one(self):
        if not (self.path or self.question):
            raise ValueError("una petición de contexto necesita `path` o `question`")
        return self


class BackendNeed(_C):
    """Etapa 12 F5: el cambio necesita backend. Es una PROPUESTA: la tarea ligada solo la crea una persona (`tasks create --linked-to`)."""
    repo: str = Field(min_length=1, max_length=60)               # short de repos.toml (kind=backend)
    contract: str = Field(min_length=1, max_length=600)          # endpoint / DTO que el front necesita
    files: list[str] = Field(default_factory=list, max_length=10)


class DevopsNeed(_C):
    repo: str = Field(min_length=1, max_length=60)               # short de repos.toml
    file: str = Field(min_length=1, max_length=200)


class AnalystOutput(_C):
    summary: str = Field(min_length=1, max_length=1500)
    approach: list[str] = Field(min_length=1, max_length=12)
    plan_files: list[PlanFile] = Field(default_factory=list, max_length=MAX_PLAN_FILES)
    risks: list[Risk] = Field(default_factory=list, max_length=10)
    open_questions: list[str] = Field(default_factory=list, max_length=10)
    out_of_scope: list[str] = Field(default_factory=list, max_length=10)
    needs_e2e: bool = False
    needs_api: bool = False
    estimated_effort: Literal["trivial", "small", "medium", "large"]
    ux_applied: list[str] = Field(default_factory=list, max_length=20)     # ADR 0037: hallazgos de UX incorporados al plan
    ux_deferred: list[str] = Field(default_factory=list, max_length=20)    # ... y los descartados, cada uno con su motivo
    adr: "AdrProposal | None" = None      # decisión de arquitectura que el plan introduce (la escribe el ORQUESTADOR, nunca el agente)
    needs_context: list[ContextRequest] = Field(default_factory=list, max_length=5)   # ADR 0038: una sola vuelta extra del explorador
    needs_backend: BackendNeed | None = None     # Etapa 12 F5: propuesta de tarea ligada (se valida contra repos.toml)
    needs_devops: DevopsNeed | None = None


class AdrProposal(_C):
    title: str = Field(min_length=1, max_length=120)
    context: str = Field(min_length=1, max_length=2000)
    decision: str = Field(min_length=1, max_length=2000)
    consequences: str = Field(min_length=1, max_length=2000)
    alternatives: list[str] = Field(default_factory=list, max_length=5)


AnalystOutput.model_rebuild()


# ---- explorador (Etapa 11, ADR 0038) ---------------------------------------------------------
class LineRange(_C):
    start: int = Field(ge=1)
    end: int = Field(ge=1)


class ExplorerFile(_C):
    path: str = Field(min_length=1, max_length=200)
    why: str = Field(min_length=1, max_length=300)
    ranges: list[LineRange] = Field(default_factory=list, max_length=5)    # vacío = archivo completo (con tope)


class ExplorerOutput(_C):
    """Lo que el explorador AFIRMA que es relevante. El orquestador NO confía en él: lee él mismo esos rangos (agents/dossier.py)."""
    files: list[ExplorerFile] = Field(max_length=20)                    # obligatorio (vacío explícito si no encontró nada)
    symbols: list[str] = Field(default_factory=list, max_length=30)
    open_questions: list[str] = Field(default_factory=list, max_length=10)
    notes: str = Field(default="", max_length=800)


# ---- ux_validator --------------------------------------------------------------------------
class UxFinding(_C):
    severity: Literal["blocker", "major", "minor", "info"]
    area: Literal["copy", "a11y", "layout", "consistency", "states", "other"]
    description: str = Field(min_length=1, max_length=500)
    file: str | None = Field(default=None, max_length=200)
    recommendation: str = Field(default="", max_length=400)


class UxOutput(_C):
    verdict: Literal["ok", "ok_with_notes", "changes_needed"]
    findings: list[UxFinding] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=800)


# ---- frontend_implementer ------------------------------------------------------------------
class ImplementerOutput(_C):
    summary: str = Field(min_length=1, max_length=1500)
    files_touched: list[str] = Field(default_factory=list, max_length=20)    # autoinforme: NO se confía (manda la capa 3)
    build_run: bool = False
    build_summary: str = Field(default="", max_length=600)
    deviations_from_plan: list[str] = Field(default_factory=list, max_length=10)
    notes_for_reviewer: str = Field(default="", max_length=800)


# ---- code_reviewer -------------------------------------------------------------------------
class ReviewFinding(_C):
    severity: Literal["blocker", "major", "minor", "nit"]
    file: str = Field(min_length=1, max_length=200)
    line: int | None = Field(default=None, ge=1)
    rule: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=600)
    suggestion: str = Field(default="", max_length=600)


class ReviewerOutput(_C):
    verdict: Literal["approve", "request_changes"]
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=30)
    rules_checked: list[str] = Field(default_factory=list, max_length=20)
    summary: str = Field(min_length=1, max_length=1500)


# ---- unit_tester / e2e_tester (modo verify) ------------------------------------------------
# Lo que el agente AFIRMA (autoinforme: NO se confía). El resultado de las pruebas lo decide el orquestador ejecutando el comando
# autoritativo (`npm test -- --watch=false`, `npm run test:e2e`) y leyendo su exit code (y el reporte JSON en e2e).
class UnitTesterOutput(_C):
    summary: str = Field(min_length=1, max_length=1500)
    specs_added: list[str] = Field(default_factory=list, max_length=20)      # specs que dice haber creado o editado
    tests_run: bool = False
    run_summary: str = Field(default="", max_length=600)
    notes: str = Field(default="", max_length=800)


class E2eTesterOutput(_C):
    summary: str = Field(min_length=1, max_length=1500)
    e2e_files_added: list[str] = Field(default_factory=list, max_length=20)  # pruebas de e2e/ que dice haber creado o editado
    tests_run: bool = False
    run_summary: str = Field(default="", max_length=600)
    notes: str = Field(default="", max_length=800)


CONTRACTS: dict[str, type[BaseModel]] = {
    "explorador": ExplorerOutput, "analista": AnalystOutput, "ux_validator": UxOutput,
    "frontend_implementer": ImplementerOutput, "code_reviewer": ReviewerOutput,
    "unit_tester": UnitTesterOutput, "e2e_tester": E2eTesterOutput,
    "backend_implementer": ImplementerOutput, "backend_unit_tester": UnitTesterOutput,      # Etapa 12 F3d: mismos contratos que front
    "devops": ImplementerOutput,                                                               # Etapa 12 F4: implementa infraestructura
}

# Palabras clave del esquema que el CLI podría no admitir: el modelo recibe un esquema simple (tipos, enums, required, anidados) y
# los límites los impone pydantic al validar. La sonda solo probó el subconjunto sin estas palabras.
_STRIP = {"minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum", "pattern", "default", "title"}


def schema_for(contract: type[BaseModel]) -> dict:
    """JSON Schema para `--json-schema`, sin límites ni títulos; los límites se validan con pydantic."""
    def clean(node, names: bool = False):
        if isinstance(node, dict):
            if names:                    # claves = nombres de campo o de definición: no se filtran, solo se limpian sus valores
                return {k: clean(v) for k, v in node.items()}
            return {k: clean(v, names=k in ("properties", "$defs")) for k, v in node.items() if k not in _STRIP}
        if isinstance(node, list):
            return [clean(x) for x in node]
        return node
    return clean(contract.model_json_schema())


def review_passes(out: ReviewerOutput, diff_truncated: bool, context_truncated: bool = False) -> bool:
    """El reviewer aprueba solo con veredicto `approve`, sin hallazgos blocker/major y habiendo visto COMPLETOS el diff y los
    archivos del plan (ADR 0038 F3: sin herramientas no puede leer lo que falte)."""
    if diff_truncated or context_truncated:
        return False
    return out.verdict == "approve" and not any(f.severity in ("blocker", "major") for f in out.findings)


# ---- validación de rutas del plan contra el repo ----------------------------------------------
def clean_path(raw: str) -> str:
    p = raw.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    if (not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p) or "\x00" in p or p.endswith("/")
            or any(seg in ("..", "", ".") for seg in p.split("/")) or re.search(r"[*?<>|\"]", p)):
        raise ContractViolation(f"ruta de plan no válida: {raw!r}")
    return p


def is_protected(path: str, protected: list[str]) -> bool:
    """Misma noción que `PermissionManager.disallowed_tools`: el patrón y su variante en cualquier subdirectorio."""
    for pat in protected:
        pat = pat.replace("**", "*")
        if fnmatch.fnmatchcase(path, pat) or fnmatch.fnmatchcase(path, "*/" + pat):
            return True
    return False


def validate_plan_files(a: AnalystOutput, worktree: Path, protected: list[str], mode: str) -> list[str]:
    """Rutas normalizadas del plan, comprobadas contra el repo (no contra lo que el analista dice):
    ≤10, sin duplicados, ninguna protegida, `modify` existe y `create` no existe. En modo `experiment` debe haber ≥1."""
    problems: list[str] = []
    out: list[str] = []
    for f in a.plan_files:
        try:
            p = clean_path(f.path)
        except ContractViolation as e:
            problems.append(str(e))
            continue
        real_owner = owner_of(p)
        if f.owner != real_owner:
            hint = " (`e2e/**` solo lo escribe el e2e_tester, nunca el implementer)" if real_owner == E2E_TESTER else                    " (los `*.spec.ts` los escribe el unit_tester)" if real_owner == UNIT_TESTER else ""
            problems.append(f"{p}: dueño declarado {f.owner} pero por su ruta es de {real_owner}{hint}")
        elif real_owner not in (IMPLEMENTER, DEVOPS) and mode in ("experiment", "analysis"):
            problems.append(f"{p}: es de {real_owner} y el modo {mode} no ejecuta testers; usa el modo verify")
        elif real_owner == E2E_TESTER and not a.needs_e2e:
            problems.append(f"{p}: es de e2e_tester pero el análisis no marcó needs_e2e")
        if p in out:
            problems.append(f"archivo repetido en el plan: {p}")
        elif real_owner != DEVOPS and is_protected(p, protected):     # infraestructura: solo devops, por owned_paths (Etapa 12 F4)
            problems.append(f"{p} es una ruta protegida: ningún agente puede escribirla")
        elif f.action == "modify" and not (Path(worktree) / p).is_file():
            problems.append(f"{p}: acción 'modify' pero no existe en el repo")
        elif f.action == "create" and (Path(worktree) / p).exists():
            problems.append(f"{p}: acción 'create' pero ya existe en el repo")
        out.append(p)
    if mode in ("experiment", "verify", "full") and not a.plan_files:
        problems.append(f"el modo {mode} exige al menos un archivo en el plan")
    if problems:
        raise ContractViolation("plan_files inválido: " + "; ".join(problems))
    return out


UX_RANK = {"blocker": 3, "major": 2, "minor": 1, "info": 0}
UX_LEVEL = {"off": 99, "major": 2, "minor": 1}


def ux_to_apply(ux: UxOutput, level: str) -> list[UxFinding]:
    """ADR 0037: hallazgos de UX que deben entrar al plan (severidad >= `level`; `off` = ninguno)."""
    return [f for f in ux.findings if UX_RANK[f.severity] >= UX_LEVEL[level]]


def render_plan(a: AnalystOutput, ux: UxOutput) -> str:
    """Texto del plan que ve la persona en el gate. Lo compone el orquestador, de forma determinista: el `plan_hash` lo cubre."""
    L = ["RESUMEN", a.summary, "", "PASOS"] + [f"{i}. {s}" for i, s in enumerate(a.approach, 1)]
    L += ["", "ARCHIVOS"] + ([f"- {f.action} {f.path} [{f.owner}]: {f.reason}" for f in a.plan_files] or ["- (ninguno)"])
    L += ["", "RIESGOS"] + ([f"- [{r.severity}] {r.description}" + (f" (mitigación: {r.mitigation})" if r.mitigation else "")
                             for r in a.risks] or ["- (ninguno declarado)"])
    L += ["", "PREGUNTAS ABIERTAS"] + ([f"- {q}" for q in a.open_questions] or ["- (ninguna)"])
    L += ["", "FUERA DE ALCANCE"] + ([f"- {x}" for x in a.out_of_scope] or ["- (nada declarado)"])
    L += ["", f"ESFUERZO: {a.estimated_effort} | E2E: {'sí' if a.needs_e2e else 'no'} | API: {'sí' if a.needs_api else 'no'}"]
    L += ["", f"UX (veredicto: {ux.verdict})"] + (
        [f"- [{f.severity}/{f.area}] {f.description}" + (f" ({f.file})" if f.file else "")
         + (f" → {f.recommendation}" if f.recommendation else "") for f in ux.findings] or ["- (sin hallazgos)"])
    if ux.notes:
        L += ["", f"Notas de UX: {ux.notes}"]
    if a.ux_applied or a.ux_deferred:
        L += ["", "UX APLICADO (obligatorio en la implementación)"] + ([f"- {x}" for x in a.ux_applied] or ["- (ninguno)"])
        L += ["", "UX DESCARTADO (motivo)"] + ([f"- {x}" for x in a.ux_deferred] or ["- (ninguno)"])
    return "\n".join(L)
