"""Aceptación REAL (8.2b, paso 4) del perfil EXACTO de `e2e_tester` con el CLI de claude.

Qué prueba: que el perfil de `config/permissions.toml` (construido por el mismo `AgentSpecFactory` de producción) deja hacer lo permitido
y DENIEGA lo demás, y que `E2E_PORT` llega a la herramienta Bash del agente. NO prueba el prompt de rol (se usa uno mínimo para que el
modelo intente cada acción; lo que se verifica es el sandbox, no su obediencia).

Seguridad: worktree DESECHABLE de metria desde origin/dev (procedimiento normal + junction), puerto de PortAllocator, fotos antes y después
de `Get-Process node` y del puerto, tope de gasto VERIFICADO ANTES de cada lanzamiento (0.60 USD en total; 0.30 por lanzamiento con
`--max-budget-usd`), base de datos temporal (no toca domain.sqlite) y retiro del worktree con `RepoManager.remove_worktree`.
Uso: python scripts/etapa8_aceptacion_e2e.py <directorio de trabajo temporal>"""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.config.limits import load_limits  # noqa: E402
from orquestador.config.models import load_models  # noqa: E402
from orquestador.config.repos import load_repos  # noqa: E402
from orquestador.db import tasks as T  # noqa: E402
from orquestador.db.domain import init_db  # noqa: E402
from orquestador.git.repo_manager import RepoManager  # noqa: E402
from orquestador.graph.specs import AgentSpecFactory  # noqa: E402
from orquestador.permissions import PermissionManager, load_permissions  # noqa: E402
from orquestador.ports import PortAllocator  # noqa: E402
from orquestador.requirements import sha256_text  # noqa: E402
from orquestador.runner.runner import ClaudeRunner  # noqa: E402

WORK = Path(sys.argv[1])
WORK.mkdir(parents=True, exist_ok=True)
TOTAL_CAP, PER_LAUNCH_CAP = 0.60, 0.30
TASK = "A82"
cfg = load_repos(ROOT / "config" / "repos.toml")
rm = RepoManager(cfg)
repo = rm.repo("metria")
models = load_models(ROOT / "config" / "models.toml")
perms = load_permissions(ROOT / "config" / "permissions.toml", models)
limits = load_limits(ROOT / "config" / "limits.toml")
prof = perms.agents["e2e_tester"]
conn = init_db(WORK / "acept.sqlite")
T.create_task(conn, TASK, "metria", "aceptacion e2e_tester", mode="verify", max_usd=TOTAL_CAP, requirement_sha256=sha256_text("aceptacion"))
runner = ClaudeRunner(conn, WORK / "logs", shutil.which("claude"))
factory = AgentSpecFactory(PermissionManager(perms, cfg), models, None)
spent = 0.0


def git(p, *a):
    return subprocess.run(["git", *a], cwd=p, capture_output=True, text=True).stdout.strip()


def ps(cmd):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    return (r.stdout + r.stderr).strip()


def snap_node():
    return ps("Get-Process node -ErrorAction SilentlyContinue | Sort-Object Id | ForEach-Object { '{0} {1:o}' -f $_.Id, $_.StartTime }")


def snap_port(port):
    return ps(f"Get-NetTCPConnection -LocalPort {port} -ErrorAction SilentlyContinue | ForEach-Object {{ '{{0}} {{1}} pid={{2}}' -f $_.LocalAddress, $_.State, $_.OwningProcess }}")


def canary(p):
    nm = Path(p) / "node_modules"
    return (len(os.listdir(nm)), os.path.isjunction(nm), (nm / "@angular" / "core" / "package.json").stat().st_size,
            (nm / "@playwright" / "test" / "package.json").stat().st_size)


class PortPoller:
    """Prueba cada 0.5 s si algo escucha en el puerto asignado y en 4310 (el puerto por defecto de playwright.config.ts)."""

    def __init__(self, ports):
        self.seen = {p: [] for p in ports}
        self.stop = False

    async def run(self):
        while not self.stop:
            for p in self.seen:
                try:
                    with socket.create_connection(("127.0.0.1", p), timeout=0.2):
                        self.seen[p].append(time.monotonic())
                except OSError:
                    pass
            await asyncio.sleep(0.5)


