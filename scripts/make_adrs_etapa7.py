"""ADR 0012-0015 de la Fase A de la Etapa 7 (se niega si ya existen). Cada ADR enlaza su evidencia en docs/."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 12:
    raise SystemExit(f"se esperaba el ADR 0012 como siguiente, no {store.next_number():04d}")

D = "2026-11-15"
ADRS = [
    ("Un nodo con escritura nunca se reejecuta tras una caída: instancia única y estado `interrupted`", D,
     ["docs/etapa7-verificaciones.md — a1-migracion-v3-y-recuperacion-tras-una-caida", "docs/etapa4-verificaciones.md — S9-y-S7"],
     "S7 mostró que LangGraph reejecuta desde su inicio el nodo que estaba en vuelo al caer el proceso. Para un nodo de solo lectura es inocuo; para un agente con escritura puede duplicar o corromper cambios, y el proceso `claude` huérfano puede seguir escribiendo en el worktree.",
     "Al reanudar, todo run `running` de la tarea se marca `interrupted` y, si su proceso sigue vivo, se mata el árbol (solo si el PID coincide con la hora de creación registrada). Los nodos de solo lectura se reejecutan; los nodos con escritura se detienen con una guarda previa a lanzar nada y la tarea va a HUMAN-INTERVENTION, sin revertir. La recuperación exige la instancia única (candado del sistema operativo). `runs` guarda `pid` y `pid_started`; la migración v3 es transaccional, con respaldo verificado y comparación de datos antes del commit.",
     "Un run con escritura que terminó pero cuyo nodo no llegó a checkpointearse sí se reejecuta (límite conocido). Un reintento tras una interrupción exige aprobación humana."),
    ("`FileLockManager`: bloqueos por tarea sobre `(repo, ruta)`, conservados en revisión humana", D,
     ["docs/etapa7-verificaciones.md — a2-filelockmanager-lockspy", "docs/criterios-bloqueantes.md"],
     "Dos tareas del mismo repo pueden escribir los mismos archivos desde worktrees distintos y producir conflictos o pisarse el trabajo. El plan aprobado ya declara sus archivos (cubiertos por el `plan_hash`).",
     "Cada tarea toma, todo o nada, un bloqueo por cada archivo de `plan_files` (más el `.spec.ts` derivado) antes del primer nodo con escritura; dos rutas conflictúan si son iguales o una contiene a la otra, sin distinguir mayúsculas. Los bloqueos son por tarea y se mantienen entre reintentos; se liberan en `done`, `failed` y `cancelled`, y se conservan en revisión humana e `interrupted`. Viven en `domain.sqlite`. La espera máxima es de 60 minutos, luego HUMAN-INTERVENTION, y tras la decisión humana la espera empieza de nuevo.",
     "Una tarea puede esperar a otra que está en un gate humano; el límite de 60 minutos la lleva a una persona. Los specs nuevos no vinculados a un archivo del plan no se bloquean."),
    ("`node_modules` se verifica contra el lockfile oculto de npm antes de la junction", D,
     ["docs/criterios-bloqueantes.md", "docs/etapa7-verificaciones.md — a5-node_modules-contra-el-lockfile-y-repos-no-listos"],
     "Que `package-lock.json` coincida no garantiza que `node_modules` coincida. Probado: `npm ls --all` da exit 0 con paquetes de más, con otra `integrity` y sin lockfile oculto (3 de 5 casos), y es ruidoso (~270 líneas `UNMET OPTIONAL`).",
     "Se compara `node_modules/.package-lock.json` con `package-lock.json`: mismo `version`/`resolved`/`integrity`/`link`, sin paquetes de más y con faltantes solo si son `optional`; sin lockfile oculto no se aprueba. Se exige antes de crear la junction y como condición de `readiness`, que además compara los manifiestos del checkout principal con `origin/<base>`. Un repo no listo no recibe tareas.",
     "Verifica el registro de npm, no el contenido de los archivos; ningún agente puede escribir en `node_modules` (rutas protegidas)."),
    ("El grafo de producción exige todo su cableado; la capa 3 y la memoria se aplican por nodo", D,
     ["docs/etapa7-verificaciones.md — a3-verificador-de-release-obligatorio", "docs/etapa7-verificaciones.md — a4-capa-3-en-el-flujo-real", "docs/etapa7-verificaciones.md — a6-cableado-de-la-memoria"],
     "El verificador de release era opcional y la capa 3 y la memoria eran módulos sin cablear: un grafo construido sin ellos habría funcionado sin ninguna protección. Además `verify_memory_not_tracked` no detecta una memoria sin excluir si el directorio está vacío (Git no ve directorios vacíos).",
     "`build_graph` exige un `Wiring` completo (verificador, bloqueos, capa 3, guarda de interrupciones, memoria) y solo `production.py` lo construye; una prueba lo vigila. La capa 3 se ejecuta tras cada nodo con escritura y un fallo detiene el run y lleva la tarea a revisión humana sin revertir; al cierre se vuelve a verificar con los patrones de todos los nodos con escritura. El resumen de la tarea lo escribe el orquestador solo si la capa 3 sigue pasando y si la exclusión de `.orchestrator/` está en vigor (`git check-ignore`).",
     "Los nodos siguen siendo stubs hasta la Fase B; los reintentos tras una detención vuelven siempre por `acquire_locks` y el implementer."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
problems = store.verify()
print("integridad:", problems or "sin problemas")
