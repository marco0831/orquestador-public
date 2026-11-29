"""Nodos REALES del grafo (agentes sobre `ClaudeRunner`, worktree, build y diff del orquestador).

`make_real_nodes(rt)` devuelve las funciones que sustituyen a las stub de `graph/nodes.py` cuando el `Wiring` trae un `AgentRuntime`.
Cada nodo devuelve solo actualizaciones del estado; la capa 3, la bitácora y los bloqueos los aplica el envoltorio de `make_nodes`.
"""
from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from ..config.limits import LimitsConfig
from ..db import tasks as T
from ..errors import ConfigError
from ..git.guard import GitGuard
from ..graph.nodes import plan_hash
from ..graph.routes import TESTED_MODES
from ..graph.state import NodeResult, TaskState
from ..linked import render_links, validate_links
from ..ports import PortAllocator
from .build import BuildRunner, CommandRunner
from .review_context import build_review_context
from .contracts import (AnalystOutput, ExplorerFile, ReviewerOutput, UxOutput, render_plan, review_passes, ux_to_apply, validate_plan_files)
from .dossier import build_dossier
from .diff import changed_files, diff_for_review
from .executor import AgentExecutor
from ..plan_owners import DEVOPS, IMPLEMENTER, files_of
from .infra_check import check_infra
from .preflight import infra_problems
from .prompts import (analyst_prompt, analyst_ux_revision_prompt, devops_prompt, e2e_tester_prompt, explorer_prompt, implementer_prompt,
                      reviewer_prompt, unit_tester_prompt, ux_prompt)
from .verify import classify_e2e_changes, result_from_run, tests_summary
from .workspace import WorkspaceService


@dataclass
class AgentRuntime:
    executor: AgentExecutor
    workspace: WorkspaceService
    build: BuildRunner
    guard: GitGuard
    conn: sqlite3.Connection
    protected: list[str]          # permissions.toml -> policy.protected_write_paths
    limits: LimitsConfig
    # Modo `verify` (Etapa 8): el orquestador reejecuta los comandos autoritativos y reserva un puerto por tarea para el servidor E2E.
    unit: CommandRunner | None = None         # `npm test -- --watch=false`
    e2e: CommandRunner | None = None          # `npm run test:e2e`
    ports: PortAllocator | None = None
    ux_apply: str = "off"                     # ADR 0037: [gates] ux_apply
    protected_read: list[str] = field(default_factory=list)   # permissions.toml -> policy.protected_read_paths (el dossier no las lee)
    stacks: dict = field(default_factory=dict)  # Etapa 12: {repo_short: config.stacks.Stack}; vacío = todo es angular-npm (agentes de front)
    repo_kinds: dict = field(default_factory=dict)  # Etapa 12 F5: {repo_short: kind} de repos.toml (tareas ligadas y gates §5)

    def repo_of(self, task_id: str) -> str:
        return self.conn.execute("SELECT repo_short FROM tasks WHERE id=?", (task_id,)).fetchone()[0]


def _feedback(s: TaskState) -> str:
    """Observaciones de la vuelta anterior (build fallido o hallazgos del reviewer) para el implementer."""
    parts: list[str] = []
    if s.build and not s.build.get("ok", True):
        parts.append("El build ejecutado por el orquestador FALLÓ:\n" + (s.build.get("tail") or ""))
    if s.review and not s.review.get("passes", True):
        for f in s.review.get("findings", []):
            if f.get("severity") in ("blocker", "major"):
                parts.append(f"[{f['severity']}] {f['file']}" + (f":{f['line']}" if f.get("line") else "")
                             + f" ({f['rule']}): {f['description']} → {f.get('suggestion', '')}")
        if s.review.get("diff_truncated"):
            parts.append("El diff superó el tamaño máximo y el reviewer no pudo verlo completo: reduce el cambio.")
    return "\n".join(parts)


