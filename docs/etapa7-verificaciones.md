# Etapa 7, Fase A: criterios bloqueantes. Verificaciones

Fecha: 2026-11-15. Claude Code 2.1.311. **Costo de la fase: 0 USD** (ningún run de LLM: todo el trabajo es código, pruebas y operaciones sobre la base y los repos;
el costo total de `domain.sqlite` no cambió: 1.996327 USD antes y después).
Principio: toda comprobación usa evidencia del arnés (filas de la base, procesos reales, archivos, códigos de salida, hashes), no autoinformes.
Criterios: `criterios-bloqueantes.md`. Decisiones: `docs/adr/0012…0015`. Experimento previo de dependencias: `etapa7_nm_check.py` (ver el criterio 12).

## Resumen
| Paso | Criterio | Resultado |
|---|---|---|
| A1 | 1: migración v3, `interrupted`, sin reejecución de nodos con escritura | **hecho**, con migración real y caída real |
| A2 | 8: `FileLockManager` por `(repo, ruta)` | **hecho** |
| A3 | 2: verificador de release obligatorio | **hecho** |
| A4 | 3: capa 3 en el flujo real | **hecho** |
| A5 | 12 y 9: `node_modules` contra el lockfile; rechazo de repos no listos | **hecho**; `staffpanel` verificado y **resuelto** |
| A6 | 10: cableado de la memoria | **hecho** |

Pruebas: **391** (`unittest`), todas OK: 302 previas y 89 nuevas.

## A1. Migración v3 y recuperación tras una caída

### Migración de la base real (autorizada)
Script `scripts/etapa7_migrate_real.py`, por el camino de producción (`init_db`): respaldo verificado y migración transaccional.

| Tabla | Filas antes = después | Digest (esquema v2 de las filas) antes = después |
|---|---|---|
| `tasks` | 50 | `4cdd70862491a6ea…` |
| `task_dependencies` | 0 | `e3b0c44298fc1c14…` |
| `runs` | 293 | `0e40c690d1f54ff7…` |
| `costs` | 291 | `f0b3289863560b3c…` |
| `gates` | 0 | `e3b0c44298fc1c14…` |

- `integrity_check = ok` antes y después; `foreign_key_check` vacío; costo total `1.996327` antes y después; ningún run `running`.
- **Respaldo:** `%LOCALAPPDATA%\orquestador\data\backup\domain.v2.20261115T230716.sqlite` (217 088 bytes, sha256 `0619c494b2c5982c…`): copia fiel de la v2
  (versión 2, mismos digests, `integrity_check = ok`). Se hizo **antes** de tocar nada con la API de backup de SQLite y se verificó (conteos y digests) antes de migrar.
- **Garantías de la migración** (`db/migrations.py`, 6 pruebas): todo ocurre en UNA transacción; antes del `COMMIT` se comparan conteos y digest de las filas y `foreign_key_check`;
  si algo falla (SQL inválido a mitad, datos alterados, respaldo fallido) hay `ROLLBACK` y la base queda en v2 intacta (probado con las tres fallas); el esquema migrado es idéntico al de una base nueva v3 (columnas, FK, índices).
- **Cambios de esquema:** `runs.status` admite `interrupted`; `runs.pid` y `runs.pid_started`; `tasks.status` admite `waiting_lock`; tablas `file_locks` y `lock_waits`.
- Hallazgo corregido durante la prueba: `init_db` dejaba la conexión abierta si la migración fallaba y bloqueaba el archivo (Windows); ahora la cierra.

### Recuperación (`recovery.py`, `instance.py`)
Reglas: (1) todo run `running` de la tarea se marca `interrupted`; (2) si su proceso `claude` sigue vivo se mata el árbol, **solo si el PID coincide con la hora de creación registrada**
(un PID reutilizado no se toca; sin hora registrada se informa y no se mata); (3) un nodo de **solo lectura** se reejecuta sin más (S7); (4) un nodo **con escritura** no se reejecuta solo: su guarda lo detiene
hasta que una persona apruebe el gate HUMAN-INTERVENTION. Exige la **instancia única** (candado del sistema operativo: lo libera el SO si el proceso muere; sin archivo huérfano que adivinar).

**Caída real (`tests/test_kill_resume.py`, harness en un proceso aparte):** el orquestador muere con el `implementer` en vuelo, **dejando huérfano a su proceso hijo** (se mata sin `/T`).
Resultado, con evidencia de la base y de procesos:
- el huérfano seguía vivo y con la misma identidad (PID + hora de creación) antes de reanudar; **tras reanudar está muerto**;
- el run quedó `interrupted` con `pid_started` registrado;
- `implementer`: **1 inicio, 1 `halt-interrupted`, 0 reejecuciones**; `reviewer`: 0 ejecuciones; la tarea terminó en `waiting_gate` con un gate **HUMAN-INTERVENTION pendiente**;
- el candado de instancia lo recuperó el proceso nuevo (el anterior murió).
Con un nodo de solo lectura en vuelo (`analista`, prueba en proceso): se marca `interrupted` y se **reejecuta solo** hasta el GATE-PLAN. Con el implementer, tras aprobar la persona el reintento, se reejecuta (2.º inicio) y la tarea llega a `done` con `halt` vacío.
Pruebas: `test_recovery` (13: candado, identidad del proceso, huérfano, PID reutilizado, sin identidad, clasificación escritura/solo lectura, `unresolved_interruption`), `test_graph_recovery` (3), `test_kill_resume` (2).

**Límite conocido de la Fase A (resuelto en la Fase B, punto 1):** si un run con escritura **terminaba** pero el proceso moría antes de checkpointear el nodo, al reanudar el nodo se reejecutaba. Ver «Fase B, punto 1».

## A2. `FileLockManager` (`locks.py`)
- Bloquea por `(repo, ruta)` con `plan_files` del plan aprobado (cubierto por el `plan_hash`) más los `.spec.ts` derivados (el Unit Tester los escribe y el plan no los lista).
- **Todo o nada** en una transacción `BEGIN IMMEDIATE`; rutas normalizadas (posix, minúsculas; se rechazan absolutas, `..`, vacías y NUL); conflicto si una ruta es igual o contiene a otra (directorio contra archivo).
- Por **tarea**, no por run: se toman en el nodo `acquire_locks` (tras GATE-PLAN, antes del implementer) y se mantienen entre reintentos.
- Se liberan en `done`, `failed` y `cancelled`. **Revisión humana e `interrupted` los conservan** (decisión aprobada). Sobreviven a una caída (viven en `domain.sqlite`) y al arrancar se liberan los de tareas ya terminadas.
- **Espera máxima 60 min** (`scheduler.toml` → `[locks] max_wait_minutes`): la tarea pasa a `waiting_lock` (no es un fallo); vencida, va a HUMAN-INTERVENTION; si la persona aprueba, la espera **empieza de nuevo** (no se queda en bucle).
- Pruebas (`test_locks`, 18): conflictos entre repos distintos, mayúsculas, directorios, spec derivado, todo-o-nada, idempotencia, expiración con reloj inyectado, supervivencia a una caída y flujos con el scheduler: la segunda tarea **espera, no escribe**, avanza al liberarse, y **nunca hay dos implementers sobre el mismo archivo** (`fin` de uno anterior al `inicio` del otro).