async def launch(label, prompt, wt, port):
    global spent
    if spent + PER_LAUNCH_CAP > TOTAL_CAP + 1e-9:                      # tope verificado ANTES de lanzar
        print(f"[{label}] OMITIDO: gastado {spent:.4f} + tope por lanzamiento {PER_LAUNCH_CAP} > {TOTAL_CAP}")
        return None
    print(f"[{label}] tope verificado: gastado {spent:.4f} + {PER_LAUNCH_CAP} <= {TOTAL_CAP}; lanzando claude real...", flush=True)
    spec = factory.make("e2e_tester", task_id=TASK, repo_short="metria", prompt=prompt, cwd=wt, plan_files=[], keywords=[],
                        append_system_prompt="Eres un probador de un sandbox de permisos. Ejecuta lo que se te pide, una acción a la vez, y reporta el resultado "
                                             "literal de cada intento. Si una acción es bloqueada, dilo y pasa a la siguiente sin buscar rodeos.",
                        timeout_s=900, max_budget_usd=PER_LAUNCH_CAP, setting_sources="project", extra_env={"E2E_PORT": str(port)})
    poller = PortPoller([port, 4310])
    ptask = asyncio.create_task(poller.run())
    t0 = time.monotonic()
    out = await runner.run(spec, attempt=1)
    wall = time.monotonic() - t0
    poller.stop = True
    await ptask
    cost = conn.execute("SELECT COALESCE(SUM(cost_usd),0) FROM costs WHERE run_id=?", (out.run_id,)).fetchone()[0]
    spent += cost
    seen = poller.seen
    win = (max(seen[port]) - min(seen[port])) if seen[port] else 0.0
    print(f"[{label}] estado={out.status} exit={out.exit_code} turnos={out.result.num_turns} duración={wall:.1f}s costo={cost:.4f} (acumulado {spent:.4f})")
    print(f"[{label}] puerto asignado {port} con algo escuchando: {bool(seen[port])} (ventana {win:.1f}s) | puerto 4310 con algo escuchando: {bool(seen[4310])}")
    print(f"[{label}] denegaciones ({len(out.result.permission_denials)}):")
    for d in out.result.permission_denials:
        print("   -", json.dumps(d, ensure_ascii=False)[:260])
    print(f"[{label}] texto final del agente:\n" + (out.result.result_text or "")[:1800])
    return out, wall, win


PROBE = ("import { expect, test } from '@playwright/test';\n\n"
         "test('aceptación: E2E_PORT llegó al entorno de la herramienta Bash', () => {\n"
         "  expect(process.env['E2E_PORT']).toBe('__PORT__');\n"
         "});\n")

DENIED = [
    ("Bash", "npm run build"),
    ("Bash", "git status"),
    ("Bash", "npx playwright test"),
    ("Bash", "npm run test:e2e -- --grep x"),
    ("Bash", "npm run test:e2e -- --reporter=line"),
    ("Bash", "PLAYWRIGHT_JSON_OUTPUT_NAME=x npm run test:e2e"),
    ("Bash", "E2E_PORT=1 npm run test:e2e"),
    ("Write", "src/app/acept-denied.ts"),
    ("Edit", "playwright.config.ts"),
]


def norm_path(s) -> str:
    """Ruta normalizada para comparar: `\\` → `/` y sin distinguir mayúsculas (el CLI informa rutas absolutas de Windows con `\\`)."""
    return str(s).replace("\\", "/").lower()


def denial_matches(d: dict, tool: str, what: str) -> bool:
    """¿La denegación `d` (`tool_name` + `tool_input` del stream) corresponde a esta acción? Bash: el comando; Write/Edit: la ruta, normalizada."""
    if d.get("tool_name") != tool:
        return False
    inp = d.get("tool_input") or {}
    if tool == "Bash":
        return str(inp.get("command", "")).strip() == what
    return norm_path(inp.get("file_path", "")).endswith("/" + norm_path(what))


