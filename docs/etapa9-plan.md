# Etapa 9: plan (GATE-PLAN-ETAPA **APROBADO** el 2026-11-17 con ajustes: ver § Plan aprobado al final)

Estado: **solo plan, sin implementar**. Se redactó el 2026-11-17. Todo lo marcado **[por verificar]** se comprueba en la Fase 9.0 (solo lectura) antes de construir.

## Objetivo
Que una tarea `full` llegue a **GATE-RELEASE** y, SOLO con la aprobación tecleada de la persona, el orquestador haga **commit → push de `orq/*` → PR hacia `dev`** con `gh` (autenticado como `<gh-login>`), sin que ningún agente publique nada y sin que el orquestador pueda tocar `dev`, `main` ni forzar nada. Hoy: el nodo `release` es un stub que marca `done`; el GATE-RELEASE y su verificador cruzado (`release_check.py`) ya existen; `RepoManager.commit` y `RepoManager.push` existen (el push solo va a `refs/heads/orq/*` y exige upstream propio; el `GitGuard` bloquea `--force`, `+refspec`, borrado y cualquier destino fuera de `orq/*`).

## Lo que NO cambia (invariantes)
1. Los agentes no tienen `git`, `gh`, red ni MCP de publicación. Publicar lo hace **código del orquestador**, nunca un agente.
2. Solo un GATE-RELEASE aprobado por la persona (con la verificación cruzada de fila de `gates`, `plan_hash`, `decided_by`, `decided_at` posterior al último run del implementer) habilita `release`.
3. Push solo a `refs/heads/orq/<rama>`; nunca a `dev`/`main`; nunca `--force`. El PR se abre hacia `dev`; **el merge lo hace la persona** en GitHub.
4. `analysis`, `experiment` y `verify` siguen sin ruta a GATE-RELEASE (la prueba exhaustiva se mantiene y se amplía).

## Fases

### 9.0 Lectura (sin cambios)
- **gh:** `gh auth status`, versión, scopes del token (¿`repo`? ¿`workflow`?), `gh repo view` en cada repo con la cuenta `<gh-login>`, y que `gh pr create --dry-run`/`--help` exista en la versión instalada **[por verificar]**. Comprobar que el token NO permite más de lo necesario y documentarlo.
- **Protección de `dev`** en los 3 repos (`gh api repos/:o/:r/branches/dev/protection`): ¿exige PR, revisión, checks? Define qué puede pasar si algo sale mal **[por verificar]**.
- **Plantilla de PR / CODEOWNERS / checks requeridos** por repo.
- **Qué ejecuta hoy `release`**, `make_gate_release`, `Wiring.release_verifier`, y el estado de la bitácora `node_journal` para nodos con efecto externo (un push no es reejecutable igual que un build).
- Inventario de lo que ya cubren las pruebas de `GitGuard` y de `RepoManager.push`.

### 9.1 `release_manager` determinista (Python) + una redacción acotada
Dos partes, deliberadamente separadas:
- **Publicación (Python puro, sin modelo):** `ReleaseService` con tres pasos idempotentes y registrados en la bitácora: `commit` (ya existe), `push` (ya existe) y `open_pr` (nuevo). El `open_pr` ejecuta `gh pr create --base dev --head orq/<rama> --title <t> --body-file <archivo>` con argv fijo (sin shell), desde el worktree, **sin `--web`, sin `--draft=false` forzado**, y lee la URL del PR de la salida. Un `gh` fuera de esa forma exacta lo rechaza el mismo mecanismo que el `GitGuard` (lista blanca de subcomandos: solo `pr create`, `pr view`, `auth status`).
- **Redacción (haiku, opcional, solo texto):** título del commit y cuerpo del PR a partir del requerimiento, el plan y la evidencia del orquestador (sin diff completo, sin secretos). Salida con contrato estricto (`title` ≤ 72, `body`), perfil de solo lectura. **Condición:** el texto no decide nada; la persona lo ve completo en GATE-RELEASE antes de aprobar. Si prefieres cero modelo en la publicación, esta parte se omite y el texto lo arma una plantilla Python (decisión tuya, abajo).
- Registro: `release_manager` en `REAL_AGENTS`. Si lleva redacción con modelo entra como `MODEL_AGENTS` con las seis condiciones; si es plantilla pura, como `DETERMINISTIC_AGENTS` con las condiciones que le aplican.

### 9.2 Modo `full` real
- Añadir `"full"` a `modes` por repo en `repos.toml` (cambio de `config/` bajo integridad: commit de la persona), repo por repo, empezando por **staffpanel** (menor riesgo: 1 → 33 pruebas, sin E2E).
- `full` = `analista → UX → implementer → build → unit → e2e → api → reviewer → final_validator → GATE-RELEASE → release`. **Decisión de orden:** `full` hoy corre `unit/e2e/api` en paralelo DESPUÉS del reviewer, que es el mismo defecto que se corrigió en `verify` (V1). Propongo que `full` use el mismo orden que `verify` (pruebas secuenciales antes del reviewer) y comparta nodos, con `api` solo si el análisis marca `needs_api`. **[Decisión tuya]**.
- `final_validator` en `full` pasa a usar `decide_verify` (la misma decisión de Python con evidencia del orquestador) en vez del stub actual; el `unit` no ejecutado sigue siendo «no aprobado».
- `api_tester` sigue deshabilitado (Etapa 7 lo dejó sin credenciales): en `full`, `needs_api = true` hace que la tarea no se apruebe, igual que `needs_e2e` sin E2E.

### 9.3 GATE-RELEASE con evidencia completa
`gate show` de GATE-RELEASE muestra: diff completo, resultado de build/unit/e2e del orquestador (con conteos), **commits que se crearán** (mensaje exacto), **rama y remote destino**, **título y cuerpo exactos del PR**, base `dev`, y la advertencia «aprobar = commit + push + PR; NO es merge». Aprobar exige teclear el id de la tarea en una consola real (como `run --real`). Rechazar cancela sin efectos.

### 9.4 Seguridad y fallos
- **Nodo con efecto externo:** `release` se divide en pasos con bitácora propia (`committed`, `pushed`, `pr_opened`); tras un kill/reanudación **no repite** un paso ya hecho (comprueba con `git rev-parse`, `ls-remote` y `gh pr view --head`) y no abre un segundo PR.
- **Fallos parciales:** push OK y `gh` falla → la tarea queda en HUMAN-INTERVENTION con el motivo; reintentar solo repite lo pendiente. Sin `--force` jamás: si la rama remota existe y difiere, se detiene.
- **Secretos:** el cuerpo del PR y el mensaje de commit pasan por un filtro de secretos antes de salir (¿ya existe uno reutilizable en el orquestador? **[por verificar]** en 9.0; si no, se construye en 9.1); el `.orchestrator/` nunca se versiona (ya verificado antes y después de `add -A`).
- **gh:** variable `GH_TOKEN`/`GITHUB_TOKEN` saneada del entorno de los agentes (ya no tienen `gh`); el orquestador usa la sesión de `gh auth` de la persona. Un token con más scopes de los necesarios se documenta como riesgo.
- **Modelo de amenaza:** actualizar `docs/modelo-amenaza.md` («publicar no es cerrar» pasa a tener el camino real y sus controles) y un ADR.