## A3. Verificador de release obligatorio (`graph/wiring.py`, `graph/build.py`, `graph/production.py`)
- `build_graph(...)` **exige** un `Wiring` (sin él: `TypeError`); un `Wiring` de producción incompleto (falta verificador, bloqueos, capa 3, guarda de interrupciones o memoria) lanza `ConfigError` con la pieza que falta (probado pieza por pieza).
- Solo la variante de pruebas (`unwired`) omite piezas, y una prueba exige que **ningún código de `src/`** la use y que **solo `production.py` construya el grafo** (análisis del árbol sintáctico).
- `build_production(...)` arma el grafo, los bloqueos, la recuperación (exige la instancia única) y `RepoManager.readiness` como rechazo previo del scheduler.

## A4. Capa 3 en el flujo real
Tras **cada** nodo con escritura (`implementer`, `unit`, `e2e`) se ejecuta la capa 3 sobre el worktree de la tarea (`tasks.worktree_path`). Un fallo detiene el run y manda la tarea a HUMAN-INTERVENTION **sin revertir**.
Con un repo Git real temporal (`test_production_flow`):
- cambio dentro del plan: pasa y la tarea termina `done`;
- el implementer toca `src/otro.ts` (fuera del plan): `halt-layer3`, **`reviewer` no se ejecuta**, gate HUMAN-INTERVENTION pendiente, **el archivo sigue en el worktree**, sin resumen de memoria, bloqueos conservados; al rechazar la persona → `cancelled` y se liberan;
- `unit` puede escribir `*.spec.ts` pero no otros archivos (`src/helper.ts` → `capa3 (unit)`; `release` no se ejecuta);
- worktree desconocido = violación (no se puede verificar = no se aprueba);
- al cierre se vuelve a verificar con los patrones de **todos** los nodos con escritura.
- Hallazgo corregido por una prueba: el cierre solo validaba contra `plan_files` y trataba un `.spec.ts` legítimo del Unit Tester como violación.

## A5. `node_modules` contra el lockfile y repos no listos
- `git/deps_check.py` implementa la regla **B** elegida con evidencia (`etapa7_nm_check.py`; `npm ls --all` deja pasar con exit 0 paquetes de más, otra `integrity` y la ausencia del lockfile oculto). 23 pruebas (`test_deps_check`).
- `RepoManager.link_node_modules` lanza `NodeModulesMismatch` (la tarea va a `human_intervention`, no se instala nada) aunque el hash de `package-lock.json` coincida: probado con versión instalada distinta, lockfile oculto ausente y paquete de más; **no se crea la junction**.
- `RepoManager.readiness(repo)` rechaza un repo si `package.json` o `package-lock.json` del checkout principal difieren de `origin/<base>` (`git diff --name-only`, también cambios preparados) o si su `node_modules` no corresponde al lock. El scheduler lo usa como rechazo previo: la tarea queda `failed` con "repo no listo: …", **no arranca**, y sus dependientes quedan `blocked`.
- Ajuste de `GitGuard`: se admite `git check-ignore -q -- <ruta>` (solo lectura; cualquier otra forma está bloqueada).

### `staffpanel`: verificado y resuelto (criterio 9)
Hoy, antes de esta fase, el repo seguía con los 7 cambios locales. **Durante la fase quedó resuelto** (decisión (a) de la persona responsable). Verificación independiente, solo lectura:

| Evidencia | Antes | Ahora |
|---|---|---|
| `git status --porcelain` | 7 líneas | **vacío** |
| `HEAD` = `origin/dev` = `dev` | `ca5289e` | `ca5289e` |
| `git diff --name-only origin/dev -- package.json package-lock.json` | 2 archivos | **0** |
| SHA-256 de `package-lock.json` (copia local) | `BF481D450B29…` | **`01b8cb3e5557…`** = el del worktree desde `origin/dev` medido en la Etapa 5 |
| `git stash list` y worktrees | ninguno | ninguno |
| reflog | último 12-nov | `reset: moving to HEAD` el 15-nov 22:43 y 22:44 |
| `node_modules\.package-lock.json` | 4-nov | 15-nov 22:47 (`npm ci`) |
| Verificador B contra el lock local | OK | OK (621 paquetes; antes 681) |
| Verificador B contra el lock de `origin/dev` | **falla** (3 diferencias + paquetes de más) | **OK** (0 diferencias) |
| `RepoManager.readiness` en los 3 repos reales | `staffpanel` no listo | `candidato`, `metria`, `staffpanel`: **LISTO** (`scripts/etapa7_readiness.py`) |

`candidato` y `metria` siguen con 0 cambios. No ejecuté ningún comando que modifique esos repos en esta fase; los cambios descartados de `staffpanel` no se pueden recuperar con Git (no hay stash).

## A6. Cableado de la memoria (`graph/wiring.py`, `graph/specs.py`)
- `AgentSpecFactory.make(...)` alimenta `LaunchSpec.memory_context` con `retrieval.select(...)`: enmarcada como **DATOS NO CONFIABLES**, ordenada tras `AGENTS.md` en el contexto, las entradas `proposed` **nunca** se inyectan y si nada es relevante no se inyecta nada.
- `write_task_summary` lo escribe el orquestador (no el agente) **solo si la capa 3 sigue pasando al cierre** (`release`); si falla, la tarea termina `failed` y no se escribe nada (probado).
- **Hueco encontrado y cerrado:** Git no ve directorios vacíos, así que `verify_memory_not_tracked` pasaba con `.orchestrator/` vacía y **sin excluir**, y la primera entrada escrita habría quedado visible en el `status` del checkout.
  Se añadió `verify_memory_excluded` (usa `git check-ignore`) y `record_summary` la exige: con la memoria sin excluir la tarea termina `failed` con `MemoryTrackedError` y no se escribe nada (probado, y probado también dentro de los worktrees).
- Publicación (criterio 10): pruebas estructurales — `RepoManager.commit` verifica antes y después del `add` y antes del `commit`; `push` verifica antes del `push`; **ningún otro código** de `src/` ejecuta `add`, `commit`, `push`, `merge`, `cherry-pick`, `am` o `apply`.

