"""Genera los ADR retroactivos del orquestador en docs/adr/ (una sola vez; se niega si ya hay ADR).
Cada ADR enlaza su evidencia en docs/ (experimentos S-n). Fecha = día en que se tomó/verificó la decisión."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.list():
    raise SystemExit("docs/adr ya tiene ADR; este script solo crea los retroactivos iniciales")

D14, D15 = "2026-11-14", "2026-11-15"
ADRS = [
    ("LangGraph orquesta y los nodos llaman a `claude -p` como subprocess", D14,
     ["docs/s8-versiones.md", "docs/etapa4-verificaciones.md — S9-y-S7"],
     "El orquestador debe automatizar el ciclo de desarrollo con persistencia, ramas paralelas, ciclos de corrección e interrupciones humanas, sobre una cuenta Team con OAuth (sin API key).",
     "LangGraph (`StateGraph` con estado Pydantic, `thread_id` = ID de la tarea, `interrupt()` para los gates) gestiona el flujo. Cada nodo ejecuta `claude -p` como subprocess; nunca se usa `ChatAnthropic` ni otro cliente LLM de LangChain. LangSmith está apagado y el arranque aborta si hay variables de tracing.",
     "`langchain-core` y `langsmith` entran como dependencias transitivas obligatorias (inertes por el chequeo de arranque). El control de duración, costo y permisos es del orquestador, no del cliente LLM."),
    ("Persistencia con AsyncSqliteSaver y un SQLite de dominio separado", D14,
     ["docs/etapa4-verificaciones.md — S9-y-S7", "src/orquestador/db/schema.sql — esquema de dominio"],
     "Los nodos son asíncronos y las tareas deben sobrevivir a la muerte del proceso sin repetir nodos completados.",
     "Checkpoints de LangGraph con `AsyncSqliteSaver` (aiosqlite) en `checkpoints.sqlite`; tareas, runs, costos y gates en `domain.sqlite`, en archivos separados. El `SqliteSaver` síncrono no sirve con `ainvoke` (S9). Un nodo interrumpido se reejecuta desde su inicio (S7).",
     "Un gate no puede tener efectos antes de `interrupt()`. Un nodo en vuelo se reejecuta al reanudar: válido solo para nodos de solo lectura (criterio bloqueante de la Etapa 7)."),
    ("Aislamiento de configuración: flags explícitos y `--setting-sources project`", D14,
     ["docs/s1-s6-experimentos.md — S5", "docs/s1-s6-experimentos.md — S1", "docs/s1-s6-experimentos.md — S2"],
     "El `settings.json` de usuario (modelo `sonnet`, permisos) no debe influir en los agentes, pero `involve\\CLAUDE.md` debe seguir cargándose.",
     "El runner pasa siempre `--model`, `--effort`, `--permission-mode dontAsk`, `--permission-prompts none`, `--tools` y `--allowedTools` juntos, y `--setting-sources project` (S5: aísla al usuario y conserva `CLAUDE.md`). Los valores inválidos de `--effort` se ignoran sin error (S1), por eso el constructor del comando valida.",
     "`--max-budget-usd` solo corta tras el turno que lo excede (S2): el control real de gasto está en el orquestador."),
    ("`--strict-mcp-config` activo por defecto", D14,
     ["docs/etapa4-verificaciones.md — 3-medicion-de-contexto-por-combinacion-de-herramientas", "docs/s1-s6-experimentos.md — S12"],
     "Con un segundo turno, los conectores MCP del usuario añadían 40-90 mil tokens al contexto (la medición de un turno de la Etapa 3 no podía verlo).",
     "El runner pasa `--strict-mcp-config` sin `--mcp-config`: los agentes no tienen MCP. Reduce el contexto del turno 2 de 48-95k a ~7k tokens y el costo por corrida ~8 veces.",
     "Cualquier acceso a Jira por MCP (Etapa 9) debe habilitarse explícitamente por agente."),
    ("Los gates se imponen en código, en tres capas", D14,
     ["docs/s1-s6-experimentos.md — S6", "docs/etapa4-verificaciones.md", "docs/etapa5-verificaciones.md — 7-verificacion-cruzada-en-gate_release-plan_hash-con-archivos-y-capa-3"],
     "S6 mostró que un agente edita sin plan aprobado y que un archivo con 'GATE-PLAN aprobado' se acepta como aprobación: ni el modelo ni el contenido del repo son una barrera.",
     "(1) El implementer es un nodo inalcanzable hasta resolver `interrupt()`; (2) ningún agente previo al gate recibe Edit, Write ni Bash; (3) tras el run, `git diff --name-only` del worktree debe ser un subconjunto de los archivos del plan aprobado, y si no el run falla y va a revisión humana sin revertir. `gate approve|reject` exigen consola real y teclear 8 caracteres del `plan_hash`; el hash cubre el plan y sus archivos; `gate_release` cruza la fila de `domain.sqlite` con el estado de LangGraph.",
     "El registro de GATE-PLAN que recibe el implementer es contexto informativo, no un mecanismo de seguridad."),
    ("Permisos con alcance de ruta, Bash con patrones exactos y rutas protegidas", D14,
     ["docs/etapa5-verificaciones.md — 3-permisos", "docs/etapa6-verificaciones.md"],
     "S14: sin alcance de ruta, `Edit`/`Write`/`Read` salen del `cwd`. S15/S15b: un patrón exacto de Bash no admite encadenados ni redirecciones. S16: las rutas protegidas y `Read(.env*)` funcionan. Diagnóstico de la Etapa 6: la regla `Edit(<alcance>)` gobierna también a `Write`.",
     "`config/permissions.toml` define el perfil de cada agente y el cargador rechaza: herramientas de archivos sin alcance, comodines en Bash, escritura sin `Edit(<alcance>)`, agentes previos al gate con Edit/Write/Bash. Rutas protegidas contra Edit/Write (`package.json`, `package-lock.json`, `angular.json`, `scripts/**`, `.claude/**`, `.git*`, `node_modules/**`, `.orchestrator/**`), lectura protegida de `.env*` y `Bash(git *)` denegado. La integridad del archivo se verifica contra su commit al arrancar.",
     "Los experimentos se hicieron con haiku y Claude Code 2.1.311; cualquier actualización exige revalidar."),
    ("Worktrees desde `origin/dev` y `node_modules` por junction verificada", D14,
     ["docs/etapa5-verificaciones.md — 2-gitguard-y-repomanager-sobre-repos-temporales", "docs/etapa5-verificaciones.md — 6-humo-real-en-involvemetria-ng-admin-autorizado", "docs/criterios-bloqueantes.md"],
     "Los agentes no pueden trabajar sobre el `dev` local ni sobre cambios locales ajenos (p. ej. los 7 de `staffpanel`), y un worktree no trae dependencias (instalar exige confirmación).",
     "`git worktree add --no-track -b orq/<ticket>-<slug> _wt\\<repo>-<tarea> origin/<base>` tras `git fetch`, nunca desde el `dev` local; el upstream de la rama `orq/*` lo fija el orquestador y todo push va solo a `refs/heads/orq/*`. `node_modules` se comparte con una junction solo si `package-lock.json` coincide (si no, `human_intervention`); al retirar, primero se elimina el enlace (canario en el destino) y luego `git worktree remove` sin `--force`. GitGuard es el único punto de ejecución de Git.",
     "`staffpanel` no puede recibir tareas mientras su lockfile principal difiera de `origin/dev`."),
    ("No usar `--restricted`", D14,
     ["docs/etapa5-verificaciones.md — 4-s13---restricted-en-un-worktree-real-involvemetria-ng-admin"],
     "`--restricted` confina las herramientas de archivos al worktree, pero descarta los settings y deja de cargar `involve\\CLAUDE.md` (S13).",
     "No se usa (`restricted=False` por defecto). Los patrones con alcance `./**` consiguen el mismo confinamiento (S14, S14c, S16) conservando `CLAUDE.md`.",
     "Si se quisiera usar en el futuro habría que inyectar `involve\\CLAUDE.md` como ya se hace con `AGENTS.md`."),
    ("Datos y logs fuera del árbol de `involve`", D14,
     ["docs/etapa5-verificaciones.md — 1-migracion-de-data-y-logs-a-localappdataorquestador"],
     "Un agente con `cwd` en un worktree bajo `involve\\_wt` no debe alcanzar por accidente las bases de datos ni los logs (que contienen prompts y salidas).",
     "Datos y logs viven en `%LOCALAPPDATA%\\orquestador\\{data,logs}`, resueltos por `paths.py`. La migración usó el backup de SQLite, verificó conteos y digest y reescribió los `log_path`.",
     "Mueve el riesgo accidental, no el de un proceso malicioso con el mismo usuario del SO (ver `docs/modelo-amenaza.md`)."),
    ("Control de gasto previo al lanzamiento", D14,
     ["docs/s1-s6-experimentos.md — S2", "docs/etapa4-verificaciones.md — 2-diseno-implementado"],
     "`--max-budget-usd` no frena el gasto de un turno y una corrida fría de sonnet con herramientas llegó a costar 0.38 USD.",
     "`SpendGuard` verifica, antes de crear el run, el acumulado por tarea (5.00 USD) y global por día local (20.00 USD) más una reserva por modelo (haiku 0.05, sonnet 0.40, opus 0.80). Si excede, no se lanza el agente ni se crea ningún run.",
     "Las reservas fueron calibradas con contextos de ~95k tokens y deben recalibrarse con agentes reales (Etapa 7)."),
    ("Contexto por archivo temporal y memoria local tratada como dato no confiable", D15,
     ["docs/etapa6-verificaciones.md — s17", "docs/etapa6-verificaciones.md — append-system-prompt-file"],
     "Las notas de tareas anteriores se reinyectan en prompts futuros: es una vía de inyección persistente. Además, la línea de comandos de Windows no admite contextos grandes (31 000 caracteres pasan, 32 500 fallan con WinError 206).",
     "El runner entrega el contexto (registro + `AGENTS.md` + memoria) por `--append-system-prompt-file` con un archivo temporal fuera del alcance de los agentes, borrado siempre al terminar; el tope es de presupuesto de contexto (40 000 caracteres), no de línea de comandos. La memoria (`.orchestrator/`, solo escribe el orquestador, nunca publicada) se sanea, se enmarca como DATOS NO CONFIABLES y las convenciones aprendidas son propuestas hasta que se confirman con `memory approve`. S17: enmarcada, 0/10 obedecieron una instrucción plantada; sin enmarcar, 10/10.",
     "El enmarcado reduce el riesgo pero no es una garantía (n=5 por condición, un solo modelo); la contención real sigue siendo la capa 3 y los permisos."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
problems = store.verify()
print("integridad:", problems or "sin problemas")
