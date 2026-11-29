"""ADR 0030: e2e_tester habilitado y registrado; la evidencia E2E exige que la prueba NUEVA haya corrido (se niega si ya existe)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 30:
    raise SystemExit(f"se esperaba el ADR 0030 como siguiente, no {store.next_number():04d}")

body = (
    "## Contexto\n"
    "Con Playwright mergeado en metria (8.1b) faltaba habilitar y registrar `e2e_tester`. La Fase 0 de 8.2b encontró un hueco: `decide_verify` aprobaba con `exit 0` y "
    "`expected >= 1` en el reporte, y la prueba de humo preexistente ya lo cumple; una prueba nueva con nombre que `testMatch: '**/*.e2e.ts'` no ejecuta (por ejemplo `*.spec.ts`) "
    "habría «aprobado» sin correr nunca.\n\n"
    "## Decisión\n"
    "`e2e_tester` queda habilitado (`Bash(npm run test:e2e)` exacto, `Edit/Write(e2e/**)`) y registrado en `MODEL_AGENTS` tras las seis condiciones, el humo real del `E2eRunner` sin agente "
    "(worktree de metria desde `origin/dev`, 25.8 s en frío) y la aceptación del perfil con el CLI real (9 acciones denegadas, `E2E_PORT` llega a la herramienta Bash). "
    "El parser del reporte (`parse_playwright_report`) se escribió contra el JSON real de Playwright 1.65.0 (`tests/fixtures/playwright-1.65.0-report.json`): `suites[].file` es relativo a `testDir`; se normaliza "
    "a ruta relativa al worktree. La regla nueva SE SUMA a la anterior (toda la suite con `unexpected = 0`): cada `e2e/**/*.e2e.ts` nuevo o modificado, calculado desde Git por el orquestador, debe aparecer en el reporte con "
    "al menos una prueba en verde; un `*.spec.ts`/`*.test.ts` bajo `e2e/` no aprueba; borrar un e2e preexistente bloquea; modificarlo es advertencia en GATE-CIERRE y cuenta como evidencia si pasa.\n\n"
    "## Consecuencias\n"
    "`missing_agents(\"verify\")` queda vacío: `verify` es lanzable en los 3 repos. Mientras `e2e = false` una tarea con `needs_e2e` no se aprueba; poner `e2e = true` en metria es un gate aparte. "
    "Límites: el timeout por defecto de 120 s de la herramienta Bash de claude se compara con 24.5 s medidos, pero que el `claude` lanzado no lo sobrescribe es un supuesto; las suites anidadas se probaron solo con un reporte sintético "
    "(el JSON real no tiene `describe`); el gasto de la aceptación (0.1057 USD) no consta en `domain.sqlite`."
)
a = store.create("e2e_tester habilitado y registrado; la evidencia E2E exige que la prueba nueva haya corrido", body, status="accepted",
                 evidence=["docs/etapa8-verificaciones.md — 8-2b-e2e_tester-habilitado-y-registrado-2026-11-17", "tests/test_e2e_evidence.py",
                           "tests/fixtures/playwright-1.65.0-report.json", "scripts/etapa8_aceptacion_e2e.py"],
                 date="2026-11-17")
print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