## Limitaciones y pendientes
- La capa 3 de `unit` usa `*.spec.ts` y la de `e2e` usa `e2e/*`; los specs que escribe `unit` no están en `plan_files` y se bloquean solo por el `.spec.ts` derivado del archivo del plan (un spec nuevo no vinculado a un archivo del plan no se bloquea).
- Los nodos siguen siendo stubs: la Fase B los reemplaza por agentes reales. Los criterios 4 (recalibración del gasto), 5, 6, 7 y 11 siguen abiertos para esa fase.
- Los reintentos tras una detención de capa 3 o una interrupción vuelven siempre por `acquire_locks` → `implementer` (también si el nodo detenido fue `unit` o `e2e`).


# Etapa 7, Fase B (puntos 1 a 3). Verificaciones

Fecha: 2026-11-16. **Costo: 0 USD** (ningún agente real; el costo total de `domain.sqlite` sigue en 1.996327 USD). Presupuesto de la fase: 1.00 USD, sin gastar.
La migración v4 de la base REAL se aplicó después, con autorización explícita (ver «Migración v4 de la base real»).

## Punto 1. Bitácora de nodos con escritura (criterio 13)
`journal.py` + tabla `node_journal` (esquema v4). Antes de lanzar un agente con escritura se registra `node_start` (tarea, nodo, intento, checkpoint de LangGraph, `HEAD` y hash del estado del worktree); al terminar, `node_end` con el hash
(`ok` o `error`). El hash cubre **cada archivo modificado, borrado o nuevo** (ruta + sha256 del contenido; también binarios), y la ruta cuenta: el mismo contenido en otro archivo da otro hash. No cuentan `node_modules/` ni `.orchestrator/`.

**Regla al reanudar.** LangGraph solo ejecuta un nodo si no tiene resultado guardado. Si el diario ya tiene un `node_start` de ESE nodo desde el MISMO checkpoint, o murió a mitad (`node_start` sin `node_end`) o terminó sin que su resultado
llegara al checkpoint (`node_end` sin checkpoint): **nunca se reejecuta**, va a HUMAN-INTERVENTION y el motivo informa si el hash actual del worktree **difiere** o es **igual** al registrado. Un reintento legítimo (tras el reviewer o tras
aprobar la persona) arranca desde un checkpoint nuevo y no se bloquea. Si no se puede determinar el checkpoint, falla cerrado.

### Hallazgo de la caída real: la durabilidad asíncrona de LangGraph invalida el diseño
Primera ejecución de la prueba de caída real (el proceso muere con `os._exit` justo después de `node_end`, antes del checkpoint): **el implementer se reejecutó** (2 inicios). Diagnóstico con la base:
- el `checkpoint_id` registrado por el nodo (`…77bf…`) **no existía en `checkpoints.sqlite`**: con la durabilidad por defecto (`async`) el checkpoint desde el que arranca un nodo se escribe en segundo plano y la caída lo pierde;
- al reanudar, LangGraph volvió al último checkpoint persistido, **regeneró ids nuevos** (`…83b8…`) y el nodo parecía nuevo: la bitácora no lo reconoció.

**Corrección (dos capas):** (1) el scheduler invoca siempre con `durability="sync"` (cada checkpoint se persiste ANTES de ejecutar el paso siguiente; constante `scheduler.DURABILITY`, probada en cada `ainvoke`);
(2) los nodos con escritura **verifican que su checkpoint de arranque está en disco** (`checkpoint_is_durable`) y, si no, no lanzan el agente (probado con un checkpointer que no lo encuentra: no se registra `node_start` ni se ejecuta nada).

### Evidencia (caída real, proceso aparte, con la corrección)
| Paso | Resultado |
|---|---|
| `e1`: el implementer escribe `wt/a.txt` y el proceso muere tras `node_end` | exit 86; diario: `node_start` (intento 1) y `node_end` (`ok`); **ambos con el checkpoint en disco**; el hash cambió entre inicio y fin; `ExecLog`: sin `end` del nodo |
| `e2`: reanudar en un proceso nuevo, **solo con la bitácora** (sin la guarda de runs) | `ExecLog implementer: [start, halt-journal]` (**1 ejecución, 0 reejecuciones**); `reviewer`: ninguna; gate **HUMAN-INTERVENTION pendiente**; **1 solo `node_start`** en el diario |
| motivo, worktree intacto | `node_end sin checkpoint: el nodo 'implementer' (intento 1) terminó (ok) … el worktree actual es IGUAL al registrado (hash al terminar 4e03c21c6686…, actual 4e03c21c6686…)` |
| motivo, worktree editado a mano entre la caída y la reanudación | `… el worktree actual DIFIERE del registrado …` |
| `w1`/`w2`: caída a mitad del agente (`node_start` sin `node_end`) con un proceso hijo huérfano | huérfano muerto, run `interrupted`, 1 inicio, HUMAN-INTERVENTION (ya probado en la Fase A; ahora con la bitácora en paralelo) |

Pruebas (`test_node_journal`, 22): hashes y reintentos, los casos de `check_resume` más nodos paralelos que comparten checkpoint, falla cerrado sin checkpoint, `worktree_state` con un repo Git real (modificado, mismo archivo con otro contenido, nuevo, binario, borrado, `HEAD`, directorios exentos, misma carga en otra ruta),
bitácora dentro del grafo (reintentos con checkpoints distintos, error registrado como `error`), durabilidad y las dos caídas reales (worktree igual / distinto).

## Punto 2. Instancia única en `run`, antes de cualquier run real
Nuevo comando `python -m orquestador run [--stub-nodes]`. Orden: (1) rechazo sin efectos si no hay nodos reales ni `--stub-nodes` (`graph.production.REAL_NODES_ENABLED = False` hasta el punto 4); (2) **adquiere el candado de instancia**
(`data/orchestrator.lock`, bloqueo del SO); (3) solo entonces carga y verifica la configuración, abre y migra la base, crea los checkpoints y construye el scheduler; (4) libera al terminar.
Con otra instancia viva falla **sin haber tocado nada**. Pruebas con procesos reales y un `ORQUESTADOR_HOME` temporal (`test_cli_run`, 8):
- sin `--stub-nodes`: error y **ni un archivo creado**;
- candado ocupado: exit 1, «otra instancia del orquestador», y solo existe el archivo del candado (**sin base, checkpoints, respaldos ni logs**);
- candado ocupado con una base v3 antigua: sigue en v3, **ni un byte cambió**, sin `backup/` ni `checkpoints.sqlite`;
- el titular muere: el SO libera el candado y `run` funciona (la base nueva queda en v4); dos ejecuciones seguidas funcionan (se libera al terminar);
- un repo desconocido o no listo: la tarea queda `failed` con «repo no listo: …» (ahora un fallo al evaluar el repo es un rechazo, no una caída del scheduler);
- análisis del código: el candado se adquiere antes de `bootstrap(` y de `asyncio.run(`; `init_db`, `open_checkpointer` y `build_production` solo ocurren en `_run_scheduler`, después del candado; y `Recovery` se niega a construirse sin el candado aunque se salte el CLI.
`--stub-nodes` es solo para ensayos: no ejecuta ningún agente ni toca repos, y avisa «NODOS STUB» en pantalla. Los comandos `gate`, `memory`, `adr`, `tasks` y `repos` no toman el candado (solo leen o registran decisiones).

