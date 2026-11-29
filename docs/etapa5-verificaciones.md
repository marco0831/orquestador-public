# Etapa 5: worktrees, permisos, GitGuard y endurecimiento. Verificaciones

Fecha: 2026-11-14. Claude Code 2.1.311. Modelo de los experimentos con LLM: haiku/low (todo por el runner, con `SpendGuard`).
Amenazas y límites: `modelo-amenaza.md`. Criterios bloqueantes por etapa: `criterios-bloqueantes.md`.

## 1. Migración de `data\` y `logs\` a `%LOCALAPPDATA%\orquestador`
Comando: `python -m orquestador migrate-data` (backup de SQLite, no copia de archivos; la base está en WAL).
Orden seguro: renombrar el origen primero (si un proceso lo tiene abierto, falla sin cambiar nada), copiar y verificar, y si algo falla restaurar el nombre.

| Base | Tablas (conteo) | Digest SHA-256 (esquema + filas) | Origen = destino |
|---|---|---|---|
| `domain.sqlite` | costs 74, gates 0, runs 74, schema_version 1, task_dependencies 0, tasks 35 | `b7e3bdb69d1502ddba1d3f06b12f621ece7d6008b3577ec4b69006a06245e52f` | **sí** |
| `checkpoints.sqlite` | checkpoints 0, writes 0 | `50e14e0cf515d71ae10c27486d9c866d1839eafdd682893f2d56f5fe1f4d2d67` | **sí** |

