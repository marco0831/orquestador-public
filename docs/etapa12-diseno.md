# Etapa 12 — Diseño: agentes de backend y devops (ADR 0041, propuesta)

Estado (2026-11-28): **DISEÑO APROBADO (G2)**, sin código. Base: `docs/etapa12-plan.md` (decisiones del 2026-11-25) y
`docs/etapa12-fase0.md` (verificaciones S12a–S12e).

## Principio
El grafo NO cambia de forma. Cada repo declara su `kind` y un **preset de stack** decide qué agente ocupa cada rol y qué comandos
autoritativos ejecuta el orquestador. Así el mismo flujo `analista → GATE-PLAN → implementer → build_check → verify_unit → reviewer →
verify_final → GATE-CIERRE` sirve para front y back, y la generalización (presets `angular-npm`, `spring-gradle`) queda adelantada.

## 1. Configuración
### `repos.toml` (campos nuevos, con valores por defecto compatibles)
- `kind = "frontend" | "backend"` (defecto `frontend`). `infra` no se crea: en Backend no hay repos de infra; los archivos de infra
  viven dentro de cada servicio y los atiende `devops` por `owned_paths`.
- `access = "write" | "read"` (defecto `write` para no romper los 3 frontends). Los 12 de backend (incluido core-starter) = `read`.
- `stack = "angular-npm" | "spring-gradle"` (defecto `angular-npm`).
- Backend: `modes = ["analysis", "experiment", "verify"]` (sin `full`: nunca publica en esta etapa), `e2e = false`.
### `config/stacks.toml` (nuevo, bajo integridad de Git)
| clave | angular-npm | spring-gradle |
|---|---|---|
| `implementer` | `frontend_implementer` | `backend_implementer` |
| `unit_tester` | `unit_tester` | `backend_unit_tester` |
| `build` | `npm run build` | `./gradlew --no-daemon build -x test` |
| `unit` | `npm test -- --watch=false` | `./gradlew --no-daemon test` |
| `prepare` | junction de `node_modules` | verificar `involve-sb-core-starter` en `~/.m2`; si falta, `publishToMavenLocal` desde su worktree |
| `test_report` | conteo de Karma/Jest | XML JUnit de `build/test-results/test` (tests, skipped, failures, errors) |

### `permissions.toml`
- Agentes nuevos (SIEMPRE registrados):
  - `backend_implementer` (sonnet/medium): Read, Grep, Glob, Edit, Write, `Bash(./gradlew --no-daemon compileJava)`; escribe `src/main/**`.
  - `backend_unit_tester` (sonnet/low): igual + `Bash(./gradlew --no-daemon test)`; escribe `src/test/**`.
  - `devops` (sonnet/medium): Read, Grep, Glob, Edit, Write, sin Bash; escribe solo sus `owned_paths`.
- `protected_paths` para todos: `build.gradle.kts`, `settings.gradle.kts`, `gradle/**`, `gradlew*`, `gradle.properties`.
- `owned_paths` (concepto nuevo): rutas protegidas para todos SALVO su dueño. `devops`: `Dockerfile`, `docker-compose*.yml`,
  `docker/**`, `entrypoint.sh`, `Jenkinsfile`, `scripts/*.sh`, `.github/workflows/**`, `k8s/**`, `helm/**`.
- `protected_read_paths` (también para dossier y contexto del revisor): `**/application-*.yml|yaml|properties`, `**/bootstrap*.yml`,
  `**/*.pem`, `**/*.key`, `**/*.p12`, `**/*.jks`, `.env*`. `application.yml` sí se lee.

## 2. Escritura en repos `read` (opción a)
- `orq tasks create … --allow-write <ruta-del-repo>` (y en `jira take`): solo en consola real (no en modo chat), tecleando el `short`
  del repo. Se guarda en la tarea y entra en el `plan_hash` → GATE-PLAN lo muestra en una línea propia («ESCRIBE EN BACKEND: …»).
- Sin `--allow-write`, una tarea en repo `read` solo admite `analysis`. El GitGuard rechaza commit en un repo `read` sin permiso.

## 3. Flujo por rol (sin nodos nuevos)
- `prepare_worktree`: igual (worktree desde `origin/<base_branch>`), más el `prepare` del stack.
- `analista`: igual; el explorador ya lee Java. El prompt recibe el `stack` para que el plan use `src/main`/`src/test`.
- `implementer`: lanza el agente del stack con `plan_files` filtrados por dueño (`src/main/**` → backend_implementer).
- `build_check` y `verify_unit`: el orquestador ejecuta los comandos del stack (S12e: la evidencia la corre el orquestador, el
  agente usa `./gradlew` solo para iterar). `verify_e2e`: no aplica en backend.