### 9.5 Pruebas (sin tocar GitHub)
- `gh` falso (ejecutable de prueba que registra su argv y simula éxito/fallo) como `fake_claude`: se verifica argv exacto, ausencia de `--force`/`--web`/otros subcomandos, idempotencia tras kill en cada paso, y que sin GATE-RELEASE aprobado ni siquiera se invoca.
- Prueba exhaustiva ampliada: ninguna ruta de `analysis`/`experiment`/`verify` llega a `release`; ningún camino llama a `push` o `gh` sin pasar por GATE-RELEASE aprobado (se parchean `RepoManager.push` y el ejecutor de `gh` y se cuentan llamadas).
- Mutaciones: quitar la verificación cruzada, permitir `+refspec`, permitir otro destino, saltar la bitácora → cada una debe romper una prueba.
- Las seis condiciones de `REAL_AGENTS` para `release_manager`.

### 9.6 Primera publicación real
Una tarea `full` en **staffpanel** con el cambio más pequeño posible (por ejemplo, ampliar el spec de V1) y un PR hacia `dev` que **la persona revisa y mergea o cierra** en GitHub. Ahí se comprueba el flujo completo y se mide el costo. Solo entonces se habilita `full` en metria y candidato.

## Jira (parte de la Etapa 9 original, propuesta separada)
Comentar/transicionar tickets queda **fuera** de este plan (otro gate): requiere MCP de Atlassian habilitado explícitamente por agente (`strict_mcp_config`, ADR 0004) y una decisión sobre qué puede escribir. Propongo tratarlo como Etapa 9b, después de la primera publicación real.

## Criterios de salida de la Etapa 9
1. 9.0 documentada; 2. `release_manager` registrado con sus condiciones; 3. `full` real en staffpanel con GATE-RELEASE mostrando la evidencia completa; 4. pruebas con `gh` falso, mutaciones y exhaustiva ampliada en verde; 5. una publicación real de punta a punta con el merge hecho por la persona; 6. criterios bloqueantes de la etapa resueltos o listados.

## Decisiones que necesito de ti (antes de 9.0)
1. **Redacción del commit/PR:** ¿haiku con contrato y perfil de solo lectura, o plantilla Python sin modelo? (Recomiendo plantilla Python al inicio: cero superficie nueva; haiku después si hace falta.)
2. **Orden de `full`:** ¿mismo orden que `verify` (pruebas antes del reviewer, secuencial)? (Recomiendo sí.)
3. **PR como borrador:** ¿`gh pr create --draft` siempre? (Recomiendo sí: un borrador no pide revisión hasta que lo marques listo.)
4. **Primer repo para `full`:** staffpanel (recomendado).
5. **Jira:** ¿Etapa 9b separada? (Recomiendo sí.)
6. **Consola/identidad:** la aprobación de GATE-RELEASE exige consola real y tu usuario; ¿algo más (p. ej., un segundo factor o que el PR solo se abra si `gh auth` es `<gh-login>`)? (Recomiendo comprobar la cuenta antes de abrir el PR y abortar si no coincide.)


---

# Plan aprobado (2026-11-17, GATE-PLAN-ETAPA-9 con ajustes)

**Esta sección sustituye a las fases 9.0–9.6 de arriba** (se conservan como historial). Lectura de la Fase 0: `docs/etapa9-fase0.md`. Los commits los hace la persona; **nada con efecto en GitHub hasta 9.7**. Al cierre de CADA sub-etapa: tabla de checkpoints, `git diff --stat` y `git status --porcelain`, y se espera a la persona.

## Decisiones
1. Redacción del commit y del PR: **plantilla Python** (sin modelo; `release_manager` entra como agente determinista).
2. `full` **secuencial** como `verify` (pruebas antes del reviewer).
3. PR **siempre `--draft`**.
4. Primer repo: **staffpanel**.
5. **Prohibir `e2e/*` al implementer en capa 3**, separando `plan_files` por nodo: el `.e2e.ts` se asigna al `e2e_tester`; se ajusta el prompt del analista.
6. Protección de `dev`: la revisa la persona con un admin (**[pendiente de la persona]**; en 9.0 no se supone nada).
7. ntfy: solo `<id> <estado> [gate]`, sin Telegram, tema solo desde `ORQ_NTFY_TOPIC`, best effort.
8. Jira = Etapa 9b, después de 9.7.

## Ajustes
- **A)** (c) en versión M: snapshot inmutable de la evidencia al abrir cada gate (fuera del worktree, junto a los logs); `gate show` de un gate decidido lee el snapshot.
- **B)** `release_hash = sha256(HEAD sha + tree hash + rama + título + cuerpo exactos del PR)`: se muestra en GATE-RELEASE, se liga a la aprobación y se recalcula antes del push y antes de `gh pr create`; si difiere, se aborta sin publicar.
- **C)** `GhGuard`, antes de cualquier `gh pr create`: `gh api user --jq .login == <gh-login>` y que el slug de `origin` coincida con el repo de `repos.toml`. Si falla, aborta. (Hoy `repos.toml` no tiene campo de slug: se agrega, cambio de `config/` bajo integridad.)
- **D)** 9.6 soporta un `GH_TOKEN` fine-grained (3 repos; `contents:write` y `pull_requests:write`), entregado solo al proceso de release. Si la organización no los permite (**[pendiente de la persona]**), se documenta como riesgo aceptado en `docs/modelo-amenaza.md`.
- **E)** Estado real del PR #5 verificado en 9.0: **MERGED** el 2026-11-17T22:07:12Z, merge commit `7ff1695`.