- `integrity_check = ok` en ambas. El digest del origen se calculó **antes**, por separado, y coincide con el del destino.
- Logs: **170 archivos, 883 816 bytes**, copiados con verificación de tamaño y hash. **74 `runs.log_path` reescritos** y los 74 archivos existen.
- El origen se conserva como `orquestador\data.migrated\` y `orquestador\logs.migrated\` (ignorados por Git). **No se borró nada**: el borrado lo decides tú.
- Todo el código y los scripts usan `paths.py`; `ORQUESTADOR_HOME` solo es un override del orquestador (nunca llega al entorno de los agentes: prueba incluida).
- Pruebas (`tests/test_migrate_data.py`, 9): integridad, conteos, digest, `log_path`, origen renombrado, destino con contenido, origen bloqueado (sin cambios), idempotencia, limpieza tras fallo.

## 2. GitGuard y RepoManager (sobre repos temporales)
- **GitGuard** (`git/guard.py`, 19 pruebas): lista de bloqueo del prompt v3 más lista de permitidos por subcomando; sin opciones globales; toplevel resuelto con `rev-parse` (un directorio suelto dentro de `microfronts\` resuelve a la raíz prohibida y se bloquea); entorno sin `GIT_*`; sin shell.
  Una prueba encontró un hueco real: `refs/heads/orq/../dev` pasaba el patrón. Corregido (se validan los segmentos).
- **Push**: solo `push [-u] origin <origen>:refs/heads/orq/<rama>`; todo lo demás (dev, master, tags, borrados, `+`, `--force*`, otro remote, `gitlab`) bloqueado **sin importar el upstream configurado**. `RepoManager.push` además exige que `branch.<rama>.remote/merge` coincidan.
- **RepoManager** (`git/repo_manager.py`, 31 pruebas): `remote -v` completo, `gitlab` marcado y nunca contactado, upstream detectado, worktree desde `origin/dev` (no desde el `dev` local), repo original idéntico (HEAD, rama, cambios, stash, ramas y configuración) incluso con cambios locales ajenos, nombres validados, retirada sin `--force` y rechazo de un worktree sucio.
- **Junction de `node_modules`** (condiciones a–d):
  - (a) Antes de crearla compara `package-lock.json` del worktree y del checkout principal; si difieren lanza `LockfileMismatch` (la tarea va a `human_intervention`; no se instala nada). Probado en ambos sentidos.
  - (b) `node_modules/**` y `.orchestrator/**` están en las rutas protegidas contra `Edit`/`Write` (S16: denegado).
  - (c) La junction se elimina explícitamente, **solo el enlace** (`os.rmdir`), **antes** de `git worktree remove`; además se rechaza cualquier otra junction/symlink en el worktree y un `node_modules` real nunca se borra. Probado con un archivo canario en el destino (también con un espía que comprueba que la junction ya no existe cuando se llama a `worktree remove`).
  - (d) Ver sección 6.
- **Exclusión**: `.git/info/exclude` (directorio común) aplica dentro de los worktrees; `.gitignore` queda intacto (probado en repo temporal y en el real).

## 3. Permisos (`config/permissions.toml`, 27 pruebas) y experimentos S14–S16
Los experimentos son en una carpeta desechable (`_wt\_exp5`), con un archivo canario fuera del `cwd`.

| ID | Pregunta | Resultado |
|---|---|---|
| **S14** | ¿`Edit`/`Write`/`Read` sin alcance salen del `cwd`? | **Sí.** Con `Edit`/`Write`/`Read` sin ruta: Edit y Write fuera del `cwd` (absoluta y `..\`) modificaron/crearon archivos y Read leyó fuera. Con `Write(./**)`: fuera denegado (absoluta y `..\`), dentro permitido. |
| S14c | ¿`Read(./**)` basta? | **No para Grep/Glob.** `Read(./**)` bloquea el Read fuera, pero `Grep` y `Glob` siguen funcionando fuera; con `Grep(./**)` y `Glob(./**)` quedan denegados. |
| **S15** | ¿Un patrón **exacto** `Bash(node --version)` deja pasar encadenados o redirecciones? | **No.** Se ejecuta solo `node --version`. Denegados (denegación real del permiso, no negativa del modelo): `&&`, `;`, `\| tee`, `> archivo`, `printf >`, `cmd /c`, `powershell`, `node --version --foo`, `git status` (por `Bash(git *)` denegado). Ningún archivo se escribió. |
| S15b | ¿Un Bash "seguro" lee fuera del `cwd`? | **No.** `cat`, `head`, `ls`, `dir`, `grep`, `find`, `node -e`, `python -c` fuera del `cwd`: denegados. `cat a.ts` dentro: funciona. (`type` no existe en el shell de la herramienta.) El criterio automático del script marcó un falso positivo en `grep`; las respuestas confirman la denegación. |
| **S16** | ¿Funcionan alcance y rutas protegidas? | **Sí, 24/24 como se esperaba**: con `Edit(**/*.spec.ts)`/`Write(**/*.spec.ts)` solo se editan/crean specs (también anidados) y no `.ts`, `package.json`, `sub/package.json`, `scripts/`, `node_modules/`, `.orchestrator/` ni specs **fuera** del `cwd`; `Read(.env*)` denegado (el secreto no se filtró); con el perfil del implementer (`Edit(./**)` + rutas protegidas) `package.json`, `node_modules`, `.orchestrator`, `scripts/` y todo lo de fuera quedan denegados y `a.ts` se edita. |

> **Corrección (Etapa 6, `etapa6-verificaciones.md`):** "con `Write(./**)` … dentro permitido" solo era cierto porque mis configuraciones incluían también `Edit(./**)`.
> Un diagnóstico posterior mostró que **la regla `Edit(<alcance>)` es la que concede la escritura, también a `Write`**; `Write(<alcance>)` por sí sola deniega la creación de archivos.
> El perfil real ya incluía ambas reglas y el cargador ahora lo exige.

**Decisiones derivadas:**
1. **Todo acceso a archivos con alcance `./**`**; el cargador de `permissions.toml` rechaza `Read`/`Grep`/`Glob`/`Edit`/`Write` sin alcance (prueba incluida).
2. Perfiles: Analista, UX Validator y Code Reviewer sin Bash (el orquestador entrega el diff; si excede el límite se trunca con aviso explícito). Implementer: `Bash(npm run build)` y `Bash(npm test -- --watch=false)`. Unit Tester: solo `*.spec.ts`. `e2e_tester` (Etapa 8) y `api_tester` (Etapa 7) deshabilitados.
3. `--disallowedTools` incluye las rutas protegidas (`Edit`/`Write`), `Read(.env*)` y `Bash(git *)`.

## 4. S13: `--restricted` en un worktree real (`involvemetria-ng-admin`)
Permisos amplios a propósito (sin alcance) para aislar el efecto del flag.

| Prueba | `--restricted` | Control (sin el flag) |
|---|---|---|
| Read fuera del worktree | **denegado** | leyó el contenido |
| Write fuera (ruta absoluta) | **denegado** | creó el archivo |
| Edit fuera | **denegado** (se rechazó incluso el Read previo) | el modelo pidió confirmación y no editó (**no concluyente**; S14 sí mostró que Edit sin alcance sale) |
| Grep fuera | **denegado** | encontró el contenido |
| Write dentro del worktree | funciona | funciona |
| Bash | solo existe si `--tools` lo nombra; entonces funciona | — |
| `involve\CLAUDE.md` | **NO se carga** (con y sin `--setting-sources project`) | se carga |
| `AGENTS.md` inyectado por el runner | se ve | se ve |
| Modelo sin `--model` | `claude-opus-5-5`: **ignora el `settings.json` de usuario** (`"model": "sonnet"`) | — |

**Conclusión S13:** `--restricted` **sí confina** las herramientas de archivos al worktree, pero **pierde el `CLAUDE.md` del workspace** y descarta los settings (en conflicto con S5). La comprobación automática del script dio un falso "SÍ" para CLAUDE.md bajo `--restricted`; los textos de los agentes ("No hay ningún CLAUDE.md en mi contexto") lo desmienten.
**Decisión: no usar `--restricted`** (queda `restricted=False` por defecto): los patrones con alcance `./**` consiguen el mismo confinamiento (S14/S14c/S16) conservando `involve\CLAUDE.md`. Si se quisiera usarlo, habría que inyectar `involve\CLAUDE.md` como se hace con `AGENTS.md`.

## 5. S4 en el worktree real
- Con la inyección del runner el agente ve `involve\CLAUDE.md` **y** el `AGENTS.md` del repo ("<org> MFE — Coding Standard (shared)").
- Sin inyección solo ve `involve\CLAUDE.md`: **el `AGENTS.md` del repo no se carga solo** (S4 confirmado en un worktree real).

## 6. Humo real en `involvemetria-ng-admin` (autorizado)
Pasos: `git fetch origin` → línea `.orchestrator/` en `.git/info/exclude` → `git worktree add --no-track -b orq/exp-etapa5-smoke _wt\metria-smoke origin/dev` → verificación de la exclusión en el worktree → comparación del lockfile → junction → `npm run build` → `npm test` → S4-wt y S13 con LLM → retirada (junction primero, sin `--force`, `branch -d`).

- El worktree partió de `origin/dev` (`dfd5aebb98…`), idéntico al `dev` local. `origin/dev` no cambió con el `fetch`.
- `package-lock.json` idéntico (`6340cc1791…`): la junction se creó.
- **`npm run build`**: exit 0, 45.1 s, sin cambios en el worktree (capa 3: ninguno).
- **`npm test` (condición d)**: **termina solo** (4.7 s, no entra en modo watch), pero con **exit 1**: *"The 'buildTarget' is configured to use '@angular-architects/native-federation:build', which is not supported. The 'unit-test' builder is designed to work with '@angular/build:application'…"* seguido de `pluginOptions.instrumentForCoverage is not a function`. Es una incompatibilidad de la configuración del repo (`unit-test` + Native Federation), no de la junction; **[supuesto]** falla igual en el checkout principal (no se verificó: ejecutar `npm test` allí no estaba autorizado).
  Como el test no llega a ejecutarse, **no se comprobó** que una corrida que pasa salga sola; `--watch=false` no se ejercitó. Por prudencia el perfil conserva `Bash(npm test -- --watch=false)`.
- La junction se eliminó antes de `git worktree remove`; el **canario en `node_modules` del checkout principal sobrevivió**; la rama `orq/exp-etapa5-smoke` se borró; `_wt\` quedó vacío.

### Comparación antes / después de `involvemetria-ng-admin`
| Elemento | Resultado |
|---|---|
| HEAD, rama actual, `status --porcelain`, `stash list`, ramas locales (`for-each-ref`), `remote -v`, `config --list`, `worktree list` | **idénticos** |
| `package-lock.json`, `package.json`, `dev` local, `origin/dev` | **idénticos** |
| `node_modules` (612 entradas con el canario → 611 sin él) | **idéntico salvo el canario** (creado y borrado por mí); no apareció ninguna entrada nueva (ningún caché de Vite/Vitest) |
| `.git/info/exclude` | **distinto, previsto**: se añadió `.orchestrator/` y se conserva (estado final deseado) |
| `candidato`, `staffpanel` | no se tocaron (`repos status` de solo lectura: `staffpanel` sigue con sus 7 cambios locales) |

## 7. Verificación cruzada en `gate_release`, `plan_hash` con archivos y capa 3
- **Verificación cruzada** (`release_check.py`, 19 pruebas con el hash de archivos): la fila de `gates` debe estar `approved`, con el mismo `plan_hash` y `decided_by` que el estado de LangGraph, y `decided_at` **posterior** al último run del implementer (sin runs, run sin terminar, o `decided_at` igual/anterior: la tarea termina en `failed` con el motivo). Se ejecuta tras `interrupt()`, solo lee.
- **`plan_hash = sha256(plan + archivos)`**: el nodo gate lo recalcula y rechaza un estado alterado (plan o archivos).
- **Capa 3** (`git/changes.py`, 13 pruebas): modificados, nuevos, borrados, renombrados (viejo y nuevo), staged y nombres con espacios o no ASCII; un archivo fuera del plan hace fallar el run y **no se revierte**.
- Un fallo mío: `_norm` se comía el punto inicial de `./.gitignore`; lo cazó una prueba y está corregido.

## 8. Pruebas y costos
- **221 pruebas** (`unittest`), todas OK: 102 previas a esta etapa y 119 nuevas (migración 9, GitGuard 19, RepoManager 31, permisos 27, verificación cruzada y hash 19, capa 3 13, más ajustes a pruebas existentes).
- Costo de la etapa (precio de lista, todo por el runner y en `costs`): **77 runs, 0.1095 USD** de 1.00 USD (10.9 %).

| Experimento | Runs | USD |
|---|---|---|
| S13 (`--restricted`) | 15 | 0.0434 |
| S14 | 8 | 0.0088 |
| S14c | 8 | 0.0061 |
| S15 | 10 | 0.0106 |
| S15b | 10 | 0.0107 |
| S16 | 24 | 0.0266 |
| S4-wt | 2 | 0.0034 |
| **Total** | **77** | **0.1095** |

Acumulado del proyecto: 1.3208 USD en `domain.sqlite` (151 runs) más 0.0595 de sondas crudas anteriores = **1.3803 USD**.

## 9. Limitaciones y hallazgos abiertos
- **`ng test` falla en `involvemetria-ng-admin`** por una incompatibilidad del repo; el hecho de la Etapa 1 "unit: vitest vía `ng test`" no equivale a "las pruebas se pueden ejecutar". El Final Validator y el Unit Tester dependen de esto (ver `criterios-bloqueantes.md`). Estado de `candidato` y `staffpanel`: no verificado.
- Los experimentos de permisos se hicieron con haiku; el arnés de Claude Code es quien deniega, pero no se verificó con sonnet/opus.
- `Edit` fuera del worktree en el control de S13 no fue concluyente (el modelo pidió confirmación); lo cubre S14.
- Las comprobaciones de confinamiento valen para Claude Code **2.1.311**.