def make_real_nodes(rt: AgentRuntime) -> dict:
    def _stack_note(task_id: str) -> str:
        """Etapa 12 F3c: el analista sabe el stack del repo para planear rutas y pruebas correctas (vacío en front)."""
        st = rt.stacks.get(rt.repo_of(task_id))
        if st is None or getattr(st, "test_report", "") != "junit-xml":
            return ""
        return ("## Stack del repositorio (lo indica el orquestador)\nSpring Boot con Gradle: el código va en `src/main/**` y las pruebas en "
                "`src/test/**`. Los archivos de Gradle están protegidos: no los incluyas en el plan. La infraestructura (Dockerfile, compose, "
                "workflows) solo la escribe el agente devops: si hace falta, inclúyela con owner `devops`.\n\n")

    async def prepare_worktree(s: TaskState) -> dict:
        # Lo lento (fetch, worktree, junction) va en un hilo y SQLite solo se toca en el hilo del bucle (WorkspaceService.aprepare).
        info = await rt.workspace.aprepare(s.task_id)
        out: dict = {"worktree": info["path"], "branch": info["branch"]}
        stack = rt.stacks.get(rt.repo_of(s.task_id))
        if stack is not None and s.mode != "analysis":          # Etapa 12 F3b: core-starter en ~/.m2 y Docker, ANTES de cualquier comando
            from .preflight import stack_problems
            problems = await asyncio.to_thread(stack_problems, stack, with_tests=s.mode in TESTED_MODES)
            if problems:
                out.update(status="failed", detail="entorno no listo para este repo: " + " | ".join(problems))
                return out
        if s.mode in TESTED_MODES:
            # Baseline: `npm test` sobre el worktree SIN tocar (origin/dev), ejecutado por el orquestador. Si no pasa, el repo todavía no
            # admite `verify` (su base no tiene pruebas unitarias ejecutables) y no se lanza ningún agente. También da las preexistentes.
            unit, _, _ = _need_verify()
            base = await unit.run(Path(info["path"]), s.task_id)
            out["unit_baseline"] = base.asdict()
            if not base.ok:
                out.update(status="failed", detail=(f"verify no disponible: `{base.command}` NO pasa en origin/dev "
                                                    f"(exit {base.exit_code}); corrige las pruebas del repo antes de usar este modo"))
        return out

    async def analista(s: TaskState) -> dict:
        """ADR 0038: explorador (lee) -> dossier (lo arma el ORQUESTADOR) -> analista (opus, sin herramientas) -> [1 vuelta de contexto] -> UX."""
        wt, repo = Path(s.worktree), rt.repo_of(s.task_id)

        def check(out: AnalystOutput) -> None:                      # contra el repo, no contra lo que el analista dice
            validate_plan_files(out, wt, rt.protected, s.mode)
            validate_links(out, rt.repo_kinds)                       # Etapa 12 F5: repos de la tarea ligada contra repos.toml

        def check_first(out: AnalystOutput) -> None:                # si pide contexto, el plan se valida en la vuelta siguiente
            if not out.needs_context:
                check(out)

        def finalize(out: AnalystOutput, dossier) -> AnalystOutput:
            """Lo que siga faltando tras la vuelta final pasa a preguntas abiertas: GATE-PLAN no se aprueba solo con preguntas abiertas."""
            extra = [f"Contexto no disponible: {r.path or ''}" + (f" — {r.question}" if r.question else "") for r in out.needs_context]
            if dossier.truncated:
                extra.append("El dossier se truncó por tamaño: el plan puede no haber visto todos los archivos relevantes.")
            if not extra:
                return out
            return out.model_copy(update={"open_questions": (list(out.open_questions) + extra)[:10], "needs_context": []})

        async def explore(requests=None):
            return await rt.executor.run("explorador", task_id=s.task_id, repo_short=repo, cwd=wt,
                                         prompt=explorer_prompt(s.requirement, s.mode, requests))

        e = await explore()
        found: list[ExplorerFile] = list(e.output.files)
        dossier = build_dossier(wt, found, rt.protected_read)
        runs = {"_run_explorer": e.meta()}
        a = await rt.executor.run("analista", task_id=s.task_id, repo_short=repo, cwd=wt, validate=check_first,
                                  prompt=analyst_prompt(s.requirement, s.mode, _stack_note(s.task_id) + dossier.text))
        runs["_run"] = a.meta()
        analysis: AnalystOutput = a.output
        if analysis.needs_context:                                   # UNA sola vuelta más
            e2 = await explore(list(analysis.needs_context))
            asked = [ExplorerFile(path=r.path, why="pedido por el planificador") for r in analysis.needs_context if r.path]
            found += [*e2.output.files, *asked]
            dossier = build_dossier(wt, found, rt.protected_read)
            a = await rt.executor.run("analista", task_id=s.task_id, repo_short=repo, cwd=wt, validate=check,
                                      prompt=analyst_prompt(s.requirement, s.mode, _stack_note(s.task_id) + dossier.text, final=True))
            runs.update(_run_explorer_2=e2.meta(), _run_context=a.meta())
            analysis = a.output
        analysis = finalize(analysis, dossier)
        files = validate_plan_files(analysis, wt, rt.protected, s.mode)
        u = await rt.executor.run("ux_validator", task_id=s.task_id, repo_short=repo, prompt=ux_prompt(s.requirement, analysis),
                                  cwd=wt, plan_files=files)
        ux: UxOutput = u.output
        pending = ux_to_apply(ux, rt.ux_apply)
        if pending:                                                  # ADR 0037: el plan que ve la persona ya trae la UX
            a2 = await rt.executor.run("analista", task_id=s.task_id, repo_short=repo, cwd=wt, validate=check,
                                       prompt=analyst_ux_revision_prompt(s.requirement, s.mode, analysis, pending, dossier.text))
            analysis = finalize(a2.output, dossier)
            files = validate_plan_files(analysis, wt, rt.protected, s.mode)
            runs["_run_ux_revision"] = a2.meta()
        plan = render_plan(analysis, ux)
        grant = T.write_grant(rt.conn, s.task_id)
        if grant:                                     # Etapa 12 F3a: el permiso va DENTRO del plan, así entra en el plan_hash y GATE-PLAN lo muestra
            plan = f"ESCRIBE EN BACKEND (permiso por tarea, --allow-write): {grant}\n\n{plan}"
        links = render_links(analysis, s.task_id)    # Etapa 12 F5: la propuesta va en el plan (plan_hash) y GATE-PLAN la muestra
        plan = f"{plan}\n\n{links}" if links else plan
        return {"analysis": {**analysis.model_dump(), **runs, "_dossier": dossier.meta(), "_repo_kind": rt.repo_kinds.get(repo, "")}, "ux": {**ux.model_dump(), "_run": u.meta()},
                "plan": plan, "plan_files": files, "plan_hash": plan_hash(plan, files),
                "e2e_applicable": analysis.needs_e2e, "api_applicable": analysis.needs_api}

    def _agent(task_id: str, role: str, default: str) -> tuple[str, object]:
        """Etapa 12 F3c: el agente de cada rol lo decide el stack del repo (config/stacks.toml); sin stack, el de front."""
        st = rt.stacks.get(rt.repo_of(task_id))
        return (getattr(st, role) if st is not None else default), st

    async def implementer(s: TaskState) -> dict:
        # Etapa 12 F4: el código lo escribe el implementer del stack; la infraestructura, SOLO devops (después, en el mismo nodo).
        infra = files_of(s.plan_files, DEVOPS)
        problems = infra_problems(infra)
        if problems:                                                 # preflight: sin Docker no se puede validar el compose; no se lanza nada
            return {"halt": "preflight de infraestructura: " + " | ".join(problems)}
        impl: dict = {}
        if files_of(s.plan_files, IMPLEMENTER) or not infra:
            agent, st = _agent(s.task_id, "implementer", "frontend_implementer")
            call = await rt.executor.run(agent, task_id=s.task_id, repo_short=rt.repo_of(s.task_id),
                                         prompt=implementer_prompt(s.requirement, s.plan, s.plan_files, _feedback(s), st),
                                         cwd=Path(s.worktree), plan_files=s.plan_files)
            impl = {**call.output.model_dump(), "_run": call.meta()}
        if infra:
            d = await rt.executor.run("devops", task_id=s.task_id, repo_short=rt.repo_of(s.task_id),
                                      prompt=devops_prompt(s.requirement, s.plan, s.plan_files, _feedback(s)),
                                      cwd=Path(s.worktree), plan_files=s.plan_files)
            impl = {**d.output.model_dump(), "_run": d.meta()} if not impl else {**impl, "_devops": {**d.output.model_dump(), "_run": d.meta()}}
        return {"implementation": impl, "review_ok": None, "build": None, "review": None}

    async def build_check(s: TaskState) -> dict:
        res = await rt.build.run(Path(s.worktree), s.task_id)
        build = res.asdict()
        infra = files_of(s.plan_files, DEVOPS)
        if infra:                                                    # Etapa 12 F4: validación estática; nunca up/build/push
            chk = await asyncio.to_thread(check_infra, Path(s.worktree), infra)
            build["infra"] = chk.asdict()
            if not chk.ok:
                build.update(ok=False, tail=f"{chk.summary()}\n{build.get('tail') or ''}")
        ok = build["ok"]
        detail = (build["tail"][:500] if not ok and infra and not build["infra"]["ok"] else res.summary()[:500])
        out: dict = {"build": build, "results": {"build": NodeResult(status="ok" if ok else "failed", detail=detail)}}
        if not ok:
            out.update(review_ok=False, retries=s.retries + 1)       # un build roto cuenta como una revisión fallida
        return out

    async def reviewer(s: TaskState) -> dict:
        diff, truncated = await asyncio.to_thread(diff_for_review, rt.guard, Path(s.worktree), rt.limits.policy.max_diff_chars)
        build_summary = (s.build or {}).get("tail", "") if s.build else "(sin build)"
        pol = rt.limits.policy
        ctx = await asyncio.to_thread(build_review_context, Path(s.worktree), diff, list(s.plan_files), rt.protected_read,
                                      pol.review_context_chars, pol.review_max_symbols, pol.review_max_hits)
        call = await rt.executor.run(
            "code_reviewer", task_id=s.task_id, repo_short=rt.repo_of(s.task_id),
            prompt=reviewer_prompt(s.requirement, s.plan, diff, truncated, build_summary,
                                   tests_summary(s) if s.mode in TESTED_MODES else None, ctx.text), cwd=Path(s.worktree),
            plan_files=s.plan_files)
        out: ReviewerOutput = call.output
        ok = review_passes(out, truncated, ctx.truncated)
        return {"review": {**out.model_dump(), "diff_truncated": truncated, "passes": ok, "_context": ctx.meta(), "_run": call.meta()},
                "review_ok": ok, "retries": s.retries + (0 if ok else 1)}

    def _need_verify() -> tuple[CommandRunner, CommandRunner, PortAllocator]:
        if rt.unit is None or rt.e2e is None or rt.ports is None:
            raise ConfigError("el modo verify exige runners de unit y e2e y el asignador de puertos en el AgentRuntime")
        return rt.unit, rt.e2e, rt.ports

    async def _diff_summary(s: TaskState) -> str:
        diff, truncated = await asyncio.to_thread(diff_for_review, rt.guard, Path(s.worktree), rt.limits.policy.max_diff_chars)
        return diff + ("\n(diff truncado por tamaño)" if truncated else "")

    async def verify_unit(s: TaskState) -> dict:
        unit, _, _ = _need_verify()
        agent, st = _agent(s.task_id, "unit_tester", "unit_tester")
        call = await rt.executor.run(agent, task_id=s.task_id, repo_short=rt.repo_of(s.task_id),
                                     prompt=unit_tester_prompt(s.requirement, s.plan, s.plan_files, await _diff_summary(s), st),
                                     cwd=Path(s.worktree), plan_files=s.plan_files)
        run = await unit.run(Path(s.worktree), s.task_id)               # AUTORITATIVO: lo ejecuta el orquestador, no el agente
        return {"unit_run": {**run.asdict(), "_run": call.meta()}, "results": {"unit": result_from_run(run.asdict())}}

    async def verify_e2e(s: TaskState) -> dict:
        _, e2e, ports = _need_verify()
        if not s.e2e_applicable:                                        # el análisis no lo marcó: no se lanza ningún agente
            return {"results": {"e2e": NodeResult(status="no_aplica", detail="el análisis no marcó needs_e2e")}}
        if not s.e2e_available:                                         # repo sin Playwright: tampoco se lanza el agente; verify_final no aprobará
            return {"results": {"e2e": NodeResult(status="no_ejecutado", detail="e2e requerido pero no disponible en este repo")}}
        port = ports.acquire(s.task_id)                                 # un puerto por tarea (4400-4499)
        try:
            env = {"E2E_PORT": str(port)}
            call = await rt.executor.run("e2e_tester", task_id=s.task_id, repo_short=rt.repo_of(s.task_id),
                                         prompt=e2e_tester_prompt(s.requirement, s.plan, await _diff_summary(s), port, s.plan_files),
                                         cwd=Path(s.worktree), plan_files=s.plan_files, extra_env=env)
            report = e2e.report_path(s.task_id)                         # fuera del worktree: el agente no lo alcanza
            run = await e2e.run(Path(s.worktree), s.task_id, env={**env, "PLAYWRIGHT_JSON_OUTPUT_NAME": str(report)}, report=report)
        finally:
            ports.release(s.task_id)                                    # al terminar, fallar o cancelarse
        res = result_from_run(run.asdict(), need_report=True)
        wt = Path(s.worktree)
        tracked, new = await asyncio.to_thread(changed_files, rt.guard, wt)          # qué tocó la tarea bajo e2e/, según Git (no según el agente)
        changes = classify_e2e_changes(tracked, new, lambda p: (wt / p).exists())
        return {"e2e_run": {**run.asdict(), "port": port, "changes": changes, "_run": call.meta()}, "results": {"e2e": res}}

    return {"prepare_worktree": prepare_worktree, "analista": analista, "implementer": implementer,
            "build_check": build_check, "reviewer": reviewer, "verify_unit": verify_unit, "verify_e2e": verify_e2e}
