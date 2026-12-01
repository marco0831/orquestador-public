"""Decisión del modo `verify` (Etapa 8): `verify_final` decide SOLO con las ejecuciones del orquestador.

Las pruebas las ejecuta el orquestador (`UnitRunner`, `E2eRunner`: exit code y, en E2E, el reporte JSON de Playwright). Lo que el agente
afirma (`tests_run`, `run_summary`) nunca entra en la decisión. La función es pura y no llama a ningún modelo: un fallo, una prueba no
ejecutada o una evidencia que falta son «no aprobado». Con `require_evidence` (grafo de producción) se exigen además los registros
`unit_run`/`e2e_run` del orquestador, de modo que ni un estado fabricado con `results` bastaría.
"""
from __future__ import annotations

import re

from ..graph.state import NodeResult, TaskState

_VITEST_TESTS = re.compile(r"^\s*Tests\s+(?:\d+ failed \| )?(?:\d+ skipped \| )?(\d+) passed", re.M)


def count_passed(tail: str | None) -> int | None:
    """Pruebas en verde que informa el resumen de vitest («Tests  131 passed (131)») en la salida del comando; None si no se lee."""
    m = _VITEST_TESTS.findall(re.sub(r"\x1b\[[0-9;]*m", "", tail or ""))
    return int(m[-1]) if m else None


def passed_of(run: dict | None) -> int | None:
    """En verde: del reporte JUnit si existe (backend, Etapa 12) o del resumen de vitest en la salida (front)."""
    rep = (run or {}).get("report") or {}
    if rep.get("junit"):
        return rep.get("passed")
    return count_passed((run or {}).get("tail"))


def skipped_of(run: dict | None) -> int:
    """Pruebas OMITIDAS según el reporte JUnit (0 si no hay). Etapa 12: las omitidas no cuentan como verdes."""
    rep = (run or {}).get("report") or {}
    return int(rep.get("skipped", 0)) if rep.get("junit") else 0


def unit_counts(baseline: dict | None, run: dict | None) -> dict:
    """Pruebas unitarias preexistentes (baseline ejecutado por el orquestador en origin/dev) y las que agregó la tarea (ahora - antes)."""
    before = passed_of(baseline)
    now = passed_of(run)
    return {"before": before, "now": now, "added": (now - before) if before is not None and now is not None else None}


E2E_TEST_FILE = re.compile(r"^e2e/(?:.+/)?[^/]+\.e2e\.ts$")           # lo único que ejecuta `testMatch: '**/*.e2e.ts'` (playwright.config.ts)
E2E_NEVER_RUN = re.compile(r"^e2e/.+\.(?:spec|test)\.ts$")            # parecen pruebas pero Playwright no las ejecuta


def classify_e2e_changes(tracked: list[str], new: list[str], exists) -> dict:
    """Cambios del worktree bajo `e2e/`, calculados desde Git por el orquestador (nunca del autoinforme del agente): creados (sin rastrear),
    modificados (rastreados que siguen existiendo) y borrados (rastreados que ya no existen)."""
    t = [p for p in tracked if p.startswith("e2e/")]
    return {"created": [p for p in new if p.startswith("e2e/")], "modified": [p for p in t if exists(p)],
            "deleted": [p for p in t if not exists(p)]}