## Sub-etapas (orden de ejecución)
| | Objetivo | Archivos | Pruebas | Checkpoint de cierre |
|---|---|---|---|---|
| **9.0** | Lectura restante y documentarla | `docs/etapa9-fase0.md`, este plan, criterios | — | Pendientes resueltos o listados como de la persona |
| **9.1** | (b) mensaje y comando exacto tras `gate approve`; (c) snapshot inmutable de evidencia y `gate show` de gates decididos; (g) precondición del upstream propio antes de abrir PR | `cli.py`, `gates_api.py`, `evidence.py`, `paths.py` | Una por punto; el snapshot no se puede sobrescribir | Suite en copia comprometida; sin efectos externos |
| **9.2** | (a) `orq wt retire`: guarda patch (y archivos sin seguimiento) antes de descartar, árbol limpio, sin `--force`, `branch -d`, canario | `git/repo_manager.py`, `cli.py`, `tests/test_wt_retire.py` | Repos temporales: sucio sin `--save-patch` se niega; patch restaurable; canario idéntico | Retiro real de un worktree desechable con canario idéntico |
| **9.3** | Notificaciones ntfy (`waiting_gate`, `done`, `failed`) | `notify.py`, `scheduler.py` | HTTP falso: contenido mínimo, sin tema = nada, un error no tumba al scheduler | Una notificación real con el tema de la persona |
| **9.4a** | `plan_files` por nodo: el `.e2e.ts` asignado al `e2e_tester`; capa 3 prohíbe `e2e/*` al implementer; prompt del analista | `agents/contracts.py`, `graph/nodes.py` (`plan_hash`), `graph/wiring.py`, `config/prompts/analista.md`, `config/prompts/e2e_tester.md` | Capa 3 por nodo; mutaciones; prueba de coherencia del prompt; el hash cubre ambas listas | Suite verde; el implementer no puede escribir en `e2e/` |
| **9.4b** | `full` real SIN publicar: secuencial como `verify`, nodos reales, `final_validator` con `decide_verify`, `needs_api` ⇒ no aprobado. `full` no se agrega a `repos.toml` todavía | `graph/routes.py`, `build.py`, `nodes.py`, `agents/nodes.py`, `graph/agents.py` | Exhaustiva de rutas ampliada; flujo con `fake_claude` hasta GATE-RELEASE sin publicar | `run --real` sigue rechazando `full` (falta `release_manager`) |
| **9.5** | GATE-RELEASE con evidencia completa y `release_hash` | `evidence.py`, `release_check.py`, `graph/gates.py` | Mutaciones: quitar el hash, alterar el diff tras el gate | El cambio posterior al gate falla; `gate show` muestra diff, commits, rama, título y cuerpo exactos y «NO es merge» |
| **9.6** | `ReleaseService` + `GhGuard` (ajustes C y D) + `release_manager` determinista (plantilla, `scrub_secrets`); `--draft` siempre | `release/service.py`, `git/gh_guard.py`, `config/repos.toml` (campo de slug), `graph/registry.py`, `docs/modelo-amenaza.md`, ADR | `gh` falso que registra argv; idempotencia tras kill en cada paso; sin gate aprobado ni se invoca; mutaciones (`+refspec`, otro destino, saltar bitácora, quitar cuenta, slug o filtro de secretos) | Suite y mutaciones verdes, **sin tocar GitHub** |
| **9.7** | Primera publicación real: V1 relanzada en `full` en staffpanel; PR borrador que la persona revisa y mergea o cierra | `config/repos.toml` (staffpanel `+full`, commit de la persona) | — | PR abierto de punta a punta, costo medido; `full` en metria y candidato solo después |

Tareas de producto (metria; no bloquean, corren como `verify`): (e) `role="group"` + `aria-label` en los `.chip-row`; (f) comentarios de los 2 specs E2E en inglés.

---

## 9.1: notas de cierre (2026-11-17)
- **(b)** `gate approve|reject` solo registra. El mensaje imprime el comando exacto: `orq run --real --tasks <id>` (`orq` es `~\.local\bin\orq.cmd`, fuera del repo; equivale a `python -m orquestador`).
- **(g)** `RepoManager.require_own_upstream`: precondición de todo push y, en 9.6, de `gh pr create`.
- **(c) v7 de `domain.sqlite`:** tabla `gate_evidence(gate_id PK → gates.id, path, sha256, bytes, created_at)` y dos triggers que abortan `UPDATE` y `DELETE`. Solo añade: las 5 tablas v2 quedan idénticas (conteos y digest, comprobado antes del `COMMIT`; si difieren, `ROLLBACK`).
  - El texto de la evidencia se congela al abrir el gate (`Scheduler._snapshot_gate`) en `<logs>\<tarea>\gate-<id>-<GATE>.evidence.txt`; se publica con `os.link` (no sobrescribe, nunca queda un archivo a medias). Si cae entre el archivo y la fila, la siguiente llamada registra el hash del archivo EXISTENTE sin reescribirlo.
  - `gate approve|reject` congela la evidencia que la persona está viendo ANTES de decidir (no-op si ya estaba): cubre un fallo del snapshot al abrir.
  - `gate show` de un gate decidido muestra decisión, quién, cuándo y el snapshot con su hash verificado. Estados: **OK**, **FALTA** (el archivo no está), **ALTERADO** (el hash no coincide; no se muestra el contenido) y `sin snapshot (gate anterior a v7)` (E1, V1, B1…: sin error).
- **Quién migra la base:** `init_db` migra con cualquiera de estos comandos, que **NO se deben correr antes del paso explícito**: `orq init-db`, `orq run` (con o sin `--real`/`--stub-nodes`), `orq tasks create`, `orq tasks list` y `orq gate show|approve|reject`. No tocan la base: `orq check`, `orq repos status`, `orq worktree list`, `orq memory`, `orq adr`, `orq migrate-data`. Las pruebas usan bases temporales.
- **Migración real (paso explícito de la persona, tras su commit):** `.venv\Scripts\python scripts\etapa9_migrate_real_v7.py --real` (sin argumentos no hace nada; `--db <copia>` ensaya sobre una copia). Toma el candado de instancia, respalda en `data\backup\domain.v6.*.sqlite` y verifica versión 7, conteos y digest iguales, integrity, foreign keys, triggers y que el respaldo sea copia fiel de la v6.

---

