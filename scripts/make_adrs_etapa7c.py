"""ADR 0019-0021 del punto 4 de la Fase B de la Etapa 7 (se niega si ya existen). Cada ADR enlaza su evidencia en docs/."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 19:
    raise SystemExit(f"se esperaba el ADR 0019 como siguiente, no {store.next_number():04d}")

D = "2026-11-16"
E = "docs/etapa7-verificaciones.md"
ADRS = [
    ("Modos de tarea y GATE-CIERRE: GATE-RELEASE queda reservado para publicar", D,
     [f"{E} — 43-modos-de-tarea-y-grafo", "docs/adr/0005-los-gates-se-imponen-en-codigo-en-tres-capas.md"],
     "Las dos tareas de prueba de la Fase B (un análisis y un cambio mínimo en una rama que no se publica) no encajan en el DAG completo. Reutilizar GATE-RELEASE para cerrar un experimento mezclaría «dar por buena una revisión» con «publicar», y un día podría empujar una rama sin querer.",
     "Cada tarea tiene un modo (`analysis`, `experiment`, `full`) guardado en la base (esquema v5) con su tope de gasto y el hash de su requerimiento. `analysis` termina en GATE-PLAN (aprobar = aceptar el análisis); `experiment` implementa, el orquestador ejecuta el build, un revisor independiente revisa y se cierra con un gate NUEVO, GATE-CIERRE, con su misma verificación cruzada contra la base; `full` conserva el DAG completo hasta GATE-RELEASE. GATE-RELEASE queda reservado para publicar (Etapa 9): las funciones de ruteo son puras y se prueba exhaustivamente (8 640 combinaciones de estado) y en el flujo real (sin gates de release, sin nodos del modo completo y sin ningún comando de Git que publique) que ninguna ruta de `analysis` ni de `experiment` lo alcanza.",
     "Hay un gate más que la persona debe conocer. El modo `full` sigue sin poder ser real mientras `unit_tester`, `final_validator` y `release_manager` no estén registrados; y `final_validator` trata un `unit` no ejecutado como no aprobado."),
    ("Contratos de salida estructurada de los agentes, validados y contrastados con evidencia del orquestador", D,
     [f"{E} — 41-sonda-de---json-schema-autorizada-haikulow-por-el-runner-con-spendguard", f"{E} — 44-agentes-reales-contratos-y-perfiles"],
     "Un agente puede afirmar que cumplió el plan, que el build pasó o que el cambio es seguro. Esas afirmaciones no son evidencia. Además, el texto libre no se puede validar ni mostrar de forma estable en un gate.",
     "Cada agente real devuelve un objeto con contrato pydantic (`extra=\"forbid\"`), pedido con `--json-schema` y leído de `structured_output` (verificado con una sonda de haiku; `result_text` como JSON es el respaldo). Una salida inválida se reintenta una vez con el motivo y, si persiste, falla la tarea sin mutar el estado. Lo que el agente afirma se contrasta con evidencia propia del orquestador: `plan_files` contra el repo (existencia, rutas protegidas, máximo 10), cambios contra git (capa 3), el build lo ejecuta el orquestador y el diff lo calcula el orquestador; el revisor no aprueba con hallazgos blocker o major ni con un diff truncado. Los prompts de rol y los límites por run viven en `config/prompts/*.md` y `config/limits.toml`, bajo la integridad de Git. `gate show` muestra esa evidencia, rotulando aparte lo que dijo cada agente.",
     "El esquema que recibe el modelo no lleva límites (la sonda solo probó el subconjunto simple); los límites los impone pydantic. Cada reintento por contrato es un run cobrado."),
    ("Registro REAL_AGENTS y `run --real` con cuatro condiciones", D,
     [f"{E} — 46-registro-real_agents-y-run---real", f"{E} — 47-las-seis-pruebas-del-registro-teststest_real_agentspy-dirigidas-por-sortedreal_agents"],
     "Pasar de nodos stub a agentes reales gasta dinero y escribe en worktrees. Una constante booleana (`REAL_NODES_ENABLED`) no dice qué agentes están listos ni impide mezclar reales con stubs, y un comando que gasta no debe poder lanzarse por accidente ni por un tercero.",
     "`graph/registry.py` lista los agentes reales y qué agentes exige cada modo; un agente entra solo con seis pruebas (perfil exacto en la línea de comandos real, contrato, costo y tope que bloquea antes de lanzar, flujo completo con `fake_claude` por el grafo de producción, coherencia con permisos, límites, prompts y modos, y modo experiment sin publicación), dirigidas por el propio registro. El grafo no se construye si un agente que usa no está registrado. `run --real` exige las cuatro condiciones: la bandera, `--tasks` explícito (solo esas tareas se tocan), `--max-usd` y teclear ese tope en una consola real tras ver el resumen; antes valida las tareas y el `ClaudeRunner` solo se crea después de la confirmación. Hay tres topes (por tarea, por ejecución y diario), todos verificados antes de lanzar.",
     "`unit_tester`, `e2e_tester`, `api_tester`, `final_validator` y `release_manager` quedan fuera del registro. La confirmación tecleada protege contra lanzamientos accidentales, no contra quien tenga acceso a tu consola."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
