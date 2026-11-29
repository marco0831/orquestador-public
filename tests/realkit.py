"""Arnés de pruebas de los AGENTES REALES con `fake_claude`: repo Git temporal + runner falso con guion por agente + build falso.
Nada de esto llama a Claude ni gasta dinero. Usa los perfiles, modelos, límites y prompts REALES de `config/`."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from orquestador.agents.build import BuildRunner, E2eRunner, UnitRunner
from orquestador.agents.executor import AgentExecutor
from orquestador.agents.nodes import AgentRuntime
from orquestador.agents.workspace import WorkspaceService
from orquestador.config.limits import load_limits
from orquestador.config.models import load_models
from orquestador.config.runner import RateLimitPolicy
from orquestador.config.repos import validate_repos
from orquestador.config.scheduler import load_scheduler
from orquestador.db import tasks as T
from orquestador.git.repo_manager import RepoManager
from orquestador.evidence import make_evidence_builder
from orquestador.gates_api import make_gate_snapshotter
from orquestador.graph.nodes import Behavior
from orquestador.graph.production import build_production_wiring, make_initial_state
from orquestador.graph.specs import AgentSpecFactory
from orquestador.graph.wiring import MemoryWiring
from orquestador.plan_owners import owner_of
from orquestador.ports import PortAllocator
from orquestador.release_flow import attach_release
from orquestador.permissions import PermissionManager, load_permissions
from orquestador.requirements import store_requirement
from orquestador.runner.runner import ClaudeRunner
from orquestador.spend import SpendGuard
from tests.gitkit import git as _git, install_fake_node_modules, make_env
from tests.graphkit import CONFIG, kit
from tests.test_runner_fake import FAKE


def repo_cfg(e, e2e: bool = True):
    return validate_repos({
        "workspace": {"root": str(e.root), "worktrees_root": str(e.wt_root), "forbidden_git_roots": [str(e.micro)]},
        "repos": [{"name": "Repo A", "short": "repoa", "path": str(e.repo), "base_branch": "dev", "remote": "origin",
                   "forbidden_remotes": ["gitlab"], "e2e": e2e}]})


# ---- salidas válidas de cada contrato ----------------------------------------------------------------------------
def analyst_out(files=(("src/a.ts", "modify", "Añadir el estado vacío"),), **kw):
    out = {"summary": "Resumen del análisis.", "approach": ["Paso 1", "Paso 2"],
           "plan_files": [{"path": f[0], "action": f[1], "reason": f[2], "owner": f[3] if len(f) > 3 else owner_of(f[0])} for f in files],
           "risks": [{"description": "Riesgo menor", "severity": "low", "mitigation": "Probar a mano"}],
           "open_questions": [], "out_of_scope": ["Refactor"], "needs_e2e": False, "needs_api": False,
           "estimated_effort": "small"}
    out.update(kw)
    return out


def explorer_out(files=(("src/a.ts", "Vista afectada", ()),), **kw):
    out = {"files": [{"path": f[0], "why": f[1], "ranges": [{"start": a, "end": b} for a, b in f[2]]} for f in files],
           "symbols": ["AComponent"], "open_questions": [], "notes": ""}
    out.update(kw)
    return out


def ux_out(**kw):
    out = {"verdict": "ok_with_notes", "findings": [{"severity": "minor", "area": "copy", "description": "Copy consistente.",
                                                     "file": "src/a.ts", "recommendation": "Mantener"}], "notes": ""}
    out.update(kw)
    return out


def impl_out(**kw):
    out = {"summary": "Cambio hecho.", "files_touched": ["src/a.ts"], "build_run": True, "build_summary": "OK",
           "deviations_from_plan": [], "notes_for_reviewer": ""}
    out.update(kw)
    return out


def review_out(verdict="approve", findings=(), **kw):
    out = {"verdict": verdict, "findings": list(findings), "rules_checked": ["AGENTS.md"], "summary": "Revisado."}
    out.update(kw)
    return out


def finding(severity="major", **kw):
    f = {"severity": severity, "file": "src/a.ts", "line": 1, "rule": "AGENTS.md", "description": "Observación.",
         "suggestion": "Corregir."}
    f.update(kw)
    return f


def unit_out(**kw):
    out = {"summary": "Specs añadidos.", "specs_added": ["src/a.spec.ts"], "tests_run": True, "run_summary": "todo en verde según yo",
           "notes": ""}
    out.update(kw)
    return out


def e2e_out(**kw):
    out = {"summary": "Prueba e2e añadida.", "e2e_files_added": ["e2e/a.e2e.ts"], "tests_run": True,
           "run_summary": "todo en verde según yo", "notes": ""}
    out.update(kw)
    return out


def valid_outputs():
    """Una salida válida por cada agente real."""
    return {"explorador": explorer_out(), "analista": analyst_out(), "ux_validator": ux_out(), "frontend_implementer": impl_out(),
            "code_reviewer": review_out(), "unit_tester": unit_out(), "e2e_tester": e2e_out(),
            # Etapa 12 F3d: mismos contratos que sus pares de front
            "backend_implementer": impl_out(files_touched=["src/main/java/A.java"]),
            "backend_unit_tester": unit_out(specs_added=["src/test/java/ATest.java"]),
            "devops": impl_out(files_touched=["Dockerfile"])}                                  # Etapa 12 F4


def e2e_argv(*, exit_code: int = 0, stats: dict | None = None, report: bool = True, ports_log: str | None = None,
             only: list[str] | None = None, failing: list[str] | None = None) -> list[str]:
    """Comando falso de `npm run test:e2e`: deja el reporte JSON de Playwright donde lo pide PLAYWRIGHT_JSON_OUTPUT_NAME (con la forma real de
    1.65.0: `config.rootDir` = `<worktree>/e2e`, `suites[].file` relativo a él) y anota el E2E_PORT que recibió (para comprobar el puerto
    por tarea). Como Playwright con `testMatch: '**/*.e2e.ts'`, «ejecuta» TODO `e2e/**/*.e2e.ts` del directorio de trabajo (o solo `only`,
    nombres relativos a e2e/); los de `failing` salen fallidos. `stats` fija los totales de la suite."""
    stats = {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0} if stats is None else stats
    code = ("import json, os, pathlib, sys\n"
            f"log = {ports_log!r}\n"
            "if log: open(log, 'a').write(os.environ.get('E2E_PORT', '?') + '\\n')\n"
            f"rep = {report!r}\n"
            "out = os.environ.get('PLAYWRIGHT_JSON_OUTPUT_NAME')\n"
            f"only, failing = {only!r}, {failing!r} or []\n"
            "root = pathlib.Path.cwd() / 'e2e'\n"
            "names = sorted(p.relative_to(root).as_posix() for p in root.rglob('*.e2e.ts')) if root.is_dir() else []\n"
            "names = [n for n in names if only is None or n in only]\n"
            "suites = [{'title': n, 'file': n, 'specs': [{'file': n, 'tests': [{'status': 'unexpected' if n in failing else 'expected'}]}]} for n in names]\n"
            f"if rep and out: open(out, 'w').write(json.dumps({{'config': {{'rootDir': root.as_posix()}}, 'stats': {stats!r}, 'suites': suites}}))\n"
            "print('e2e fake: puerto', os.environ.get('E2E_PORT'))\n"
            f"sys.exit({exit_code})")
    return [sys.executable, "-c", code]


def unit_argv(*, exit_code: int = 0, exit_later: int | None = None, counts: tuple[int, int] | None = None,
              counter: str | None = None) -> list[str]:
    """Comando falso de `npm test`. La PRIMERA llamada es el baseline sobre origin/dev (modo verify) y las siguientes la ejecución tras
    los cambios: `exit_later` fija el exit de las siguientes y `counts=(antes, ahora)` imprime el resumen de vitest de cada una
    (ambos necesitan un archivo `counter`)."""
    if counter is None:
        return [sys.executable, "-c", f"import sys; print('unit fake'); sys.exit({exit_code})"]
    code = ("import pathlib, sys\n"
            f"p = pathlib.Path({counter!r}); n = int(p.read_text()) if p.exists() else 0; p.write_text(str(n + 1))\n"
            f"counts = {counts!r}\n"
            "if counts:\n"
            "    k = counts[0 if n == 0 else 1]\n"
            "    print(' Tests  %d passed (%d)' % (k, k))\n"
            "else:\n"
            "    print('unit fake')\n"
            f"later = {exit_later!r}\n"
            f"sys.exit({exit_code} if (n == 0 or later is None) else later)")
    return [sys.executable, "-c", code]


class FakeEnvRunner(ClaudeRunner):
    """El runner real, pero el `claude` falso recibe su guion por entorno (el runner solo pasa una lista blanca)."""
    fake_env: dict[str, str] = {}

    async def run(self, spec, attempt: int = 1):
        return await super().run(spec.model_copy(update={"extra_env": {**spec.extra_env, **self.fake_env}}), attempt)


FAIL_ONCE = ("import sys, pathlib; p = pathlib.Path(sys.argv[1]); n = int(p.read_text()) if p.exists() else 0; "
             "p.write_text(str(n + 1)); print('build ' + ('FALLA' if n == 0 else 'OK')); sys.exit(1 if n == 0 else 0)")


@asynccontextmanager
async def real_kit(script: dict, *, build_argv: list[str] | None = None, tasks: list[dict] | None = None,
                   limit: int | None = None, rate_limit: RateLimitPolicy | None = None, spend: dict | None = None,
                   fake_env: dict | None = None, claude_delay_s: float | None = None, barrier: int | None = None, unit_cmd: list[str] | None = None,
                   e2e_cmd: list[str] | None = None, port_free=None, repo_e2e: bool = True, e2e_tester_enabled: bool = True, e2e_baseline: bool = False):
    """Grafo de PRODUCCIÓN con agentes reales sobre `fake_claude`. `tasks`: [{id, mode, max_usd, requirement}]."""
    e = make_env()
    install_fake_node_modules(e.repo)
    if e2e_baseline:                                   # una prueba e2e PREEXISTENTE y rastreada en origin/dev (como assigned-tests-empty.e2e.ts en metria)
        (e.repo / "e2e").mkdir()
        (e.repo / "e2e" / "smoke.e2e.ts").write_text("// prueba de humo preexistente\n", encoding="utf-8")
        _git(e.repo, "add", "-A")
        _git(e.repo, "commit", "-m", "e2e base")
        _git(e.repo, "push", "origin", "dev")
    tmp = tempfile.TemporaryDirectory()
    home = Path(tmp.name) / "home"
    home.mkdir()
    script_path = Path(tmp.name) / "script.json"
    script_path.write_text(json.dumps(script), encoding="utf-8")
    dumps = Path(tmp.name) / "dumps"
    holder: dict = {}
    models = load_models(CONFIG / "models.toml")
    perms = load_permissions(CONFIG / "permissions.toml", models)
    # e2e_tester está habilitado en config/ desde 8.2b. `e2e_tester_enabled=False` lo deshabilita solo en memoria: así se prueba que un repo
    # SIN E2E no lo necesita (no se lanza nunca).
    if not e2e_tester_enabled:
        perms = perms.model_copy(update={"agents": {**perms.agents, "e2e_tester": perms.agents["e2e_tester"].model_copy(update={"enabled": False})}})
    limits = load_limits(CONFIG / "limits.toml")
    sched_cfg = load_scheduler(CONFIG / "scheduler.toml")
    if spend:
        sched_cfg = sched_cfg.model_copy(update={"spend": sched_cfg.spend.model_copy(update=spend)})
    sleeps: list[float] = []
    # El ejecutor paralelo (scripts/run_tests.py) da a cada proceso su PROPIO rango de puertos (ORQ_TEST_PORT_BASE); sin él, el de la config real.
    ports_base = int(os.environ.get("ORQ_TEST_PORT_BASE", sched_cfg.ports.base))

    async def fake_sleep(s: float) -> None:           # las esperas por límite de tasa se registran, no se duermen
        sleeps.append(s)
    rm = RepoManager(repo_cfg(e), sandbox_root=Path(tmp.name) / "sandbox")        # el árbol hipotético del release_hash usa el sandbox (9.5)
    pm = PermissionManager(perms, repo_cfg(e))

    def factory(conn):
        guard = SpendGuard(conn, sched_cfg.spend)
        runner = FakeEnvRunner(conn, Path(tmp.name) / "logs", sys.executable, (FAKE,), guard=guard, sleep=fake_sleep,
                               rate_limit=rate_limit or RateLimitPolicy(max_attempts=3, initial_wait_s=5.0, factor=2.0, max_wait_s=60.0))
        runner.fake_env = {"FAKE_SCRIPT": str(script_path), "FAKE_DUMP_DIR": str(dumps), **(fake_env or {}),
                           **({"FAKE_DELAY_S": str(claude_delay_s)} if claude_delay_s else {}),
                           **({"FAKE_BARRIER_DIR": str(Path(tmp.name) / "barrier"), "FAKE_BARRIER_N": str(barrier)} if barrier else {})}
        memory = MemoryWiring(conn, lambda short: rm.repo(short).path, rm.guard)
        executor = AgentExecutor(runner, AgentSpecFactory(pm, models, memory), limits, CONFIG / "prompts", conn)
        rt = AgentRuntime(executor, WorkspaceService(rm, conn),
                          BuildRunner(Path(tmp.name) / "logs", 60.0, build_argv or [sys.executable, "-c", "print('build OK')"]),
                          rm.guard, conn, list(perms.policy.protected_write_paths), limits,
                          unit=UnitRunner(Path(tmp.name) / "logs", 60.0, unit_cmd or unit_argv()),
                          e2e=E2eRunner(Path(tmp.name) / "logs", 60.0, e2e_cmd or e2e_argv()),
                          ports=PortAllocator(ports_base, sched_cfg.ports.count, **({"is_free": port_free} if port_free else {})),
                          protected_read=list(perms.policy.protected_read_paths))
        holder.update(runner=runner, guard=guard, rt=rt, executor=executor, memory=memory)
        wiring = attach_release(build_production_wiring(conn, rm, sched_cfg).with_parts(agents=rt), conn, rm)      # como `build_production`: release_flow + verificador del hash
        holder["wiring"] = wiring
        return wiring

    published: list[list[str]] = []
    real_run, real_out = rm.guard.run, rm.guard.out

    def spy_run(argv, cwd, *a, **kw):
        published.append(list(argv))
        return real_run(argv, cwd, *a, **kw)

    def spy_out(argv, cwd, *a, **kw):
        published.append(list(argv))
        return real_out(argv, cwd, *a, **kw)

    rm.guard.run, rm.guard.out = spy_run, spy_out
    try:
        with mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": str(home)}):
            async with kit(Behavior(), wiring_factory=factory, limit=limit,
                           sched_kw=lambda conn: dict(locks=holder["wiring"].locks, preflight=rm.readiness,
                                                      initial_state=make_initial_state(conn, repo_cfg(e, repo_e2e)),
                                                      gate_snapshotter=release_snapshotter(conn, holder["wiring"], rm, Path(tmp.name) / "gatelogs"))) as k:
                flow = holder["wiring"].release_flow
                k.release_tools = (make_evidence_builder(k.conn, rm.guard, flow.draft_for_gate), flow.draft_for_gate)      # lo que usa `approve_pending` en GATE-RELEASE
                for t in tasks or []:
                    sha = store_requirement(t["id"], t.get("requirement", "Requerimiento de prueba."))
                    T.create_task(k.conn, t["id"], "repoa", t.get("title", t["id"]), mode=t.get("mode", "experiment"),
                                  max_usd=t.get("max_usd", 2.0), requirement_sha256=sha, priority=t.get("priority", 0))
                yield SimpleNamespace(k=k, e=e, rm=rm, flow=flow, pm=pm, models=models, perms=perms, limits=limits, cfg=sched_cfg,
                                      home=home, dumps=dumps, git_commands=published, script_path=script_path, sleeps=sleeps,
                                      tmp=Path(tmp.name), ports_base=ports_base, **holder)
    finally:
        rm.guard.run, rm.guard.out = real_run, real_out
        e.tmp.cleanup()
        tmp.cleanup()


def cierre_fingerprint_hook(conn, rm):
    """10a.3: solo fija la huella de GATE-CIERRE al abrir el gate (como `run --real`), con la función real sobre el worktree real."""
    from orquestador import gate_fingerprint
    fingerprint = gate_fingerprint.fingerprint_fn(conn, rm)

    def hook(task_id, gate_id, gate, vals):
        if gate == "GATE-CIERRE":
            gate_fingerprint.record(conn, gate_id, fingerprint(task_id, vals))
    return hook


def release_snapshotter(conn, wiring, rm, logs_dir):
    """Como en producción (`run --real`), pero SOLO para GATE-RELEASE (el snapshot de los demás gates no es lo que prueban estos flujos y cuesta git)."""
    from orquestador import gate_fingerprint
    hook = make_gate_snapshotter(conn, logs_dir, make_evidence_builder(conn, rm.guard, wiring.release_flow.draft_for_gate))
    fingerprint = gate_fingerprint.fingerprint_fn(conn, rm)

    def only_release(task_id, gate_id, gate, vals):
        if gate == "GATE-CIERRE":                 # 10a.3: la huella de GATE-CIERRE se fija al abrir, como en `run --real`
            gate_fingerprint.record(conn, gate_id, fingerprint(task_id, vals))
            return None
        return hook(task_id, gate_id, gate, vals) if gate == "GATE-RELEASE" else None
    return only_release


def dump_of(r, agent: str, n: int = 1) -> dict:
    return json.loads((r.dumps / f"{agent}-{n}.json").read_text(encoding="utf-8"))


def calls(r, agent: str) -> int:
    return len(list(r.dumps.glob(f"{agent}-*.json"))) if r.dumps.exists() else 0


def argv_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]
