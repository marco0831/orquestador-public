"""ADR 0022-0024 de la Fase C de la Etapa 7 (se niega si ya existen). Cada ADR enlaza su evidencia en docs/."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 22:
    raise SystemExit(f"se esperaba el ADR 0022 como siguiente, no {store.next_number():04d}")

D = "2026-11-16"
E = "docs/etapa7-verificaciones.md"
ADRS = [
    ("Reservas de gasto por agente y reservas en vuelo en memoria", D,
     [f"{E} — 412-c0-c2-reservas-por-agente-y-en-vuelo", "scripts/etapa7_calibracion.py"],
     "Los topes (5 USD por tarea, 25 USD al día) son solo un freno contra ciclos; la cuenta es empresarial y el costo no decide. Pero el freno tenía dos defectos: las reservas eran por modelo y no por agente (el analista medía 0.176 y reservaba 0.40) y `SpendGuard.check` solo sumaba costos ya registrados, de modo que con dos tareas simultáneas ambas pasaban el freno a la vez.",
     "La reserva puede calibrarse POR AGENTE en `scheduler.toml` (`reserve_by_agent_usd`), con respaldo en la del modelo. La regla es ceil(2 × máximo observado) y SOLO con 3 o más corridas reales; `scripts/etapa7_calibracion.py` (solo lectura) la calcula. Hoy solo el analista cumple la muestra (0.40 → 0.36); el resto conserva la reserva conservadora de su modelo. Además `SpendGuard` reserva EN MEMORIA cada run en vuelo (`reserve`/`release`, atómico en el bucle de eventos) y cuenta esas reservas en los tres topes. Si el tope salta SOLO por lo que otros runs tienen en vuelo, el lanzamiento ESPERA a que alguno termine (`reserve_wait`); un tope real (lo gastado, o una reserva que no cabe ni sola) lanza como antes. No hay migración v6: el candado de instancia garantiza un solo orquestador y, tras una caída, la recuperación ya mata los runs huérfanos; la reserva en memoria muere con el proceso.",
     "Con muestras tan chicas (opus: 1 corrida; implementer: 1; UX: 2) la recalibración es casi nula por diseño; se repite con más datos. La reserva en memoria no sobrevive a una caída, y eso es correcto porque tampoco sobreviven los runs."),
    ("Rechazos por límite de tasa: reintento acotado y HUMAN-INTERVENTION, sin contar como fallo del agente", D,
     [f"{E} — 415-c5-limite-de-tasa", "tests/test_rate_limit.py"],
     "Un rechazo por límite de tasa o de uso no es un error del agente: reintentarlo como tal gastaría los reintentos de contrato o los de reviewer→implementer y fallaría la tarea por algo transitorio. Nunca se capturó un rechazo real, así que el formato exacto es un **[supuesto]**.",
     "El `StreamParser` detecta varias señales (evento `rate_limit_event` con estado distinto de allowed/allowed_warning, HTTP 429/529, texto de límite en un resultado con error, o stderr). `ClaudeRunner.run` reintenta con espera creciente y tope de intentos (`[rate_limit]` en `runner.toml`: 4 intentos, 30 s × 2, techo 300 s), cada intento es un run propio con su verificación de gasto y sin reservas retenidas durante la espera. Agotados los intentos lanza `RateLimited`, que NO es `AgentFailed`: el nodo lo convierte en `halt` + `rate_limited_node`, el grafo manda la tarea a HUMAN-INTERVENTION con el motivo (y la hora de reinicio si el evento la informó), no consume los reintentos reviewer→implementer, y al aprobar se retoma ESE nodo sin reiniciar el contador. Si aún no hay plan, se pone un marcador con hash para que `gate show` y la decisión funcionen.",
     "Si el formato real difiere de lo supuesto, un rechazo se tratará como error del agente (falla la tarea con su motivo) hasta ajustar la detección: la primera vez que ocurra hay que revisar el log del run. El analista y el UX son un solo nodo: si el UX agota los intentos, se repite también el análisis."),
    ("Concurrencia segura con agentes reales: candado de Git por repo, worktree sin bloquear el bucle y cancelación limpia", D,
     [f"{E} — 413-c3-concurrencia", "tests/test_concurrency_real.py"],
     "Con `max_concurrent_tasks = 2` y agentes reales, `prepare_worktree` bloqueaba el bucle de eventos durante el fetch, y al hacerlo en un hilo dos tareas del mismo repo podían ejecutar `git fetch` y `git worktree add` a la vez (una carrera de bloqueos de Git). Además, cancelar `run_until_idle` dejaba las tareas en curso huérfanas: seguían lanzando agentes y fallaban contra una base cerrada.",
     "`WorkspaceService.aprepare` corre lo lento (fetch, worktree, junction) en un hilo y toca SQLite solo en el hilo del bucle; un candado por repo serializa fetch + `worktree add` de tareas del mismo repo (repos distintos corren juntos); si se cancela a mitad, el worktree creado se registra para reanudar de forma idempotente. `Scheduler.run_until_idle` cancela y espera a las tareas en curso al salir (el runner mata el árbol de `claude` y deja el run `cancelled`; la tarea queda `running` y la recuperación la retoma). Las pruebas con `fake_claude` cubren 2 y 3 tareas simultáneas, el límite de concurrencia, bloqueos de archivos entre tareas que tocan el mismo archivo, el bucle sin congelarse y la cancelación.",
     "Los bloqueos de archivos no protegen operaciones de Git en el mismo repo; el candado por repo es de proceso y solo vale con un orquestador (garantizado por el candado de instancia). El comportamiento con dos `claude` reales simultáneos y los límites de tasa de la cuenta se verifica en el run C3.2 de la persona."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