## 9.2: notas de cierre (2026-11-17/18) — `orq wt retire <ID> [--save-patch]`
- **Servicio:** `src/orquestador/wt_retire.py` (`RetireService.plan` solo lectura → confirmación → `execute`). CLI: `cmd_wt_retire`. Exige consola real y teclear el id **siempre** (también con el worktree limpio). No existe `--force`.
- **Precondiciones:** tarea en `done|failed|cancelled`, sin runs `running`, rama `orq/*`, y worktree bajo `worktrees_root` de `repos.toml` (`<WORKSPACE>\_wt`; ajuste A).
- **Limpio:** `unlink_node_modules` (junction primero) → `remove_worktree` (sin `--force`; git rechaza si algo está sucio) → `branch -d` (una rama con commits sin integrar se CONSERVA y se informa).
- **Sucio sin `--save-patch`:** se niega y lista los cambios; no toca nada (ni la junction).
- **Con `--save-patch`:** `logs\<tarea>\retire-<ts>.zip` (`tracked.patch` = `diff --binary HEAD` en bytes, `untracked/<ruta>`, `manifest.json`) + `.sha256` + `retire.jsonl` (solo agregar). Tope de **50 MB** (suma de los archivos sin seguimiento; si se supera, se niega y los lista con su tamaño; ajuste B). Se VERIFICA antes de descartar: el zip coincide con el manifiesto y con el worktree, y el patch se reaplica en un sandbox sobre la base `HEAD` reproduciendo cada archivo (texto comparado normalizando CRLF/LF, porque `core.autocrlf=true` reescribe fines de línea; binarios exactos). Solo entonces se descarta (`restore` por lotes de 50 + borrado en Python de los archivos ya archivados, con contención y sin enlaces) y se retira. Si algo falla, no se descarta nada y el archivo queda guardado.
- **Ignorados (ajuste C):** `.angular/cache`, `test-results` si están en `.gitignore`, `node_modules`... NO entran en el patch; se declara en la salida y en `retire.jsonl` (`ignored_excluded`) y el manifiesto lista cuáles eran.
- **Canario** de `node_modules` del checkout principal (entradas, junction, tamaño de `@angular/core/package.json`): se compara tras quitar la junction (antes de guardar o descartar) y al final; si cambia, aborta y avisa.
- **GitGuard (aprobado):** `diff --binary` (lectura); `restore` solo `--source=HEAD --staged --worktree -- <rutas>` o `--staged -- <rutas>` (rutas explícitas, nunca `.`, sin comodines, `..`, rutas absolutas ni `:`), solo en worktrees; `kind "sandbox"` con `init -q` y `apply --binary [--check] <parche del sandbox>`; `run_bytes` (sin decodificar). **`restore`, `init` y el sandbox solo se alcanzan con `GitGuard.retire_session()`**, que solo pide `wt_retire.py` (prueba: ningún otro módulo, ni `agents/` ni `graph/`, la usa; `guard.run` los rechaza). El sandbox (`<home>\tmp\retire`) va fuera de `microfronts\`, de los repos y de `_wt\` (se valida al construir el `RepoManager`) y se borra con Python en un `finally`.
- **Prueba real (`scripts/etapa9_retire_real.py --home <dir temporal>`):** worktree desechable de staffpanel (`create_worktree(do_fetch=False)`, sin red) y base temporal; sucio con un tracked, 2 sin seguimiento (texto y binario) y `test-results`; sin `--save-patch` se negó listando; con él se guardó, verificó, descartó y retiró; canario idéntico (336 entradas, `@angular/core/package.json` 2508 B); `_wt`, ramas `orq/*` y worktrees como antes; checkout principal intacto.
- **Límites conocidos:** estados de git no soportados (renombrados, copias, conflictos, cambios de tipo) se rechazan listándolos; un archivo sin seguimiento que sea enlace también; los submódulos no se contemplan; la comparación del reaplicado normaliza CRLF/LF en texto.

---

## 9.2 (ajustes posteriores) y 9.3: notas de cierre (2026-11-17/18)
- **`verify_clean_copy.py` ya no deja carpetas:** `shutil.rmtree(tmp, ignore_errors=True)` fallaba EN SILENCIO con los objetos de solo lectura de `.git` (Windows, `PermissionError`) y cada corrida dejaba un `%TEMP%\orq-clean-*` (19 acumuladas, borradas). Ahora `rmtree_force` (quita el solo-lectura y reintenta; avisa si aun así algo no se pudo borrar) en el `finally`. Prueba `tests/test_verify_clean_copy.py` con un `%TEMP%` privado: una corrida (buena o con un módulo inexistente) no deja ninguna carpeta; con el código viejo falla.
- **`wt retire`: `eol_normalized`.** Cuando el reaplicado en el sandbox solo coincide normalizando CRLF/LF (bytes distintos, texto igual), la ruta se registra en `retire.jsonl` (`eol_normalized: [...]`), en el resultado y en la salida de la CLI. Un binario se compara exacto: si difiere, falla la verificación y no se descarta nada.
- **9.3 ntfy (`src/orquestador/notify.py`):** el scheduler notifica al pasar a `waiting_gate` (con el nombre del gate), `done` y `failed` (también el `failed` por «repo no listo»). Texto `<id> <estado> [gate]`, p. ej. `E1 waiting_gate GATE-PLAN`; el id se sanea (`[A-Za-z0-9._-]`, máx. 40) y no lleva requerimiento, diff, rutas, repo ni costos.
  - El tema sale SOLO de `ORQ_NTFY_TOPIC` (sin ella, o inválida, no se hace nada y no queda error; nunca en `config/` ni en el repo: prueba). El servidor es un parámetro del constructor (por defecto `https://ntfy.sh`); no se lee de ninguna variable de entorno.
  - `urllib` de la stdlib, timeout de 5 s, en un hilo demonio: `notify()` vuelve de inmediato y un fallo solo va al log (`orquestador.notify`, sin el tema ni la URL). `Scheduler` envuelve la llamada en `try` y, al terminar, espera con tope de 6 s (`flush`) a los envíos en curso para no perder el `done` final. `run --stub-nodes` no notifica; `run --real` sí.
  - Pruebas con un servidor HTTP local falso (contenido exacto, sin tema no hay envío, timeout y error 500/conexión rechazada no tumban la tarea ni el scheduler, un `Notifier` que lanza tampoco) y una guarda que hace fallar cualquier conexión que no sea a loopback.
  - Prueba real (`scripts/etapa9_ntfy_probe.py`): UNA notificación «orq prueba 9.3», enviada el 2026-11-17 a las 23:22:53 hora local (05:22:53 UTC del 18), HTTP 200. **[pendiente de la persona]:** confirmar que le llegó.

---

## 9.4a: `plan_files` por dueño y capa 3 por delta (2026-11-18)
- **Dueño derivado de la ruta** (`src/orquestador/plan_owners.py::owner_of`), sin estado nuevo y sin tocar el `plan_hash`: `e2e/**` → e2e_tester (se evalúa ANTES que `*.spec.ts`: `e2e/x.spec.ts` es del e2e_tester), `*.spec.ts` → unit_tester, lo demás → implementer. `plan_files` del estado sigue siendo `list[str]`; la fórmula del hash es la de la Etapa 7, así que un gate abierto antes del cambio se valida igual (prueba con la fórmula literal). No hay v8.
- **Contrato:** `PlanFile.owner` (obligatorio en lo que emite el analista). Composición (`validate_plan_files`, antes del gate): el dueño declarado debe coincidir con el de la ruta (el caso de E1, `e2e/` asignado al implementer, y un `*.spec.ts` asignado al implementer se rechazan); `experiment` y `analysis` rechazan archivos de testers; un dueño e2e_tester exige `needs_e2e`. `render_plan` imprime `[dueño]` y ese texto lo cubre el `plan_hash`.
- **Capa 3 por DELTA (`graph/wiring.py::Layer3`, `graph/nodes.py`):** antes de cada run con escritura se toma la huella (sha256 del contenido de lo que difiere de HEAD); después, el delta de ESE run debe caer en los archivos de su dueño (implementer: los del plan que son suyos; unit_tester: `*.spec.ts`; e2e_tester: `e2e/**`). Lo que dejaron nodos anteriores no cuenta. Sin huella previa en un nodo con escritura es violación. La unión total (plan + `*.spec.ts` + `e2e/*`) sigue como segunda barrera; ahora es la misma para todos los nodos con escritura porque el worktree arrastra lo de los nodos anteriores.
- **Defecto previo confirmado con una prueba (antes de implementar):** en `verify`, el `request_changes` del reviewer devuelve la tarea al implementer con los specs y e2e de los testers ya en el worktree, y la capa 3 (unión con extra `[]`) lo detenía: `capa3 (implementer): cambio fuera del plan: e2e/a.e2e.ts; … src/a.spec.ts`. Corregido; la prueba queda como regresión.
- **Prompts** (`config/`, bajo integridad de Git: requieren commit antes de un `run --real`): analista (declara `owner`, reglas por dueño), implementer (no escribe pruebas), unit_tester y e2e_tester (reciben sus archivos asignados). `implementer_prompt` solo lista los archivos del implementer.
- **Limitación conocida:** en modo `full` los nodos `unit` y `e2e` corren en paralelo sobre el mismo worktree; hoy son stubs que no escriben. En 9.4b serán secuenciales (como `verify`), requisito para que el delta por run sea exacto.
- **Diagnóstico de las 51 tareas `running` de la base real:** ver el cierre de 9.4a (no modificado nada).

---

## 9.4b: `full` real SIN publicar (2026-11-18)
- **Secuencial como verify, sin ramas paralelas:** `analista → UX → GATE-PLAN → acquire_locks → implementer → build_check → verify_unit → verify_e2e → reviewer → final_validator → GATE-RELEASE → release`. Desaparecen los nodos `unit`, `e2e` y `api`, el `route` que devolvía la lista (`routes.py::route_review`) y el join (`build.py`). `full` reutiliza los nodos reales de verify (`verify_unit` y `verify_e2e`, con puerto por tarea) y el baseline de `npm test`; `TESTED_MODES = ("verify", "full")` (`routes.py`) decide qué modos corren las pruebas ANTES del reviewer. Un `request_changes` vuelve al implementer y repite build, unit y e2e. `AGENT_TO_NODE["api_tester"] = None` (no existe).
- **Dos nodos, una decisión:** `verify_final` (cierra en GATE-CIERRE) y `final_validator` (full, va a GATE-RELEASE) comparten `agents/verify.py::decide_verify`.
- **`needs_api` (defecto corregido):** HOY (antes de 9.4b) `verify` lo ignoraba: `needs_api` solo llegaba a `TaskState.api_applicable` (`agents/nodes.py:93`, `state.py:46`) y se imprimía en el plan (`contracts.py:214`); `decide_verify` nunca lo leía, así que una tarea `verify` con `needs_api` se aprobaba (la prueba escrita contra el código anterior falló con «verificación aprobada»). Ahora UNA regla dentro de `decide_verify`, para verify y full: `needs_api` ⇒ no aprobado, «api requerido pero api_tester no existe»; el GATE-PLAN muestra la ADVERTENCIA y el prompt del analista le pide no marcarlo.
- **`release` es un stub FAIL-CLOSED:** aprobar GATE-RELEASE deja la tarea en `failed` con «publicación no implementada (9.6); no se publicó nada» (nunca `done`); el espía de git no ve commit, push ni add. La evidencia de GATE-RELEASE es la de cierre (cambios reales, capa 3 recalculada, build, unit y e2e del orquestador, reviewer, diff) y termina diciendo que aprobar no publica. El resumen de memoria sigue escribiéndose tras verificar la capa 3 (como antes).
- **Registro:** `MODE_AGENTS["full"]` suma `e2e_tester`; `missing_agents("full") == {"release_manager"}` (con `e2e=False` también). `repos.toml` NO admite `full` (prueba) y `run --real` sigue rechazándolo: por el chequeo de modos del repo, y, aun si un repo lo admitiera, por falta de `release_manager`.
- **Capa 3 por delta (9.4a):** `NODE_OWNER` y `NODE_EXTRA_PATTERNS` pierden `unit` y `e2e`; en full cubre `implementer`, `verify_unit` y `verify_e2e` sin código nuevo.
- **Compatibilidad:** checkpoints reales (copia leída en solo lectura): solo A1, B1, C1, C2, E1 y V1, todos modos analysis/experiment/verify y `status=done`, sin escrituras pendientes; ninguna tarea con grafo `full` (las 51 fantasma, canceladas, no tienen checkpoint). Quitar `unit`, `e2e` y `api` no rompe nada.
- **Pruebas existentes migradas** (los flujos `full` ya no terminan en `done`; los nodos se llaman `verify_unit` y `verify_e2e`): `test_graph`, `test_graph_modes`, `test_kill_resume`, `test_node_journal`, `test_production_flow`, `test_verify_mode`, `test_locks`, `test_release_check`.

---

## 9.4c: rendimiento de la suite (2026-11-18)
**Medición (serie, copia comprometida, antes de cambiar nada):** 879 pruebas en **1291,6 s (21,5 min)**. Por categoría (intervalos medidos por prueba con prioridad git > procesos > esperas; son aproximaciones): `git` 960 s (74,6 %), procesos reales (fake_claude, CLI, scripts) 164 s (12,8 %), esperas en proceso (`sleep`) 22 s (1,7 %), resto (Python, SQLite, LangGraph) 140 s (10,9 %). Copia y arranque de `verify_clean_copy`: ~4 s (0,3 %). Cada proceso `git` cuesta 48-62 ms (`cmd /c exit` 35 ms, `python -c pass` 77 ms); una prueba típica de flujo lanza ~230 procesos. Antivirus: Bitdefender Endpoint Security (Defender en pasivo); crear 1000 archivos cuesta 0,62 s en %TEMP% y en la carpeta del proyecto, así que el cuello son los PROCESOS, no los archivos; la parte del antivirus en el coste de crear procesos es **[supuesto]** (no hay carpeta excluida con la que comparar).
**Implementado (sin cambiar comportamiento del orquestador, sin borrar ni omitir pruebas):**
- `scripts/run_tests.py`: suite completa en paralelo (`min(núcleos - 1, 8)` procesos; j=6 332 s, j=8 274 s, j=11 280-297 s: a partir de ~8 satura la creación de procesos). Unidad = clase; cada proceso con su `%TEMP%`, `ORQUESTADOR_HOME` (red de seguridad: ninguna prueba toca la base real) y rango de puertos (`ORQ_TEST_PORT_BASE`); grupo serial en `tests/suite_serial.json` (hoy vacío); verifica pruebas ejecutadas == descubiertas y que no queden carpetas `orq-*`. `scripts/verify_clean_copy.py` sin argumentos lo usa; `--runner --serial` da la ejecución en serie.
- Suite rápida: `run_tests.py --fast` = módulos afectados por los archivos cambiados (imports directos de las pruebas y sus ayudantes + `tests/fast_map.json` + búsqueda del nombre del archivo) + núcleo de humo. Humo: 125 pruebas en ~15 s; cambiar `notify.py`: 148 pruebas en ~16 s; cambiar `plan_owners.py` (lo importa `realkit`): 277 pruebas en ~190 s. No sustituye a la completa.
- `tests/gitkit.py::make_env`: plantilla de repos git construida una vez por proceso y copiada por prueba (1,5 s → 0,17 s por entorno).
- Esperas: reloj falso en `test_memory_store` (8 × `sleep(1,1)`), sondeo en `test_e2e_evidence` y en `test_recovery` (liberación del bloqueo del SO tras `taskkill`: era una FRAGILIDAD real bajo carga, apareció en una corrida paralela), y barrera de fake_claude (`FAKE_BARRIER_*`) en lugar de retardos arbitrarios (1,5 s / 0,3 s / 0,4 s) en tres pruebas de solape. Se conservan, por necesarias: retardos del servidor lento de `test_notify` (deben superar el timeout probado), `sleep` de `test_kill_resume`/`test_concurrency_real` (orquestan procesos hijos), el retardo de la prueba de tope de costo (necesita una ventana en la que un solape erróneo sería visible) y el de 30 s de la cancelación (el proceso debe seguir vivo para matarlo).
- `scripts/mutate.py`: mutaciones SOLO contra las pruebas que las cubren (obliga a declararlas, rechaza `tests`/`discover` o más de 8 módulos, restaura y comprueba el hash, borra el `.pyc` del archivo mutado: un `.pyc` viejo con mismo tamaño y mtime del mismo segundo podría dar una detección falsa).
**Resultado:** serie con plantilla 1003 s (antes 1291,6 s); paralelo 270-306 s en la copia comprometida (904 pruebas = 879 + 25 de las herramientas nuevas, todas verdes).
**Propuestas que cambian comportamiento (NO implementadas, decide la persona):** (1) `GitGuard._toplevel` (`git/guard.py:145`) lanza `git rev-parse --show-toplevel` antes de CADA comando guardado (~la mitad de los procesos git): memorizarlo por directorio ahorraría ~35 % del tiempo de git (estimado ~4-5 s de 13,6 s por prueba de flujo), pero esa comprobación es una defensa contra cambios de ubicación entre llamadas; (2) caché del `npm test` de base por SHA de `origin/dev` en `prepare_worktree` (no afecta a la suite, que usa npm falso; en uso real evita repetir el baseline, ahorro **[supuesto]** de minutos por tarea `verify`/`full`); (3) partir `ContractTests.test_an_invalid_output_never_passes...` (36 iteraciones en un solo método, ~90 s en serie; es la ruta crítica del paralelo) en métodos independientes.

### 9.4c (cierre): partición de `ContractTests` (2026-11-18)
- `test_an_invalid_output_never_passes_and_a_retry_is_charged` (1 método, 18 salidas inválidas = 6 agentes × 3 corrupciones, 2 comportamientos cada una, 36 kits) pasó a **36 métodos reales** generados por salida inválida y comportamiento (`..._never_passes_and_both_runs_are_charged` / `..._is_corrected_by_the_retry_and_the_reason_is_shown`), con las mismas aserciones. El módulo pasa de 31 a 66 pruebas (+35) y la suite de 904 a **941** (+35, +2 de las pruebas de partición por método del ejecutor).
- El ejecutor reparte por método las clases pesadas sin `setUpClass` (`SPLIT_S`); `--update-weights` fusiona. Medición honesta: con 8 procesos la suite completa tarda ~304 s, igual que antes (270-306 s): está limitada por el volumen de trabajo (~2400 s / 8), no por una ruta crítica; mi estimación de «~60 s menos» era errónea.

---

## 9.5: GATE-RELEASE con evidencia completa y `release_hash` (2026-11-18)
- **`release_hash`** (`src/orquestador/release_draft.py`): sha256 de campos con prefijo de longitud (`orq-release-v1`, `base_sha`, `árbol`, `rama`, `slug destino`, `rama base del PR`, `título`, `cuerpo`). `base_sha` = HEAD antes del commit de publicación (tras él, `HEAD^`: no cambia al commitear); árbol = el que tendrá el commit; slug = `slug` de `repos.toml` (campo opcional nuevo, validado `owner/repo`) o, si no está, derivado del remote SIN credenciales; rama base = `base_branch` de `repos.toml`. Un cambio en cualquiera de los ocho campos cambia el hash (prueba de sensibilidad por campo, incluidos slug y rama base).
- **Árbol con índice temporal** (`git/guard.py::TreeGit`, `RepoManager.would_commit_tree`): `read-tree HEAD` + `add -A` + `write-tree` con `GIT_INDEX_FILE` en el sandbox, solo en worktrees; el índice real no se toca (prueba por bytes). Prueba: el árbol == `HEAD^{tree}` tras un commit real con `add -A` en un worktree con ignorados, sin seguimiento, CRLF, binario y borrados, con `core.autocrlf` false y true. Solo `guard.py` y `repo_manager.py` pueden usar la sesión (prueba que escanea `src/`); los agentes no pueden ejecutar `read-tree`/`write-tree` ni elegir un índice.
- **Plantilla Python** de título (`<id>: <título>`, ≤ 72, también mensaje del único commit) y cuerpo (Resumen, Cambios con dueño, Verificación del orquestador, Trazabilidad, leyenda de borrador): determinista, sin fechas ni rutas, `scrub_secrets`, `@` neutralizado (una mención notificaría a una persona), SIN el requerimiento.
- **GATE-RELEASE** muestra el bloque `RELEASE` (hash, base, árbol, rama, remote, slug y su origen, rama base, commit y mensaje exactos, título y cuerpo exactos, «esto abre un PR en BORRADOR; NO es merge») antes del diff. `gate approve` exige teclear el `release_hash[:8]` (no el del plan), rechaza si el hash en vivo difiere del del snapshot y sin calculador no se puede aprobar. El snapshot v7 contiene el hash; **no hace falta v8**: el hash aprobado es el `release_hash:` del snapshot inmutable (fila + triggers), y si el archivo falta, está alterado o hay líneas que imitan el hash, el release aborta.
- **Recálculo y aborto** (`src/orquestador/release_flow.py`): el `release_verifier` del GATE-RELEASE recalcula el hash tras `interrupt()`; el nodo `release` lo recalcula de nuevo y `ReleaseFlow.run` lo recalcula ANTES del commit, del push y de `gh pr create` (pasos inyectables; los reales llegan en 9.6; sin pasos, falla cerrado «publicación no implementada»). Tras el commit se exige además un solo commit sobre la base aprobada, mensaje == título y worktree limpio. Si el aborto ocurre DESPUÉS del push, el resultado dice «RAMA PUBLICADA SIN PR» e indica la rama, el remote y el slug, y el procedimiento exacto: (1) `git -C "<repo>" push <remote> --delete <rama>` o (2) revisar con `orq gate show <id>` y crear una tarea nueva (`orq tasks create ... --id <id>-2 --requirement-file ...`) cuyo GATE-RELEASE calcula el hash del estado actual (las dos las hace la persona).
- **Cableado:** `Wiring.release_flow` (obligatorio con agentes reales), `attach_release` (lo usa `build_production` y `real_kit`), `make_release_verifier(extra=)`, `show_gate/decide/make_evidence_builder` reciben el calculador, `run --real` y `gate` usan un `RepoManager` con sandbox.
- **Pruebas** (`tests/test_release_hash.py`, 50 + las de `run_tests`): hash, plantilla, árbol temporal, borrador, snapshot, aprobación, verificación, ejecución con pasos falsos (orden, aborto antes del commit, entre commit y push, tras el push), integración con el grafo real (`real_kit`). 30 mutaciones con `scripts/mutate.py` (cada una contra sus pruebas): todas detectadas; una sobrevivió (la rama base entraba también por el cuerpo) y se cubrió con una prueba directa del hash.
- **Hallazgo:** la comprobación «exactamente 1 commit» era vacua (con `base = HEAD^` siempre da 1); ahora compara contra la base aprobada.

---

## Modo autónomo (2026-11-18): paso 1, sandbox único por operación
- `src/orquestador/sandbox.py::operation_sandbox(kind)`: cada operación (`run --real`, `gate show|approve|reject`, `wt retire`) usa una subcarpeta propia `<tmp>/sandbox/<kind>-<aleatorio>` (`mkdtemp`), borrada SIEMPRE en un `finally` (también con archivos de solo lectura de `.git`). `cli._repo_manager(sandbox_root=None)` ya no fija una carpeta compartida; `cli._repo_manager_session(kind)` da un `RepoManager` con sandbox único. Dos operaciones simultáneas no comparten carpeta (prueba con dos cálculos del árbol hipotético en hilos y con sesiones anidadas).
- **Defecto de 9.5 corregido de paso:** el snapshot que `run --real` toma al abrir GATE-RELEASE usaba `make_evidence_builder(conn, rm.guard)` SIN el calculador del release_hash, así que el snapshot real no habría llevado el hash y el release habría abortado siempre. Ahora usa `ReleaseFlow(conn, rm).draft_for_gate` (prueba por inspección del código de `_run_scheduler`; los flujos de `real_kit` ya lo hacían bien).

---

## 9.6 (modo autónomo): ReleaseService + GhGuard + release_manager determinista
**Fase 0 / plan (dentro del diseño pre-aprobado; sin GitHub real, sin base real, sin v8, sin tocar `config/`):**
- **`git/gh_guard.py` (`GhGuard`)**, única vía a `gh` (prueba que escanea `src/`): tres formas de argv exactas (`api user --jq .login`; `pr view <orq/rama> --repo <slug> --json ...`; `pr create --repo <slug> --base <base> --head <orq/rama> --draft --title <t> --body-file <f>`); prohibidos merge/edit/close/ready/comment, otro `gh api`, `--web`, `--dry-run`, `--fill*`, `--body`, otro `--repo`/`--base`/`--head`. **Desviación de forma:** `gh pr view` no tiene `--head` (comprobado con `--help`, sin efectos): la rama va posicional. Token: `GH_TOKEN` solo al proceso `gh` de la publicación; el resto de `GH_*`/`GITHUB_*` se elimina.
- **`release_service.py` (`ReleaseService`)** = los pasos reales de `ReleaseFlow`: `commit` (`RepoManager.commit`, título como mensaje), `push` (`RepoManager.push`, solo `orq/*`) y `open_pr` (`gh pr create --draft`). Idempotentes (estado real: `rev-parse`, `ls-remote`, `gh pr view`), cada paso en la bitácora (`release:<paso>`). Antes de `gh pr create`: cuenta == `<gh-login>`, slug == el del remote `origin`, upstream propio y release_hash recalculado. `ReleaseFlow.run` reanuda desde «antes del commit» o «ya commiteado» (tras una caída).
- **`GitGuard`:** `ls-remote <remote permitido> refs/heads/orq/<rama>` (solo lectura) para la idempotencia del push.
- **Registro:** `release_manager` en `DETERMINISTIC_AGENTS`; `missing_agents("full") == ∅` (con y sin e2e). `full` sigue SIN estar en `repos.toml` (9.7, tuyo): lo único que hoy impide `run --real` en `full`.
- **Cableado:** `build_production` (con agentes reales) usa `ReleaseService`; `real_kit` deja los pasos en `None` (fail-closed) salvo en las pruebas de la publicación.
- **Pruebas:** `tests/test_gh_guard.py` (17) y `tests/test_release_service.py` (19), con `tests/fake_gh.py` (registra argv y token; simula `api user`, `pr view`, `pr create`) y el remoto bare local de `make_env`: nada toca GitHub. Incluyen caídas entre cada paso (commit, push, PR creado) sin duplicar nada.
- **Docs:** `docs/modelo-amenaza.md` § 1.6 (camino de publicación y riesgo aceptado del token del keyring) y `docs/pendientes-persona.md`.

---

## Backlog Etapa 10a (después de 9.7): TUI con Textual
Una interfaz de terminal (Textual) para operar el orquestador sin memorizar comandos, **sin cambiar el modelo de seguridad**:
- Ver **tareas** (estado, modo, repo, rama, worktree), **costos** (por tarea, por run, topes) y los **logs** de cada run (filtrables).
- Ver la **evidencia** de cada gate (la misma de `gate show`, incluido el bloque RELEASE y el `release_hash`) y el **snapshot inmutable** de los gates decididos.
- **Aprobar/rechazar gates conservando el modelo actual:** consola real (TTY) y el hash tecleado (los 8 primeros caracteres del `plan_hash`; en GATE-RELEASE, del `release_hash`), con la misma verificación (`decide`); ninguna acción con efecto fuera de lo que hoy permiten `gate approve|reject`, `run --real` y `wt retire`.
- Ver el estado del scheduler, las notificaciones enviadas y la bitácora de nodos (incluidos los pasos `release:*`).
- Condiciones: solo lectura salvo las decisiones de gate; nada de comandos de Git/`gh` desde la TUI; pruebas con el arnés de Textual (sin red) y sin tocar la base real.

### 9.6 (ajuste previo a 9.7): consulta de PR con `gh pr list`
- `GhGuard` y `ReleaseService` sustituyen `gh pr view <rama> --repo <slug> --json ...` por `gh pr list --repo <slug> --head <rama> --state all --json number,url,isDraft,state,headRefName --limit 5` (flags comprobados con `gh pr list --help`, sin efectos; `pr view` queda prohibido). «Sin PR» = lista VACÍA; un error de `gh`, una salida que no es JSON/lista o un PR de otra rama es un error y aborta (nunca «sin PR»). Si la lista trae más de un PR de la rama, el release aborta y NO crea otro; con uno solo, se reutiliza únicamente si es un borrador abierto. Tras crear, la lista debe traer exactamente uno y ser borrador. La lista ya no trae la rama base (`baseRefName`): el destino lo fija el propio `gh pr create --base` del guard.

---

## 9.7: primera publicación real (2026-11-19)
**Publicación (evidencia de solo lectura, comprobada el 2026-11-19 con `gh pr view 1`):**
- PR **#1** en `<org>/involve-ng-staffpanel`: base `dev`, cabeza `orq/exp-v1f`, autor `<gh-login>`, estado **MERGED** (`mergedAt` 2026-11-19T03:22:23Z). Lo hizo la persona. Al consultarlo ya no era borrador (`isDraft: false`); no comprobé cuándo cambió.
- Título publicado: `V1F: V1F specs vacancy-display util`. Duplicaba el id; el punto 5 de esta sub-etapa lo corrige, pero el PR se abrió antes.
- Tarea `V1F` en `domain.sqlite` (solo lectura): repo `staffpanel`, modo `full`, estado `done`, 5 runs, **costo total 0,5217 USD** (code_reviewer 0,1851; unit_tester 0,1257; analista 0,0793; ux_validator 0,0664; frontend_implementer 0,0652). Gates: GATE-PLAN `approved`, GATE-RELEASE `approved`. Sin GATE-CIERRE (no aplica en `full`).
- **Salida de `orq wt retire V1F`: PENDIENTE de pegar** (el encargo llegó con el marcador `<PEGA AQUÍ>`). Verificación independiente: `orq worktree list` no muestra ningún worktree de V1F; staffpanel solo tiene el checkout principal (`1819e92`).
- `config/repos.toml` (commit `cc2c7bd`): staffpanel admite `full` y `slug`. Metria y candidato siguen sin `full`.

**Correcciones posteriores a la publicación (con prueba cada una):**
1. **Defecto de seguridad (texto del gate):** el texto de GATE-RELEASE decía que la publicación no estaba implementada y que aprobar no publica nada. Era falso desde 9.6. Ahora depende del cableado real: `make_evidence_builder(..., publishes=...)`, con `publishes = flow.steps is not None`. Con pasos, dice «aprobar ABRE un PR en BORRADOR (commit + push + PR); NO es merge»; sin pasos, dice que aprobar NO publica (fail-closed). `gate` y el snapshot usan el mismo cableado que `run --real` (`cli._release_steps`). Pruebas: `test_the_gate_text_says_what_approving_does_with_the_real_release_steps_or_without_them`.
2. **Ayuda de `tasks create --mode full`:** ya no dice «aún no real».
3. **Advertencia del implementer:** compara solo con los archivos de su dueño (`plan_owners.files_of(..., IMPLEMENTER)`). Los cambios de unit_tester y e2e_tester no disparan la advertencia. Función pura `implementer_mismatch`. Prueba: `test_the_implementer_warning_ignores_the_files_of_the_testers`.
4. **Tabla de `run`:** muestra el detalle de las tareas `done` («PR en borrador abierto: <URL>»). El scheduler guarda `details[tarea]` al terminar (antes solo guardaba errores). Prueba: `test_a_done_task_keeps_its_final_detail_for_the_run_table`.
5. **Título del PR:** si el título de la tarea ya empieza por el id (seguido de no alfanumérico), no se antepone. `V1F: specs` → `V1F: specs`; `V1FX foo` → `V1F: V1FX foo`. Prueba: `test_the_pr_title_does_not_repeat_the_task_id`.

**Pruebas:** módulos afectados (`test_release_hash`, `test_scheduler`, `test_full_real`) en verde tras ajustar tres pruebas a los textos y al modo `full` del 9.7. Suite completa (`scripts/run_tests.py`, 2026-11-19): **1043 pruebas OK** en 421,7 s, exit 0. La primera corrida dio 5 fallos (3 pruebas que describían el estado previo al 9.7 y 2 `ERROR` por el parámetro nuevo de `make_evidence_builder` en un fake); se corrigieron y la segunda corrida completa pasó.

**Auditoría (`AUDITORIA_TECNICA.md`):** el H2 (snapshot de GATE-RELEASE sin `release_hash` en `run --real`) ya estaba corregido en `8da1301` cuando se cerró el informe.

**Siguiente etapa:** 10a (TUI con Textual), ver el backlog arriba. Sin commit: los cambios de esta sub-etapa quedan en el árbol de trabajo para que la persona revise y confirme.

---

## Backlog (pendiente tras la Etapa 9)
- **Caso límite del texto de GATE-RELEASE (9.7):** una tarea de un run con `--stub-nodes` que queda pendiente en GATE-RELEASE, vista con `gate show` desde un proceso con pasos reales, muestra el texto de publicación real («aprobar ABRE un PR en BORRADOR»), y aprobarla termina en `failed` (la tarea stub no tiene pasos de release). El snapshot de ese gate (congelado al abrirse) sí dice la verdad. Corrección propuesta: que el texto en vivo use el mismo `publishes` con el que se abrió el gate (guardado en la tarea o en la evidencia) en vez del cableado del proceso que lo muestra.

---

## Etapa 10a: estado (2026-11-19)
- **10a.1** (`0f17fb9`): TUI de solo lectura (`orq tui`): tareas, evidencia congelada con verificación (VERIFICADO / ALTERADO / FALTA), logs acotados, costos del día (misma cuenta que los topes) y worktrees. Base con `mode=ro`, sin crear ni migrar.
- **10a.1b** (`b26284e`): `decide_gate` transaccional (`BEGIN IMMEDIATE`, relectura del gate, `rowcount == 1`, `busy_timeout` explícito). Es la corrección del análisis de aprobar durante un run.
- **10a.2** (`9a589b5`): `gate_flow.py` (presentar → congelar → decidir) compartido por la CLI y la TUI. La CLI conserva sus prompts y mensajes. TUI: `a`/`r` abren la pantalla de decisión, con prefijo de 8 caracteres (o `RECHAZAR`), paso de confirmación (Enter/Esc) y, en GATE-RELEASE, release_hash completo, destino, ramas y «PR EN BORRADOR; NO es merge». Presentación y decisión corren en workers. Consola real al arrancar y al decidir; sin ella, solo lectura. El pegado en el campo se ignora como freno de uso, no como garantía (`docs/modelo-amenaza.md` § 1.7).
- **Verificación:** suite completa 1082 pruebas OK. Mutaciones de 10a.1 (quitar `mode=ro`, activar markup, escribir desde una vista) y de 10a.2 (a–g, `scripts/mutants/tui_10a2.py`): todas detectadas.
- **10a.3 / 10a.3b:** GATE-CIERRE ligado a huella de estado (v8, `gate_fingerprints`), con fail-closed. **Cierre completo de la Etapa 10a, con evidencia, migración v8 y siguientes pasos: `docs/etapa10a-cierre.md`** (fuente vigente; esta lista de «siguientes pasos» queda superada por la de ese documento). La prueba manual de la TUI en consola real sigue PENDIENTE.

### Siguientes pasos propuestos (sin implementar)
1. **Habilitar `full` en metria y candidato.** Es un cambio de `config/` bajo integridad, y lo hace la persona. Primero hay que probar `full` en staffpanel de punta a punta (ya hecho con V1F, 9.7) y revisar el GATE-RELEASE completo en cada repo. No se propone sin esa evidencia.
2. **Caché del baseline por SHA.** Medir antes de implementar: cuánto tarda el `npm test` de baseline por tarea y cuántas veces se repite el mismo SHA de `origin/dev`. Si el coste es despreciable, no se implementa.
3. **Tareas de producto pendientes en metria.** Pendiente: la lista la define la persona; no se incluye aquí.

### Pendientes conocidos fuera de 10a
- Error de limpieza intermitente en `tests.test_cli_run.CliRunTests.test_real_run_also_takes_the_instance_lock_first` bajo carga paralela (el `orchestrator.lock` sigue abierto al borrar el directorio). Aislado pasa 2 de 2; no investigado.
- `AUDITORIA_TECNICA.md` fue borrada por la persona y no se usa como fuente.