## Punto 3. Integridad contra Git de todos los `config/*.toml`
`config/integrity.py`: cada `config/*.toml` debe estar rastreado y sin cambios respecto a HEAD (`models`, `permissions`, `repos`, `runner` y `scheduler`). Se verifica **antes de cargar ninguna configuración**, con un `GitGuard` de solo lectura
que no depende de `repos.toml`, y se informan **todos** los problemas a la vez. `bootstrap` además carga y entrega ahora `scheduler.toml` (`Bootstrap.scheduler`), ya verificado.
Pruebas (`test_config_integrity`, 18): modificar **cualquiera** de los 5 archivos aborta y lo nombra (con cada uno: aborta, se revierte, vuelve a pasar); cambio preparado sin commit; **subir el tope de gasto diario** en `scheduler.toml`;
`.toml` nuevo sin rastrear; ignorado por `.gitignore`; borrado; quitado del índice; varios problemas a la vez; archivos que no son `.toml` no cuentan; repo sin commits; directorio fuera de un repo; directorio sin `.toml`.
Y a nivel de arranque: **un `models.toml` roto y sin comprometer da el error de integridad, no uno de formato** (nada se interpreta antes de verificar); con el mismo archivo comprometido, ahora sí falla el formato.
`python -m orquestador check` pasa sobre la configuración real. Límite: no impide un `git commit` hecho por quien tenga acceso al repo (impide cambios que no pasaron por un commit visible).

## Pruebas
El conteo final de la suite figura en el reporte de cierre de los puntos 1–3. Nuevas: `test_migration_v4` (6), `test_node_journal` (22), `test_cli_run` (8), `test_config_integrity` (18); ajustadas: `test_migration`, `test_migration_v3`, `test_domain_db`, `test_production_flow`, `test_runner_config`, `harness_task`.

## Migración v4 de la base real (autorizada, 2026-11-16)
Script `scripts/etapa7_migrate_real_v4.py`, por el camino de producción (`init_db`: respaldo verificado + migración transaccional) y con el candado de instancia tomado antes, como `run`.

| Tabla | Filas antes = después | Digest antes = después |
|---|---|---|
| `tasks` | 50 | `4cdd70862491a6ea…` |
| `task_dependencies` | 0 | `e3b0c44298fc1c14…` |
| `runs` | 293 | `0e40c690d1f54ff7…` |
| `costs` | 291 | `f0b3289863560b3c…` |
| `gates` | 0 | `e3b0c44298fc1c14…` |

- `integrity_check = ok` y `foreign_key_check` vacío antes y después; costo total `1.996327` antes y después; ningún run `running`; `file_locks` y `lock_waits` (v3) conservadas; `node_journal` creada y vacía.
- **Respaldo:** `%LOCALAPPDATA%/orquestador/data/backup/domain.v3.20261116T002038.sqlite` (327 680 bytes, sha256 `872e8c348df685e6…`): copia fiel de la v3 (versión 3, mismos digests, `integrity_check = ok`).
- Resultado del script: 8 comprobaciones, 8 OK. Los digests coinciden con los de la migración v3 (los datos no cambiaron).

## Pendiente
- Ver «Fase B, punto 4» más abajo: implementado y probado con `fake_claude`; **ningún agente real se ha lanzado**.

# Etapa 7, Fase B, punto 4: agentes reales (implementados; sin lanzar ninguno real)

Fecha: 2026-11-16. Decisiones de la persona responsable: tareas A1 (análisis) y B1 (cambio mínimo); presupuesto de la fase 3.00 USD con (a) primero y reporte del costo real antes de (b);
topes por tarea 1.00 y 2.00 USD; `npm test` fuera del perfil del implementer; sonda de `--json-schema` autorizada; `git fetch origin` en `metria` autorizado; esquema v5 autorizado;
**GATE-CIERRE nuevo para el modo experiment (GATE-RELEASE queda reservado para publicar, Etapa 9)**; registro `REAL_AGENTS` con 6 pruebas y `run --real` con 4 condiciones.
**Costo hasta aquí: 0.0031 USD de los 3.00 USD** (los 2 runs de haiku de la sonda); todo lo demás se probó con `fake_claude`.

## 4.1 Sonda de `--json-schema` (autorizada, haiku/low, por el runner con SpendGuard)
Script `scripts/etapa7_probe_schema.py`, con un esquema pydantic ANIDADO real (`$defs`, enum, lista de objetos):
- con esquema: el resultado llega en **`structured_output`** del evento `result` de `stream-json` (objeto ya parseado) y valida contra pydantic; `result_text` repite el JSON como texto. 3 turnos, 0.00184 USD.
- control sin esquema: `structured_output = None` y texto libre. 0.00129 USD.
Mecanismo elegido: `--json-schema` + `structured_output`; respaldo `result_text` como JSON; **siempre** se valida con pydantic (`extra="forbid"`). Los esquemas que recibe el modelo no llevan límites (`minLength`, `maxItems`, `title`…):
la sonda solo probó el subconjunto simple; los límites los impone pydantic al validar.

## 4.2 Migración v5 de la base real (autorizada)
Script `scripts/etapa7_migrate_real_v5.py` (candado de instancia, `init_db`, respaldo verificado, comparación). 10 de 10 comprobaciones OK:
- datos idénticos en las 5 tablas (`tasks` 51, `task_dependencies` 0, `runs` 295, `costs` 293, `gates` 0; digests iguales antes y después), `integrity_check = ok`, `foreign_key_check` vacío, costo total `1.999458` antes y después;
- columnas nuevas `tasks.mode` (CHECK analysis|experiment|full), `tasks.max_usd` (CHECK > 0 o NULL) y `tasks.requirement_sha256`; las 51 tareas existentes quedaron en modo `full`, sin tope ni hash; `gates` admite `GATE-CIERRE`; `file_locks`, `lock_waits` y `node_journal` conservadas;
- respaldo `%LOCALAPPDATA%/orquestador/data/backup/domain.v4.20261116T010128.sqlite` (327 680 bytes, sha256 `492548223b7cee19…`): copia fiel de la v4.
Las cifras subieron respecto a la v4 (50→51 tareas, 293→295 runs, 1.996327→1.999458 USD): son exactamente los 2 runs de la sonda (0.003131 USD).

