"""Evidencia que ve la persona en `gate show`: la calcula el ORQUESTADOR (git, base de datos, resultados registrados), no los agentes.

Un agente puede afirmar «cumplí el plan»; aquí se muestra el diff real, la capa 3 recalculada, el build ejecutado por el orquestador,
los costos de la base y el estado del diario. Lo que dijo el agente (resumen, hallazgos) se muestra aparte y rotulado como tal.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .agents.diff import changed_files, diff_for_review, diff_stat
from .db import tasks as T
from .git.changes import verify_changes
from .git.guard import GitGuard
from .graph.wiring import NODE_EXTRA_PATTERNS
from .plan_owners import IMPLEMENTER, files_of

MAX_GATE_DIFF_CHARS = 120_000
RULE = "-" * 72


def _section(title: str) -> list[str]:
    return ["", RULE, title, RULE]


def implementer_mismatch(said: list[str], real: list[str]) -> str | None:
    """ATENCIÓN si lo que declara el implementer no coincide con lo que git muestra EN SUS ARCHIVOS. Los cambios de los testers (`*.spec.ts`,
    `e2e/**`) tienen otro dueño y no cuentan: se muestran aparte en CAMBIOS REALES."""
    mine = files_of(real, IMPLEMENTER)
    declared = sorted(set(said))
    if declared == mine:
        return None
    return f"  ATENCIÓN: el implementer declaró {', '.join(declared) or '(nada)'} pero git muestra en sus archivos {', '.join(mine) or '(nada)'}"


def _run_line(label: str, d: dict | None) -> str:
    r = (d or {}).get("_run") or {}
    if not r:
        return f"  {label}: (sin datos del run)"
    den = f" | DENEGACIONES: {', '.join(r['denials'])}" if r.get("denials") else ""
    return f"  {label}: run {str(r.get('run_id', ''))[:8]}, {r.get('status')}, {r.get('turns')} turnos{den}"


def header(meta: T.TaskMeta, gate: str, vals: dict) -> list[str]:
    mode_note = {"analysis": "ANÁLISIS: aprobar = aceptar el análisis; NO se implementa nada.",
                 "experiment": "EXPERIMENTO: no se publica nada (ni commit ni push); la rama queda LOCAL.",
                 "verify": "VERIFICACIÓN: experimento + unit y e2e EJECUTADOS POR EL ORQUESTADOR; no se publica nada (rama LOCAL).",
                 "full": "COMPLETA: como verify, hasta GATE-RELEASE (la publicación se describe en ese gate)."}[meta.mode]
    L = [f"Tarea {meta.id} | repo {meta.repo_short} | modo {meta.mode} | estado {meta.status}",
         f"  rama: {meta.branch or '-'} | worktree: {meta.worktree_path or '-'}",
         f"  requerimiento sha256: {(meta.requirement_sha256 or '-')[:16]}… | {mode_note}"]
    req = [ln for ln in (vals.get("requirement") or "").splitlines() if ln.strip()]      # sin líneas vacías intercaladas
    if req:
        L += ["  requerimiento (primeras líneas):"] + [f"    | {ln}" for ln in req[:8]]
    return L


def plan_evidence(vals: dict) -> list[str]:
    L = _section("EVIDENCIA DE LOS AGENTES (lo que cada uno afirma; el plan se compuso de ello)")
    L += [_run_line("analista", vals.get("analysis")), _run_line("ux_validator", vals.get("ux"))]
    if vals.get("mode") in ("verify", "full"):
        base = vals.get("unit_baseline")
        if base:
            from .agents.verify import count_passed
            n = count_passed(base.get("tail"))
            L += ["", f"  pruebas unitarias preexistentes (`npm test` del orquestador en origin/dev): "
                      f"{n if n is not None else '(no se pudo leer el conteo)'} en verde, exit {base.get('exit_code')}"]
        if vals.get("api_applicable"):
            L += ["", "  ADVERTENCIA: el analista marcó needs_api, pero api_tester no existe: la tarea NO podrá aprobarse (\"api requerido pero api_tester no existe\").",
                  "  Aprobar el plan solo permite llegar a ese resultado."]
        if vals.get("e2e_applicable") and not vals.get("e2e_available", True):
            L += ["", "  ADVERTENCIA: el analista marcó needs_e2e, pero este repo NO tiene pruebas E2E (e2e = false en repos.toml).",
                  "  El modo verify NO podrá aprobarse: «e2e requerido pero no disponible». Aprobar el plan solo permite llegar a ese resultado."]
    return L


def cierre_evidence(conn, guard: GitGuard | None, meta: T.TaskMeta, vals: dict, gate: str = "GATE-CIERRE", publishes: bool = False) -> list[str]:
    L: list[str] = []
    wt = Path(meta.worktree_path) if meta.worktree_path else None
    plan_files = list(vals.get("plan_files") or [])
    if guard is None or wt is None or not wt.is_dir():
        return _section("DIFF") + ["  (sin worktree: no se puede calcular el diff)"]
    # 1) Lo que cambió DE VERDAD (git), no lo que el implementer dice
    L += _section("CAMBIOS REALES (git, calculados por el orquestador)")
    L += ["  " + ln for ln in diff_stat(guard, wt).splitlines()]
    tracked, new = changed_files(guard, wt)
    real = sorted(set(tracked) | set(new))
    said = sorted(set(((vals.get("implementation") or {}).get("files_touched")) or []))
    mismatch = implementer_mismatch(said, real)
    if mismatch:
        L += [mismatch]
    # 2) Capa 3 recalculada ahora
    allowed = plan_files + NODE_EXTRA_PATTERNS["release"]
    rep = verify_changes(guard, wt, allowed)
    L += _section("CAPA 3 (recalculada ahora): cambios ⊆ archivos del plan")
    L += ["  OK: todos los cambios están dentro del plan"] if rep.ok else \
         ["  FALLA: cambios fuera del plan:"] + [f"    - {p}" for p in rep.unexpected]
    # 3) Build ejecutado por el orquestador
    b = vals.get("build")
    L += _section("BUILD (`npm run build`, ejecutado por el orquestador)")
    if b:
        L += [f"  {'OK' if b.get('ok') else 'FALLÓ'} | exit {b.get('exit_code')} | {b.get('seconds', 0):.1f}s | log: {b.get('log')}"]
        if not b.get("ok"):
            L += ["  " + ln for ln in (b.get("tail") or "").splitlines()[-15:]]
    else:
        L += ["  (no se ejecutó)"]
    # 3b) Pruebas ejecutadas por el orquestador (modo verify): exit code y reporte, no lo que el agente afirma
    if vals.get("mode") in ("verify", "full"):
        from .agents.verify import unit_counts
        c = unit_counts(vals.get("unit_baseline"), vals.get("unit_run"))
        L += _section("PRUEBAS UNITARIAS: preexistentes y agregadas por la tarea (conteo de `npm test`, ejecutado por el orquestador)")
        if c["before"] is None or c["now"] is None:
            L += ["  (no se pudo leer el conteo de la salida de `npm test`)"]
        else:
            L += [f"  preexistentes (baseline en origin/dev): {c['before']}", f"  ahora (con los cambios y specs de la tarea): {c['now']}",
                  f"  agregadas por la tarea: {c['added']}"]
        if not vals.get("e2e_available", True) and vals.get("e2e_applicable"):
            L += ["  E2E: requerido por el análisis pero NO disponible en este repo (e2e = false)"]
    for key, label, cmd in (("unit_run", "UNIT", "npm test -- --watch=false"), ("e2e_run", "E2E", "npm run test:e2e")):
        r = vals.get(key)
        if r is None and vals.get("mode") not in ("verify", "full"):
            continue
        L += _section(f"{label} (`{cmd}`, ejecutado por el orquestador)")
        if not r:
            L += ["  (no se ejecutó)"]
            continue
        L += [f"  {'OK' if r.get('ok') else 'FALLÓ'} | exit {r.get('exit_code')} | {r.get('seconds', 0):.1f}s | log: {r.get('log')}"]
        if r.get("port"):
            L += [f"  puerto de la tarea (E2E_PORT): {r['port']}"]
        rep = r.get("report")
        if rep:
            L += [f"  reporte JSON: {rep.get('expected')} en verde, {rep.get('unexpected')} fallidas, {rep.get('flaky')} inestables, "
                  f"{rep.get('skipped')} omitidas | {rep.get('path')}"]
        elif key == "e2e_run":
            L += ["  reporte JSON: (no legible: sin evidencia de que las pruebas corrieron)"]
        ch = r.get("changes")
        if key == "e2e_run" and ch is not None:
            L += [f"  e2e creados: {', '.join(ch['created']) or '(ninguno)'} | modificados: {', '.join(ch['modified']) or '(ninguno)'} | "
                  f"borrados: {', '.join(ch['deleted']) or '(ninguno)'}"]
            files = (rep or {}).get("files") or {}
            for f in list(ch["created"]) + list(ch["modified"]):
                st = files.get(f)
                L += [f"    {f}: " + (f"{st['expected']} en verde, {st['unexpected']} fallidas" if st else "NO aparece en el reporte")]
            if ch["modified"]:
                L += ["  ADVERTENCIA: la tarea MODIFICÓ pruebas e2e preexistentes; revisa el diff antes de aprobar."]
        L += [_run_line("agente", r)]
        if not r.get("ok"):
            L += ["  " + ln for ln in (r.get("tail") or "").splitlines()[-15:]]
    # 4) Lo que dijo el reviewer
    rv = vals.get("review")
    L += _section("REVISOR (lo que afirma el agente `code_reviewer`)")
    if rv:
        L += [f"  veredicto: {rv.get('verdict')} | aprobó el orquestador: {rv.get('passes')} | diff truncado: {rv.get('diff_truncated')}",
              _run_line("run", rv), f"  resumen: {rv.get('summary')}"]
        for f in rv.get("findings", []):
            L += [f"  - [{f['severity']}] {f['file']}" + (f":{f['line']}" if f.get("line") else "") + f" ({f['rule']}): {f['description']}"
                  + (f" → {f['suggestion']}" if f.get("suggestion") else "")]
        if not rv.get("findings"):
            L += ["  (sin hallazgos)"]
    else:
        L += ["  (no hay revisión)"]
    im = vals.get("implementation")
    L += _section("IMPLEMENTER (lo que afirma el agente `frontend_implementer`)")
    if im:
        L += [_run_line("run", im), f"  resumen: {im.get('summary')}"]
        for d in im.get("deviations_from_plan", []):
            L += [f"  desviación del plan: {d}"]
    L += _section("RESULTADOS DE NODOS")
    res = vals.get("results") or {}
    L += [f"  {k}: {v['status'] if isinstance(v, dict) else getattr(v, 'status', v)}" for k, v in res.items()] or ["  (ninguno)"]
    # 5) El diff completo
    diff, trunc = diff_for_review(guard, wt, MAX_GATE_DIFF_CHARS)
    L += _section("DIFF COMPLETO contra la rama base" + (" (TRUNCADO)" if trunc else ""))
    L += diff.splitlines() or ["(sin cambios)"]
    if gate == "GATE-RELEASE":
        L += _section("GATE-RELEASE")
        if publishes:      # el cableado REAL (run --real): aprobar publica en borrador
            L += ["  pruebas en verde en la rama LOCAL; aprobar PUBLICA EN DEV (commit + push fast-forward a dev, sin PR, sin force).",
                  f"  La rama {meta.branch or '(local)'} del worktree {wt} NO se sube: solo su commit llega a dev (ADR 0034)."]
        else:              # sin pasos de release (ensayo con nodos stub): fail-closed
            L += ["  publicación NO disponible en este run (sin pasos de release): aprobar NO publica nada (ni commit, ni push, ni PR) "
                  "y la tarea termina en `failed`.",
                  f"  La rama {meta.branch or '(local)'} queda en el worktree {wt}."]
    else:
        L += ["", f"Aprobar cierra el experimento. NO hay commit ni push: la rama {meta.branch or '(local)'} queda en el worktree {wt}."]
    return L


def intervention_evidence(conn, vals: dict, task_id: str) -> list[str]:
    L = _section("INTERVENCIÓN HUMANA: por qué se detuvo la tarea")
    L += [f"  halt: {vals.get('halt') or '(sin motivo de halt)'}", f"  espera de bloqueos vencida: {vals.get('lock_timeout')}",
          f"  reintentos acumulados: {vals.get('retries')}"]
    j = conn.execute("SELECT node, attempt, event, status, at, substr(state_hash, 1, 12) FROM node_journal WHERE task_id=? ORDER BY id",
                     (task_id,)).fetchall()
    L += _section("BITÁCORA DE NODOS CON ESCRITURA")
    L += [f"  {n:<12} intento {a} {e:<10} {s or '':<5} {at} hash {h}…" for n, a, e, s, at, h in j] or ["  (vacía)"]
    runs = conn.execute("SELECT agent_name, attempt, status, finished_at FROM runs WHERE task_id=? ORDER BY started_at", (task_id,)).fetchall()
    L += _section("RUNS")
    L += [f"  {a:<22} intento {n} {s:<11} fin {f or '(sin terminar)'}" for a, n, s, f in runs] or ["  (ninguno)"]
    held = [r[0] for r in conn.execute("SELECT path FROM file_locks WHERE task_id=? ORDER BY path_norm", (task_id,))]
    L += _section("BLOQUEOS DE ARCHIVOS QUE CONSERVA LA TAREA")
    L += [f"  {p}" for p in held] or ["  (ninguno)"]
    return L


def adr_section(vals: dict) -> list[str]:
    """ADR 0032: texto COMPLETO del ADR que viaja en el commit (lo escribió el orquestador en el worktree). Leído del disco, sin markup."""
    adr = vals.get("adr") or {}
    if not adr.get("path") or not vals.get("worktree"):
        return []
    try:
        text = (Path(vals["worktree"]) / adr["path"]).read_text(encoding="utf-8")
    except OSError as e:
        text = f"(no se pudo leer: {e})"
    return _section(f"ADR QUE SE PUBLICA CON ESTE CAMBIO: {adr['path']}") + [f"    | {ln}" for ln in text.splitlines()[:120]]


def release_section(release_draft, task_id: str, vals: dict) -> list[str]:
    """Bloque RELEASE del GATE-RELEASE (9.5): el borrador exacto y su release_hash. Si no se puede calcular, lo dice y el gate NO se puede aprobar."""
    if release_draft is None:
        return _section("RELEASE") + ["  sin calculador del release_hash: este gate NO se puede aprobar."]
    try:
        return release_draft(task_id, vals).render() + adr_section(vals)
    except Exception as e:  # noqa: BLE001 - el motivo se muestra; sin hash en el snapshot el release aborta
        return _section("RELEASE") + [f"  no se pudo calcular el borrador de la publicación: {type(e).__name__}: {e}", "  Este gate NO se puede aprobar."]


def make_evidence_builder(conn: sqlite3.Connection, guard: GitGuard | None, release_draft=None,
                          publishes: bool = False) -> Callable[[dict, dict], str]:
    """Devuelve `build(info, vals) -> str`, el texto de evidencia de `gate show` para el gate de `info`. `release_draft(task_id, vals)` (9.5) da el
    borrador y el release_hash del GATE-RELEASE. `publishes` (9.7): hay pasos REALES de release en este cableado; sin ellos, el texto del
    GATE-RELEASE dice que aprobar NO publica (fail-closed). Debe coincidir con el cableado que ejecutará la publicación."""
    def build(info: dict, vals: dict) -> str:
        task_id = info["task_id"]
        meta = T.get_meta(conn, task_id)
        gate = info["gate"]
        L = header(meta, gate, vals)
        if gate == "GATE-PLAN":
            L += plan_evidence(vals)
        elif gate == "GATE-CIERRE":
            L += cierre_evidence(conn, guard, meta, vals)
        elif gate == "HUMAN-INTERVENTION":
            L += intervention_evidence(conn, vals, task_id)
        elif gate == "GATE-RELEASE":
            L += release_section(release_draft, task_id, vals)
            L += cierre_evidence(conn, guard, meta, vals, gate="GATE-RELEASE", publishes=publishes)
        return "\n".join(L)
    return build