def e2e_change_problems(changes: dict | None, report: dict | None) -> tuple[list[str], list[str]]:
    """(motivos de NO aprobación, advertencias). Se SUMA a que toda la suite tenga 0 fallidas (incluida la preexistente):
    - borrar un e2e preexistente bloquea; modificarlo es solo advertencia (y cuenta como evidencia si aparece en verde);
    - un `*.spec.ts`/`*.test.ts` bajo `e2e/` no se ejecuta nunca (`testMatch`): no aprueba;
    - cada `*.e2e.ts` nuevo o modificado debe aparecer en el reporte con ≥ 1 prueba en verde y 0 fallidas, y debe haber al menos uno."""
    if changes is None:
        return ["sin la clasificación de cambios e2e del orquestador (qué archivos de e2e/ creó, modificó o borró la tarea)"], []
    why: list[str] = []
    warn: list[str] = []
    if changes["deleted"]:
        why.append("la tarea borró pruebas e2e preexistentes: " + ", ".join(changes["deleted"]))
    touched = list(changes["created"]) + list(changes["modified"])
    for p in touched:
        if E2E_NEVER_RUN.match(p):
            why.append(f"{p} no se ejecutará: Playwright solo corre `e2e/**/*.e2e.ts` (testMatch); renómbralo a `.e2e.ts`")
    targets = [p for p in touched if E2E_TEST_FILE.match(p)]
    if not targets:
        why.append("el análisis marcó needs_e2e pero la tarea no creó ni modificó ningún `e2e/**/*.e2e.ts`: no hay prueba e2e del cambio")
    files = (report or {}).get("files") or {}
    for p in targets:
        st = files.get(p)
        if not st or st.get("expected", 0) < 1 or st.get("unexpected", 0) > 0:
            seen = "no aparece en el reporte de Playwright" if not st else f"{st.get('expected', 0)} en verde, {st.get('unexpected', 0)} fallidas"
            why.append(f"{p}: se esperaba ≥ 1 prueba en verde y 0 fallidas en el reporte del orquestador ({seen})")
    if changes["modified"]:
        warn.append("la tarea modificó pruebas e2e preexistentes (revisa el diff): " + ", ".join(changes["modified"]))
    return why, warn


def _unit_label(s: TaskState) -> str:
    """Comando de pruebas tal como lo ejecutó el orquestador (stack del repo: gradle o pnpm); si no consta, el texto npm de siempre."""
    for run in (s.unit_baseline, s.unit_run):
        cmd = (run or {}).get("command") or ""
        if ((run or {}).get("report") or {}).get("junit") or cmd.startswith("pnpm"):
            return f"`{cmd}`"
    return "`npm test`"


def tests_summary(s: TaskState) -> str:
    """Texto para el reviewer del modo verify: lo que EJECUTÓ el orquestador (baseline, `npm test`, E2E), tal cual, sin lo que digan los agentes."""
    c = unit_counts(s.unit_baseline, s.unit_run)
    unit = s.results.get("unit")
    label = _unit_label(s)
    lines = [f"- pruebas unitarias preexistentes ({label} en origin/dev): {c['before'] if c['before'] is not None else 'no se pudo leer el conteo'}"]
    if s.unit_run:
        omitted = skipped_of(s.unit_run)
        lines.append(f"- `{s.unit_run.get('command', 'npm test -- --watch=false')}` con los cambios y specs de la tarea: exit {s.unit_run.get('exit_code')}"
                     + (f"; {omitted} OMITIDAS" if omitted else "")
                     + f"{' (timeout)' if s.unit_run.get('timed_out') else ''}; en verde ahora: "
                     f"{c['now'] if c['now'] is not None else 'no se pudo leer el conteo'}; agregadas por la tarea: "
                     f"{c['added'] if c['added'] is not None else 'n/d'}; estado: {unit.status if unit else 'n/d'}")
    else:
        lines.append(f"- {label}: el orquestador no lo ha ejecutado todavía")
    e2e = s.results.get("e2e")
    if s.e2e_run:
        rep = s.e2e_run.get("report") or {}
        lines.append(f"- `npm run test:e2e`: exit {s.e2e_run.get('exit_code')}; reporte: {rep.get('expected', 'n/d')} en verde, "
                     f"{rep.get('unexpected', 'n/d')} fallidas; estado: {e2e.status if e2e else 'n/d'}")
    else:
        lines.append(f"- E2E: {e2e.status + ' (' + e2e.detail + ')' if e2e else 'no ejecutado'}")
    return "\n".join(lines)