## 4.3 Modos de tarea y grafo
```
analysis   : prepare_worktree -> analista (+ux) -> GATE-PLAN -> finish_analysis            (aprobar = aceptar el análisis; no se implementa nada)
experiment : ... -> GATE-PLAN -> acquire_locks -> implementer -> build_check -> reviewer -> GATE-CIERRE -> cierre   (rama local sin publicar)
full       : ... -> reviewer -> {unit, e2e, api} -> final_validator -> GATE-RELEASE -> release                      (aún no puede ser real)
```
- `tasks create --repo --mode --title --requirement-file --max-usd [--id]`: verifica la integridad de `config/`; en `analysis` y `experiment` el tope es obligatorio y no puede superar el global por tarea;
  el requerimiento se **copia fuera de los repos** (`data/requirements/<id>.md`), se sanea (sin control, ANSI ni etiquetas de sistema, máx. 8000 caracteres, nunca se sobrescribe) y se ata a la tarea por SHA-256;
  al iniciar la tarea se vuelve a verificar el hash (un requerimiento alterado detiene la tarea).
- **GATE-CIERRE** es un gate propio (esquema v5): misma verificación cruzada que GATE-RELEASE (fila de la base, `plan_hash`, `decided_by`, `decided_at` posterior al último run del implementer) pero leyendo SU fila.
  `GATE-RELEASE` solo existe en el modo `full`; las funciones de ruteo son puras (`graph/routes.py`).
- `prepare_worktree`: `git fetch origin`, worktree desde `origin/<base>` en la rama local `orq/exp-<tarea>`, junction de `node_modules` solo si el lockfile y el árbol instalado coinciden (idempotente al reanudar).
- `build_check`: **el orquestador** ejecuta `npm run build` en el worktree (sin LLM, comando fijo, entorno mínimo, timeout con cierre del árbol de procesos, log completo en `logs/<tarea>/build-N.log`);
  un build roto cuenta como una revisión fallida y devuelve la tarea al implementer con la cola de la salida.
- `final_validator`: **`unit` no ejecutado = no aprobado** (sin `unit`, `no_ejecutado` o `no_aplica` falla); solo un `unit` en `ok` cuenta.
- Tope de gasto: `tasks.max_usd` por tarea (nunca por encima del global), tope de la ejecución (`run --real --max-usd`, contado desde que arranca) y el del día; el SpendGuard bloquea ANTES de lanzar.

## 4.4 Agentes reales, contratos y perfiles
| Agente | Modelo | Contrato (`agents/contracts.py`) | Perfil (`permissions.toml`) | Límite por run (`limits.toml`) |
|---|---|---|---|---|
| `analista` | sonnet/medium | `AnalystOutput`: resumen, pasos, `plan_files {path, action, reason}`, riesgos, preguntas abiertas, fuera de alcance, e2e/api, esfuerzo | `Read/Grep/Glob(./**)` | 900 s, 0.60 USD |
| `ux_validator` | sonnet/low | `UxOutput`: veredicto, hallazgos `{severity, area, description, file, recommendation}`, notas | `Read/Grep/Glob(./**)` | 600 s, 0.40 USD |
| `frontend_implementer` | sonnet/medium | `ImplementerOutput`: resumen, `files_touched` (autoinforme, no se confía), build, desviaciones | lectura + `Edit(./**)`, `Write(./**)`, **solo** `Bash(npm run build)` | 1200 s, 1.00 USD |
| `code_reviewer` | opus/medium | `ReviewerOutput`: veredicto, hallazgos `{severity, file, line, rule, description, suggestion}`, reglas, resumen | `Read/Grep/Glob(./**)` (recibe el diff en el prompt) | 900 s, 1.00 USD |
Todos con las rutas protegidas denegadas para Edit/Write, `Read(.env*)` y `Bash(git *)` denegados, `--setting-sources project`, `--strict-mcp-config`, `--permission-mode dontAsk`.
El orquestador **revalida lo que el agente afirma con evidencia propia**: `plan_files` contra el repo (≤10, sin duplicados ni rutas protegidas, `modify` existe, `create` no existe, en experiment ≥1); cambios contra la capa 3 (git);
build ejecutado por el orquestador; diff calculado por el orquestador; el reviewer **no puede aprobar** con hallazgos `blocker`/`major` ni con un diff truncado.
Prompts de rol en `config/prompts/*.md` y límites en `config/limits.toml`: **bajo la misma verificación de integridad de Git** (modificar uno sin commit aborta el arranque).
Un contrato inválido se reintenta `contract_retries = 1` vez (con el motivo en el prompt; cada intento es un run cobrado); agotados, falla la tarea con el motivo y sin mutar el estado.

## 4.5 `gate show` con evidencia calculada por el orquestador
| Gate | Lo que se muestra (además del plan, los archivos y el `plan_hash`) |
|---|---|
| GATE-PLAN | cabecera (tarea, repo, modo, rama, worktree, hash del requerimiento y sus primeras líneas), el run de cada agente (estado, costo, turnos, **denegaciones**), costos y tope |
| GATE-CIERRE | `diff --stat` y **diff completo** reales, aviso si `files_touched` del implementer no coincide con git, **capa 3 recalculada ahora**, build del orquestador (OK/falló, exit, segundos, cola del log), lo que afirma el reviewer, lo que afirma el implementer, resultados de nodos, costos, y «NO hay commit ni push» |
| HUMAN-INTERVENTION | `halt`, bitácora de nodos, runs, bloqueos que conserva la tarea, costos |
| GATE-RELEASE | reservado para publicar (Etapa 9) |
El texto de los agentes se imprime sin interpretar markup.

## 4.6 Registro `REAL_AGENTS` y `run --real`
`graph/registry.py`: `REAL_AGENTS` = `analista`, `ux_validator`, `frontend_implementer`, `code_reviewer`; `MODE_AGENTS` dice qué exige cada modo. **`unit_tester`, `e2e_tester`, `api_tester`, `final_validator` y `release_manager` NO están**:
`real_nodes_enabled("full")` es falso. Si el grafo recibe un runtime real y algún agente que usa no está registrado, **no se construye** (nunca una mezcla silenciosa con stubs).
`run --real` exige las **cuatro condiciones**: (1) `--real` (y no `--stub-nodes`), (2) `--tasks <ids>` (solo esas tareas se tocan), (3) `--max-usd <tope de la ejecución>`, (4) **teclear ese tope en una consola real** tras ver el resumen
(tareas, modos, topes, gastado, agentes con modelo/effort, gasto del día). Orden: validar banderas (sin efectos) → candado de instancia → configuración verificada → base → **validar tareas** (existen, no terminadas, con tope, requerimiento intacto,
agentes todos reales) → confirmación → solo entonces se crea el `ClaudeRunner`.

