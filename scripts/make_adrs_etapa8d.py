"""ADR 0029: final_validator determinista en REAL_AGENTS y e2e_tester exigido solo en repos con E2E (se niega si ya existe)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 29:
    raise SystemExit(f"se esperaba el ADR 0029 como siguiente, no {store.next_number():04d}")

body = (
    "## Contexto\n"
    "`verify` no podía lanzarse con `run --real` porque faltaban `e2e_tester` (Playwright aún no está mergeado) y `final_validator`. Los tres repos tienen "
    "`e2e = false`; en ellos `verify_e2e` nunca lanza al agente, así que exigirlo bloqueaba el modo sin necesidad. `final_validator` no usa modelo: en `verify` es `verify_final`.\n\n"
    "## Decisión\n"
    "`missing_agents(mode, e2e=True)`: con `e2e=False` `verify` no exige `e2e_tester`; el valor por defecto lo exige. `_validate_real_tasks` pasa el `e2e` del repo. "
    "El registro se divide en `MODEL_AGENTS` (las seis condiciones, dirigidas por el registro) y `DETERMINISTIC_AGENTS` (`final_validator`: no lanza `claude`, no cuesta, decide solo con la evidencia del orquestador, "
    "flujo completo por el grafo de producción, coherencia y nunca publica; sin contrato ni prompt) en `tests/test_deterministic_agents.py`. `REAL_AGENTS` es su unión y `make_nodes` exige ambos registrados.\n\n"
    "## Consecuencias\n"
    "`verify` es lanzable en los 3 repos (con `e2e = false`); una tarea con `needs_e2e` allí no se aprueba, por diseño. Al poner `e2e = true` en metria (8.1b) vuelve a exigirse `e2e_tester`, "
    "que debe registrarse con sus seis condiciones (8.2b) antes de `run --real`. `full` sigue sin poder ser real (falta `release_manager`)."
)
a = store.create("final_validator determinista en REAL_AGENTS y e2e_tester exigido solo en repos con E2E", body, status="accepted",
                 evidence=["docs/etapa8-verificaciones.md — retiro-de-los-worktrees-v8-e2e_tester-segun-el-repo-y-final_validator-registrado-2026-11-17",
                           "tests/test_deterministic_agents.py", "tests/test_real_agents.py"],
                 date="2026-11-17")
print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