def result_from_run(run: dict, *, need_report: bool = False) -> NodeResult:
    """Estado de un nodo de pruebas a partir de la ejecución del orquestador (`BuildResult.asdict()`)."""
    if run.get("timed_out"):
        return NodeResult(status="failed", detail="timeout: el comando no terminó a tiempo")
    if run.get("exit_code") != 0:
        return NodeResult(status="failed", detail=f"{run.get('command', 'comando')} terminó con exit {run.get('exit_code')}")
    rep = run.get("report") or {}
    if rep.get("junit"):                                   # backend (Etapa 12): el XML JUnit es la evidencia
        if rep.get("failures", 0) or rep.get("errors", 0):
            return NodeResult(status="failed", detail=f"JUnit: {rep.get('failures')} fallida(s) y {rep.get('errors')} con error")
        if rep.get("passed", 0) < 1:
            return NodeResult(status="failed", detail="JUnit: ninguna prueba ejecutada y en verde")
        if rep.get("skipped", 0):
            return NodeResult(status="ok", detail=f"{run.get('command', 'comando')}: exit 0; {rep['passed']} en verde y "
                                                  f"{rep['skipped']} OMITIDAS (no cuentan como verdes; ¿Docker abajo?)")
    elif run.get("command", "").startswith(("gradlew", "sh")):
        return NodeResult(status="failed", detail="exit 0 pero sin XML JUnit legible: no hay evidencia de que las pruebas corrieron")
    if need_report:
        rep = run.get("report")
        if not rep:
            return NodeResult(status="failed", detail="exit 0 pero sin reporte JSON legible: no hay evidencia de que las pruebas corrieron")
        if rep.get("unexpected", 0) > 0:
            return NodeResult(status="failed", detail=f"el reporte cuenta {rep['unexpected']} prueba(s) fallida(s)")
        if rep.get("expected", 0) < 1:
            return NodeResult(status="failed", detail="el reporte no cuenta ninguna prueba ejecutada y en verde")
    return NodeResult(status="ok", detail=f"{run.get('command', 'comando')}: exit 0")


API_NOT_AVAILABLE = "api requerido pero api_tester no existe"


def decide_verify(s: TaskState, *, require_evidence: bool) -> list[str]:
    """Motivos por los que verify y full NO se aprueban (lista vacía = aprobado). UNA sola regla para ambos modos."""
    why: list[str] = []
    if s.api_applicable:
        why.append(API_NOT_AVAILABLE)                 # el análisis marcó needs_api y api_tester no existe: no se aprueba por omisión
    bad = sorted(k for k, v in s.results.items() if v.status == "failed")
    if bad:
        why.append("fallaron: " + ", ".join(bad))
    build = s.results.get("build")
    if build is not None and build.status != "ok":
        why.append(f"build no aprobado (estado: {build.status})")
    if s.review_ok is not True:
        why.append("la revisión no está aprobada")
    unit = s.results.get("unit")
    if unit is None or unit.status != "ok":
        why.append(f"unit no aprobado (estado: {unit.status if unit else 'no ejecutado'}): solo un unit ejecutado y en verde cuenta")
    if require_evidence and not (s.unit_baseline and s.unit_baseline.get("ok") and s.unit_baseline.get("exit_code") == 0):
        why.append(f"sin el {_unit_label(s)} de base del orquestador sobre origin/dev (exit 0): no se sabe qué pruebas eran preexistentes")
    if require_evidence and not (s.unit_run and s.unit_run.get("ok") and s.unit_run.get("exit_code") == 0
                                 and not s.unit_run.get("timed_out")):
        why.append(f"sin la ejecución de {_unit_label(s)} del orquestador (exit 0): no hay evidencia del unit")
    e2e = s.results.get("e2e")
    if s.e2e_applicable and not s.e2e_available:
        why.append("e2e requerido pero no disponible: el análisis marcó needs_e2e y este repo no tiene pruebas E2E (e2e = false en repos.toml)")
    elif s.e2e_applicable:
        if e2e is None or e2e.status != "ok":
            why.append(f"e2e no aprobado (estado: {e2e.status if e2e else 'no ejecutado'}): el análisis lo marcó como necesario")
        if require_evidence and s.e2e_available:
            rep = (s.e2e_run or {}).get("report") or {}
            if not (s.e2e_run and s.e2e_run.get("ok") and s.e2e_run.get("exit_code") == 0
                    and rep.get("unexpected") == 0 and rep.get("expected", 0) >= 1):
                why.append("sin la ejecución de `npm run test:e2e` del orquestador (exit 0 y reporte con pruebas en verde)")
            else:
                why += e2e_change_problems((s.e2e_run or {}).get("changes"), rep)[0]
    elif e2e is not None and e2e.status not in ("no_aplica", "ok"):
        why.append(f"e2e en estado inesperado: {e2e.status}")
    return why