## 4.7 Las seis pruebas del registro (`tests/test_real_agents.py`, dirigidas por `sorted(REAL_AGENTS)`)
| # | Condición | Cómo se prueba (con `fake_claude`) |
|---|---|---|
| 1 | perfil exacto | la línea de comandos real de CADA agente lleva exactamente su `--tools`, `--allowedTools`, `--disallowedTools`, modelo, effort, `--setting-sources project`, `--strict-mcp-config`, `--permission-mode dontAsk`, el esquema y el tope de presupuesto; sin banderas prohibidas; cwd = worktree; el implementer solo tiene `npm run build` |
| 2 | contrato | por agente: campo ausente, campo de más y valor fuera del contrato se rechazan; el reintento se cobra y corrige; `result_text` JSON se acepta y texto plano no; a nivel de nodo la tarea falla sin plan ni gate ni mutar el estado y sin seguir con el agente siguiente |
| 3 | costo y tope | el costo de cada agente queda en la base; un tope de tarea de 0.30 USD bloquea ANTES de lanzar (ni `claude` ni un run); el tope de la ejecución corta al siguiente agente |
| 4 | flujo completo | por el grafo de producción: analysis termina en GATE-PLAN sin implementar; experiment llega a GATE-CIERRE con diff real, build y reviewer; rechazo del reviewer y build roto realimentan al implementer (el prompt recibe el hallazgo y la cola del build); un cambio fuera del plan se detiene antes del build |
| 5 | coherencia | todo agente registrado tiene modelo, perfil habilitado, límites, contrato, prompt (con «JSON» y «DATOS») y guion de prueba; los no listos no pueden registrarse; `unit_tester` sigue fuera |
| 6 | experiment no publica | 8 640 combinaciones de estado: ninguna ruta de analysis/experiment alcanza `unit`, `e2e`, `api`, `final_validator`, `gate_release` ni `release`; en el flujo real: gates solo PLAN y CIERRE, ningún nodo de `full`, **ningún** `commit/push/add/merge/apply…` de Git y la rama **no aparece en `origin`** |

## 4.8 Pruebas
**530 pruebas, todas OK** (445 antes de este punto, +85), ejecutadas en una **copia comprometida** del árbol (`scripts/verify_clean_copy.py`): en el árbol real, mientras `config/` tenga cambios sin commit,
3 pruebas de CLI que llegan hasta `bootstrap` se **omiten** (la integridad se niega a arrancar). Nuevas: `test_real_agents` (30), `test_graph_modes` (12), `test_cli_tasks` (16), `test_task_data` (24 con los topes), `test_migration_v5` (7), más ampliaciones de
`test_cli_run`, `test_config_integrity` (prompts) y `test_permissions`.
Defectos que encontraron las propias pruebas: (1) `prepare_worktree` usaba un hilo y la conexión SQLite no se comparte entre hilos (ahora síncrono); (2) `tasks list` dejaba la conexión abierta (en Windows bloquea el archivo); (3) `route_review` mandaba el modo `analysis`
a las ramas de pruebas (ahora todo modo distinto de `full` va a `gate_cierre`); (4) la tabla de confirmación partía los agentes en una terminal estrecha (ahora van en líneas propias); (5) en el arnés, `fake_claude` leía el prompt con cp1252 (corrompía los acentos).

## 4.9 Límites y pendientes
- **Primer run real sin hacer.** Lo no comprobado con agentes reales: que `--json-schema` con los cuatro esquemas reales se comporte como en la sonda, el costo real de cada agente (opus no tiene ninguna corrida medida) y `npm start` desde el worktree.
- La reserva de opus (0.80 USD) frente a un tope de tarea de 2.00 USD puede bloquear al reviewer si lo gastado antes supera 1.20 USD: la tarea falla con el motivo y decide la persona.
- `prepare_worktree` bloquea el bucle de eventos unos segundos (fetch + worktree); con 2 tareas simultáneas es aceptable.
- No hay comando de limpieza: los worktrees y ramas `orq/exp-*` quedan hasta que la persona los retire (`git worktree remove --force` está bloqueado por diseño).
- `config/` sin comprometer mientras la persona no haga el commit: `check`, `run` y `tasks create` se niegan a arrancar (es la integridad contra Git).

## 4.10 Primer run real: A1 (análisis, modo `analysis`) contra la verdad de referencia
Fuente: la revisión de la persona en GATE-PLAN (`gate show A1`) y su aprobación; el orquestador no calculó este cotejo, la **referencia** la verifiqué yo en el código antes del run (solo lectura): de las 8 plantillas con `<tbody`, 5 tienen `@for` y **ningún** `@empty`.

| Plantilla de referencia | Resultado del analista |
|---|---|
| `assigned-tests` | confirmada |
| `metria-pruebas-table` | confirmada |
| `metria-api` | confirmada |
| `comparativo` | **no verificada** |
| `resultados` | **no verificada** |

**3/5 confirmadas, 2/5 no verificadas, 0 falsos positivos** (no señaló ninguna plantilla que sí tuviera `@empty`).
Causa de las 2 no verificadas (según la revisión de la persona): el analista leyó `app.routes.ts` solo hasta la línea 79 y **supuso código muerto** sin verificarlo.
Acciones: (1) regla nueva en `config/prompts/analista.md`: «si una conclusión depende de un archivo, léelo completo; no descartes ni marques código como muerto sin verificarlo» (la regla es una instrucción, no una garantía: el siguiente análisis real mostrará si basta; **[supuesto]**);
(2) defecto menor de `gate show`: la vista previa del requerimiento intercalaba líneas vacías. Causa verificada en los bytes del `A1.md` guardado: `\n\n\n\n` donde el archivo fuente tenía un salto en blanco, es decir, el fuente traía `\r\r\n` y la lectura universal de Python convertía cada `\r` en un salto.
Corrección: `normalize_newlines` en `store_requirement` (CRLF, `\r\r\n` y `\r` suelto → un `\n`; `tasks create` lee los bytes crudos) y la vista previa omite las líneas vacías (cubre también el `A1` ya guardado, cuyo texto no se puede reescribir porque está atado a su SHA-256). Pruebas en `tests/test_requirement_newlines.py`.

## 4.11 Primer ciclo real completo: B1 (modo `experiment`, rama local `orq/exp-b1`)
Cerró en GATE-CIERRE y la persona lo aprobó (tarea `done`). Cuatro agentes reales: analista y UX (sonnet), implementer (sonnet) y reviewer (**opus**, primera corrida real con opus). Todos `ok`, sin denegaciones de permisos, sin reintentos.
Lo que comprobé yo en solo lectura (no lo que dijeron los agentes):
- **Diff del worktree** `_wt/metria-B1` (rama `orq/exp-b1`, sin commit): un solo archivo, `metria-assigned-tests.page.html`, **+2 líneas**: `} @empty {` y `<tr><td colspan="7" class="empty-cell">Sin pruebas asignadas para este filtro.</td></tr>`. Igual al patrón de Usuarios.
- **Nada publicado:** la rama no existe en ningún `origin/orq/*`; no hay commit en el worktree.
- La capa 3, el `npm run build` (exit 0) y el veredicto del reviewer (`approve`, sin hallazgos) son los que mostró `gate show B1` a la persona en GATE-CIERRE; el build lo ejecutó el orquestador.