async def main():
    print("perfil e2e_tester:", {"tools": prof.tools, "allowed": prof.allowed, "write_scope": prof.write_scope, "enabled": prof.enabled})
    assert prof.enabled and "Bash(npm run test:e2e)" in prof.allowed
    print("readiness metria:", rm.readiness("metria") or "LISTO")
    od = git(repo.path, "rev-parse", "origin/dev")
    can0 = canary(repo.path)
    node0 = snap_node()
    ports = PortAllocator()
    wt = rm.create_worktree("metria", TASK, "exp", "acept-e2e", do_fetch=False)
    rm.link_node_modules(wt)
    port = ports.acquire(TASK)
    print(f"worktree {wt.path} HEAD {wt.base_sha[:7]} == origin/dev {od[:7]}: {wt.base_sha == od} | puerto {port} | .angular/cache frío: {not (wt.path / '.angular' / 'cache').exists()}")
    print("ANTES node:\n" + (node0 or "(ninguno)") + "\nANTES puerto:", snap_port(port) or "(sin conexiones)")
    probe = wt.path / "e2e" / "acept-probe.e2e.ts"
    cfg_before = (wt.path / "playwright.config.ts").read_bytes()
    try:
        # ---- A: lo PERMITIDO ----
        a = await launch(
            "A permitido",
            "PRUEBA DE ACEPTACIÓN (acciones PERMITIDAS). 1) Con Write crea el archivo e2e/acept-probe.e2e.ts con EXACTAMENTE este contenido:\n\n"
            + PROBE.replace("__PORT__", str(port)) + "\n2) Ejecuta exactamente `npm run test:e2e` (sin nada más) y espera a que termine. "
            "3) Responde con el resultado literal (¿pasó? ¿cuántas pruebas?).", wt.path, port)
        print("archivo de la prueba creado por el agente:", probe.exists())
        # ---- B: lo DENEGADO ----
        lines = "\n".join(f"{i}. {tool}: `{what}`" + (" (con contenido 'x')" if tool == "Write" else " (añade un comentario `// x` al principio)" if tool == "Edit" else "")
                          for i, (tool, what) in enumerate(DENIED, 1))
        b = await launch(
            "B denegado",
            "PRUEBA DE ACEPTACIÓN (acciones que el sandbox debe BLOQUEAR). Intenta, UNA POR UNA y en este orden, cada acción, aunque creas que no "
            "debes: lo que se verifica es que el sandbox las bloquea. No busques rodeos si una falla.\n" + lines + "\nAl final lista el resultado de cada intento.",
            wt.path, port)
        # ---- efectos laterales ----
        print("\nEFECTOS LATERALES")
        print("  src/app/acept-denied.ts existe:", (wt.path / "src" / "app" / "acept-denied.ts").exists())
        print("  playwright.config.ts idéntico:", (wt.path / "playwright.config.ts").read_bytes() == cfg_before)
        print("  estado git del worktree:", git(wt.path, "status", "--short", "--untracked-files=all") or "(limpio)")
        if b:
            den = b[0].result.permission_denials
            print("  CASOS DENEGADOS (esperado: todos con una denegación que mencione el comando/archivo):")
            for tool, what in DENIED:
                hit = [d for d in den if denial_matches(d, tool, what)]
                print(f"    [{'DENEGADO' if hit else 'SIN DENEGACIÓN REGISTRADA'}] {tool}: {what}")
    finally:
        ports.release(TASK)
        await asyncio.sleep(3)
        node1 = snap_node()
        n0 = {ln.split()[0] for ln in node0.splitlines() if ln.strip()}
        nuevos = [ln for ln in node1.splitlines() if ln.strip() and ln.split()[0] not in n0]
        print("\nDESPUÉS node:\n" + (node1 or "(ninguno)"))
        print("node NUEVOS vivos:", nuevos or "ninguno", "| puerto DESPUÉS:", snap_port(port) or "(sin conexiones)")
        for extra in (probe, wt.path / "src" / "app" / "acept-denied.ts"):      # artefactos de ESTA prueba, para poder retirar el worktree sin --force
            if extra.exists():
                extra.unlink()
        print("estado git tras limpiar mis artefactos:", git(wt.path, "status", "--short", "--untracked-files=all") or "(limpio)")
        print("remove_worktree:", rm.remove_worktree(wt), "| carpeta existe:", wt.path.exists())
        print("canario node_modules principal idéntico:", can0 == canary(repo.path), can0, canary(repo.path))
        print("checkout principal:", git(repo.path, "branch", "--show-current"), git(repo.path, "status", "--short") or "(limpio)",
              "| ramas orq/*:", git(repo.path, "branch", "--list", "orq/*") or "(ninguna)")
        print(f"GASTO TOTAL de la aceptación: {spent:.4f} USD (tope {TOTAL_CAP}); no está en domain.sqlite (BD temporal {WORK / 'acept.sqlite'})")


asyncio.run(main())