- Evidencia de pruebas de backend: `tests/skipped/failures/errors` del XML JUnit. **Pruebas omitidas no cuentan como verdes**:
  si `skipped > 0`, GATE-CIERRE `when_green` NO se auto-aprueba y la evidencia dice «N omitidas (¿Docker abajo?)».
- `reviewer`: igual (sin herramientas). CLAUDE.md del repo ya entra en el contexto (los repos de backend no tienen AGENTS.md).
- `verify_final`: igual, con el conteo de omitidas.

## 4. Tareas ligadas (front → back)
- El analista puede marcar `needs_backend` (repo, endpoint/DTO, archivos) o `needs_devops` (repo, archivo).
- GATE-PLAN de la tarea de front lo muestra como PROPUESTA. No se crea nada solo: la persona corre
  `orq tasks create --linked-to <id> --repo <backend> --allow-write …`. La tarea de front pasa a `waiting_dependency` y se
  reanuda cuando la ligada llega a GATE-CIERRE aprobado.
- Implementado (F5, variante aprobada SIN estado nuevo, `src/orquestador/linked.py`): `task_dependencies` (origen depende de la ligada) +
  `blocked`. `blocked` con dependencias sin cumplir y ninguna mala = en espera (no terminal; `orq ls` dice «esperando <id>»); vuelve a
  `pending` cuando todas tienen GATE-CIERRE aprobado o están `done`. Origen en `waiting_gate`: conserva su estado y su gate (decidible),
  pero un approve no se reanuda hasta cumplir las dependencias (un reject sí). Origen `running`/`waiting_lock`: no se interrumpe; espera
  en su siguiente gate. Dependencia `failed`/`cancelled`: la origen no avanza y queda en intervención humana (mensaje en consola y
  `orq ls`); no se abre un gate HUMAN-INTERVENTION real porque ese gate vive dentro del grafo.

## 5. Gates
- Repos `kind=backend` y tareas con `devops`: GATE-PLAN siempre humano (`when_low_risk` no aplica). GATE-CIERRE de `devops`
  siempre humano. GATE-RELEASE no existe para backend en esta etapa (sin `full`).

## 6. Fases de implementación (cada una con pruebas y checkpoint)
1. **F1 config**: `kind`/`access`/`stack` en repos.toml + `stacks.toml` + carga y validación; 12 repos backend `read`. Sin agentes.
2. **F2 permisos**: perfiles de los 3 agentes, `owned_paths`, rutas protegidas nuevas; pruebas de coherencia.
3. **F3 flujo backend**: preset `spring-gradle` en build/unit (XML JUnit, omitidas), `prepare` de core-starter, agentes en
   `REAL_AGENTS` con las seis condiciones (fake_claude); `--allow-write` + GitGuard.
4. **F4 devops** en tareas sobre repos backend (owned_paths; validación `docker compose config -q` si está disponible).
5. **F5 tareas ligadas** (`needs_backend`/`needs_devops`, `waiting_dependency`).
6. **F6 aceptación**: 1 tarea real `verify` en un servicio (sin publicar) y ADR 0041.

## Decisiones del usuario (2026-11-28) — diseño APROBADO (G2)
1. `base_branch = "dev"` para los 12 repos (incluidos process y start).
2. El usuario: «el remote de todos está en GitHub». **Discrepancia verificada [V] el 2026-11-28**: el `origin` LOCAL de catalog,
   document, gateway y start sigue apuntando a `gitlab.com/<org>/involverh/involve/...` (process sí está en GitHub). Se
   registran los 12 con `access = "read"`; el orquestador no cambia remotes. Acción del usuario en esos 4:
   `git remote set-url origin https://github.com/<org>/<repo>.git`. Mientras no cambie, `forbidden_remotes = ["gitlab"]`
   impide cualquier push (no afecta esta etapa: backend no publica).
3. Docker: se EXIGE para `verify` de backend. El `prepare` del stack comprueba `docker info`; si no responde, la tarea no avanza
   a implementación (error claro: «levanta Docker Desktop»). Con Docker arriba, `skipped > 0` sigue sin contar como verde.
4. F6 en `involve-candidate-sb-back`.
