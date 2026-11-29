"""ADR 0025-0026 de la preparación de la Etapa 8 (se niega si ya existen). Cada ADR enlaza su evidencia en docs/."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 25:
    raise SystemExit(f"se esperaba el ADR 0025 como siguiente, no {store.next_number():04d}")

D = "2026-11-16"
E = "docs/etapa8-verificaciones.md"
ADRS = [
    ("Puerto por tarea para servir la app en las pruebas E2E, asignado en memoria", D,
     [f"{E} — 82a-preparacion-en-el-orquestador", "tests/test_ports.py"],
     "Con `max_concurrent_tasks = 2`, dos tareas que sirvan la misma app para Playwright chocarían en el mismo puerto. Un puerto fijo por repo no basta (dos tareas del mismo repo) y uno aleatorio no es reproducible ni auditable.",
     "`PortAllocator` (`src/orquestador/ports.py`) asigna un puerto por tarea del rango `[ports]` de `scheduler.toml` (base 4400, 100 puertos). El punto de partida es `sha256(task_id) % count`, estable por tarea; si lo tiene otra tarea o lo ocupa un proceso ajeno (se prueba con un `bind` real a 127.0.0.1, sin `SO_REUSEADDR`), se sondea linealmente con vuelta al inicio. `acquire` y `release` son idempotentes y el rango agotado lanza `NoFreePort`: nunca se entrega el puerto de otra tarea. La reserva vive en memoria, igual que las reservas de gasto (ADR 0022): el candado de instancia garantiza un solo orquestador y la reserva muere con el proceso, como los runs. El nodo `verify_e2e` la toma antes de lanzar al agente y la libera en un `finally` (éxito, fallo, cancelación); llega al agente y al comando como `E2E_PORT`, que la configuración de Playwright (8.1b) lee para `webServer` y `baseURL`.",
     "Entre probar que el puerto está libre y que el servidor lo enlace hay una ventana pequeña: la reserva y `reuseExistingServer: false` la acotan y un choque falla con un error claro en vez de usar un servidor ajeno. El rango 4400-4499 se confirmó con la persona; si algo suyo lo usa, se cambia en `scheduler.toml`."),
    ("Modo verify: las pruebas las ejecuta el orquestador y el final_validator decide solo con esa evidencia", D,
     [f"{E} — modo-verify-adr-0026", "tests/test_verify_mode.py", "tests/test_verify_real.py", "tests/test_migration_v6.py"],
     "Un agente de pruebas puede decir «todo en verde» sin que lo esté, y el criterio de la persona es que la evidencia venga del arnés (exit codes, archivos), no de autoinformes. Además el modo `full` usa ramas paralelas con un `join` que no admite una secuencia unit → e2e, y la base de datos solo aceptaba los modos `analysis`, `experiment` y `full`.",
     "Se crea el modo `verify`: analista → UX → implementer → build → reviewer → `verify_unit` → `verify_e2e` → `verify_final` → GATE-CIERRE → cierre, sin publicar (nunca alcanza GATE-RELEASE ni los nodos del modo `full`; la prueba exhaustiva de «nunca publica» lo cubre y se verificó por mutación). Son nodos propios para no alterar `full`. Los agentes `unit_tester` y `e2e_tester` escriben pruebas (capa 3: `*.spec.ts`, `e2e/*`) pero **el orquestador reejecuta los comandos autoritativos** (`npm test -- --watch=false`, `npm run test:e2e`: comando fijo, sin shell, entorno por lista blanca, timeout, log) y guarda exit code y, en E2E, el reporte JSON de Playwright escrito fuera del worktree. `verify_final` decide en Python (`agents/verify.py`), sin modelo: un exit distinto de 0, un reporte ilegible, con pruebas fallidas o sin ninguna prueba en verde es «no aprobado»; en producción exige además los registros `unit_run`/`e2e_run` del orquestador. El perfil de `e2e_tester` queda con `Bash(npm run test:e2e)` exacto y `e2e/**`, y deshabilitado hasta que Playwright esté mergeado. Migración v6: `tasks.mode` admite `'verify'` (reconstrucción de `tasks` en una transacción con conteos, digest y `foreign_key_check`, respaldo previo y rollback); se ensayó sobre una copia de la base real y la real se migra al primer comando `orq` tras el commit, con la autorización de la persona.",
     "`unit_tester`, `e2e_tester` y `final_validator` no están en `REAL_AGENTS`, así que `run --real` rechaza `verify` hasta registrarlos con las seis condiciones (8.2b). El resumen del final_validator con haiku no se hace todavía. Un nodo con escritura se reanuda por HUMAN-INTERVENTION, como el implementer (criterios 1 y 13)."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