**La duda del SCSS, de pregunta abierta a cerrada con evidencia** (leído de los logs de los runs):
1. El **analista** no afirmó que `.empty-cell` aplicara en esa página: lo declaró en `open_questions` («No confirmé que `.empty-cell` (`shared/metria-admin-table.scss:160`) se aplique en esta página») y en `approach` («pendiente de verificar»).
2. El **UX** la cerró con evidencia propia: «La página ya importa `metria-admin-table.scss` (`metria-assigned-tests.page.ts:25`), donde está definida `empty-cell`», más `colspan="7"` correcto (7 columnas, línea 76).
3. El **reviewer** la reverificó por su cuenta (mismo import, archivo de 145 líneas, sin cambios fuera del plan, TS ni SCSS).
Esto es lo que debe hacer el diseño: el agente que no verificó lo marca como pregunta abierta en vez de suponer (lo que sí falló en A1 con `comparativo` y `resultados`, §4.10) y otro rol independiente lo resuelve.
El implementer afirmó que los avisos del build (presupuestos de SCSS, `RouterLink`) no tienen relación con el cambio; el reviewer dijo que ya existían. **[supuesto]** ambas afirmaciones: el orquestador no ejecutó el build sobre la rama base para compararlos.

**Defecto de diseño visto en A1 (no en B1):** el primer análisis de A1 fue rechazado por el contrato (`approach` con **28** elementos, máximo **12**; el esquema que recibe el modelo va sin límites a propósito, §4.4) y el reintento automático lo corrigió. El contrato funcionó como se diseñó, pero la regla no estaba en el prompt: se trata en el plan de la Fase C.
**Pendiente de comprobar:** `npm start` desde el worktree (verificación visual) sigue sin probarse **[supuesto]**.

# Fase C: reservas por agente, concurrencia y límite de tasa
Plan aprobado por la persona (GATE-PLAN-ETAPA): reservas en vuelo **en memoria** (sin migración v6), C3.2 autorizado si C3.1 pasa completo, C4 incluido y C5 nueva. Criterio de la persona: la cuenta es empresarial; los topes (5 USD por tarea, 25 USD al día) son solo un freno contra ciclos.

## 4.12 C0-C2 Reservas por agente y en vuelo
**C0, recolector (`scripts/etapa7_calibracion.py`, solo lectura, `mode=ro`).** Por agente real calcula corridas con costo, máximo, p95, tokens y duración, y la reserva recomendada. Solo cuentan runs de tareas `analysis`/`experiment` (los únicos con agentes reales: los experimentos de etapas anteriores usaron otros perfiles y daban 71 corridas falsas del implementer en haiku, que la primera versión del script mostró y se descartaron) con estado ok/denied y costo > 0.
Datos reales de A1 y B1 (calibración, no criterio de gasto): analista sonnet 3 corridas (máx 0.176), UX sonnet 2 (máx 0.072), implementer sonnet 1 (máx 0.074), reviewer **opus** 1 (máx 0.154, diff de 2 líneas).
**C1, reserva por agente.** Regla: ceil(2 × máximo observado) **solo con ≥ 3 corridas**; si no, se mantiene la reserva conservadora del modelo. Resultado: **solo el analista cambia (0.40 → 0.36)** en `config/scheduler.toml` (`[spend.reserve_by_agent_usd]`). UX, implementer y reviewer (opus) siguen en 0.40/0.40/0.80 hasta tener muestra. `SpendGuard.reserve_for(modelo, agente)` usa la del agente si existe.
**C2, reservas en vuelo en memoria.** Hallazgo previo en el código: `check` solo sumaba costos ya registrados, así que con 2 tareas simultáneas ambas pasaban el freno a la vez. Ahora `reserve` (atómico: `check` + alta sin ningún `await`) y `release` (en `finally` del run, también ante error o cancelación) cuentan las reservas en los tres topes (tarea, ejecución, diario). Si el tope salta **solo** por runs de otros en vuelo (`transient`), `reserve_wait` espera a que alguno termine y reintenta; un tope real lanza `BudgetExceeded` sin crear un run.
Pruebas (`tests/test_spend_inflight.py`, 15): la segunda reserva se bloquea con un tope de ejecución ajustado; el tope por tarea solo cuenta lo de esa tarea; el diario cuenta todo; un tope real no es transitorio y manda sobre uno transitorio; una reserva que no cabe ni sola no espera; liberar es idempotente; el runner con 2 tareas simultáneas y un tope ajustado **espera sin fallar y nunca hay 2 reservas a la vez** (pico 1; sin tope ajustado, pico 2); liberación ante error de arranque y ante cancelación; y el script de calibración (la regla de 3 muestras, solo lectura, ignora runs `full` y errores).

## 4.13 C3 Concurrencia
C3.1, con `fake_claude` por el grafo de producción. `tests/test_concurrency_real.py` (7): 2 tareas de análisis simultáneas llegan a GATE-PLAN, cada una con su worktree y rama (`max_seen_running` = 2, 2 runs de agente en vuelo a la vez, sin errores); 3 tareas con límite 2 (nunca más de 2 a la vez, las 3 terminan); un tope ajustado hace que la segunda **espere en vez de fallar**; 2 experimentos que planean el mismo archivo se serializan por los bloqueos de archivos (uno sigue, el otro `waiting_lock`, y al cerrar el primero el segundo continúa); `prepare_worktree` con un fetch lento de 0.7 s no congela el bucle (el pulso del bucle nunca pasó de 0.4 s); y la cancelación a mitad deja los runs `cancelled`, sin reservas ni runs `running`.
**Defectos reales encontrados por estas pruebas (corregidos):**
1. **Carrera de Git:** al pasar `prepare_worktree` a un hilo, dos tareas del mismo repo hacían `git fetch` y `git worktree add` a la vez y una fallaba de forma intermitente. Ahora hay un candado por repo (`WorkspaceService._repo_lock`); la prueba falla (2 ≠ 1) si se quita.
2. **Cancelación con tareas huérfanas:** cancelar `Scheduler.run_until_idle` dejaba las tareas en curso corriendo, lanzando agentes y fallando contra la base cerrada. Ahora las cancela y espera al salir (`finally`); la tarea queda `running` y la recuperación la retoma.
3. **`prepare_worktree` bloqueaba el bucle** unos segundos (límite documentado en §4.9): ahora `aprepare` corre lo lento en un hilo y SQLite solo se toca en el hilo del bucle; si se cancela, el worktree ya creado se registra para reanudar.
**Sin comprobar con agentes reales:** dos `claude` simultáneos de verdad y los límites de tasa de la cuenta (C3.2, lo lanza la persona).

## 4.14 C4 Límites del contrato en el prompt del analista
En A1 el primer análisis se rechazó por `approach` con 28 elementos (máximo 12) y el reintento se cobró. `config/prompts/analista.md` ahora declara los límites (`summary` 1500, `approach` 12 con «AGRUPA», `plan_files` 10 con `path` 200 y `reason` 300, `risks` 10 con 400 y 300, `open_questions` y `out_of_scope` 10). `tests/test_prompt_limits.py` (4) se dirige por el contrato: cada límite del prompt debe coincidir con el de `contracts.py`, así no se desvían; el contrato sigue siendo la red de seguridad (28 elementos se rechazan).

## 4.15 C5 Limite de tasa
Detección (`runner/stream.py`) **[supuesto]**: nunca se capturó un rechazo real, solo un `rate_limit_event` con estado `allowed`; por eso se aceptan varias señales: evento con estado distinto de allowed/allowed_warning (con la hora de reinicio `resetsAt` si viene), HTTP 429/529 en el resultado con error, texto de límite/sobrecarga en un resultado con error, y stderr. Un error común o una mención en un resultado correcto NO cuentan.
Reintento (`ClaudeRunner.run`, política en `config/runner.toml` `[rate_limit]`: 4 intentos, 30 s × 2, techo 300 s): cada intento es un run propio, con su verificación de gasto y **sin reserva retenida durante la espera**; cancelar durante la espera no deja nada. Agotados, lanza `RateLimited` (**no** `AgentFailed`).
Grafo: el nodo lo convierte en `halt` + `rate_limited_node` → **HUMAN-INTERVENTION con el motivo** (y la hora de reinicio); **no** gasta los reintentos reviewer→implementer (`retries` queda igual y no se reinicia al aprobar), y al aprobar se **retoma ese mismo nodo** (analista, implementer o reviewer, con los bloqueos conservados). Sin plan todavía (analista), se pone un marcador con hash para que `gate show` y la decisión funcionen: **defecto encontrado por la prueba** (`gate show` fallaba con «Sin plan en el checkpoint»). Rechazar la intervención aborta la tarea sin lanzar más agentes.
Pruebas (`tests/test_rate_limit.py`, 20 con `fake_claude` simulando el rechazo en sus 4 formas): detección y falsos positivos (incluye el fixture real); política de espera y su validación; el runner reintenta con esperas [30, 60] y techo [30, 60, 100], cada intento queda como run, sin política hay un solo intento, un error ordinario no se reintenta, cancelar durante la espera; y el grafo en los 3 nodos con agente, el motivo en `gate show`, el contador de reintentos intacto, y un rechazo transitorio que la tarea ni nota.
**Limitación documentada:** el analista y el UX son un solo nodo; si el UX agota los intentos, al aprobar se repite también el análisis. La detección debe revisarse la primera vez que ocurra un rechazo real.

## 4.16 Pruebas de la Fase C y pendientes
**583 pruebas, todas OK** en la copia comprometida (`scripts/verify_clean_copy.py`): las 536 anteriores más 47 nuevas (`test_rate_limit` 20, `test_spend_inflight` 16, `test_concurrency_real` 7, `test_prompt_limits` 4).
Una primera corrida completa mostró 1 fallo intermitente (`test_cancelling_mid_run...`, solo bajo carga): un run quedaba `running` para siempre si la cancelación llegaba **justo mientras se creaba el proceso** de `claude`. Corregido en `runner.py` (el run queda `cancelled`) con una prueba determinista que falla sin la corrección.
Defectos reales encontrados por las pruebas de la fase: carrera de Git entre tareas del mismo repo, tareas huérfanas al cancelar el scheduler, `gate show` sin plan tras agotar los reintentos del analista y el run `running` por cancelación durante la creación del proceso.
**Pendiente (lo hace la persona):** C3.2 (dos análisis simultáneos reales, `docs/etapa7-tareas-de-prueba.md`), `npm start` en el worktree y ver un rechazo real por límite de tasa (el formato sigue siendo un **[supuesto]**).

## 4.17 C3.2 Concurrencia real: C1 (metria) y C2 (candidato), análisis simultáneos
Lanzadas por la persona con `orq run --real --tasks C1,C2` (confirmación tecleada en su consola). Requerimientos: `docs/requerimientos/c1-metria.md` y `c2-candidato.md` (listar los archivos de más de 300 líneas; la verdad de referencia la contó el asistente con `wc -l` ANTES del run).
**Evidencia del arnés (`domain.sqlite`, solo lectura; 4 runs, todos `ok`, exit 0, en worktrees `orq/exp-c1` y `orq/exp-c2`, tareas `done`):**
| Run | Inicio (UTC) | Fin |
|---|---|---|
| C2 analista | 20:30:52 | 20:31:51 |
| C1 analista | 20:31:01 | 20:31:45 |
| C1 ux_validator | 20:31:45 | 20:31:58 |
| C2 ux_validator | 20:31:51 | 20:32:06 |
Los intervalos se solapan: los dos analistas corrieron juntos 44 s (C1 dentro de C2) y los dos UX se solaparon 7 s; en ningún momento hubo más de 2 runs en vuelo, y los 4 agentes se repartieron en 2 repos con un worktree cada uno. Sin runs `running` huérfanos (la persona informó además cero errores del scheduler), y los repos reales solo tienen las ramas locales `orq/exp-a1/b1/c1/c2` (0 ramas `orq/*` en `origin`).
**Resultado contra la referencia** (reportado por la persona al cerrar las tareas en GATE-PLAN; el asistente aún no cotejó el texto del plan): C1 **7 archivos, máximo 941**; C2 **9 archivos, máximo 707**; coinciden con la referencia (§ criterio de `etapa7-tareas-de-prueba.md`). El UX detectó la inconsistencia «seis/siete» del analista de C1.
**Observación sobre límites de tasa:** los logs de C1/C2 traen 7 eventos `rate_limit_event` reales, todos con `status: "allowed"` (ventana de 5 h al 11-14 % de uso, de 7 días al 29 %; `overageStatus: rejected`, `org_level_disabled`, `isUsingOverage: false`). Confirma que el evento existe con ese campo `status`, que el detector ignora cuando es `allowed`. **Sigue sin capturarse un rechazo real**: su forma (`status` distinto de `allowed`) sigue siendo un **[supuesto]**.
**Cierra:** la concurrencia real con dos `claude` simultáneos (criterio 20) y la validación del candado de Git por repo en condiciones reales (dos repos distintos, sin carrera). **Sigue abierto:** `npm start` desde un worktree y un rechazo real por límite de tasa.
