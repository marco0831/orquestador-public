# Etapa 12: agentes de backend y devops (ADR 0039, propuesta)

Estado (2026-11-25): **PLAN**, sin código. Va después de la Etapa 11 y antes de la generalización.

## Decisiones del usuario (2026-11-25)
- Los agentes de backend y devops existen SIEMPRE (registrados y habilitados), aunque no se llamen.
- En este proyecto (<org>) backend e infra son **solo lectura**: solo se escriben cuando el usuario lo pide, por tarea
  (`--allow-write <ruta>` confirmado en consola real, atado al `plan_hash`, visible en GATE-PLAN; opción a).

## Hechos verificados
- `involve\involve ms\Backend`: 12 repos Spring Boot, Gradle Kotlin DSL, Java 25 (11 de 12 declaran `languageVersion = 25`).
- 8 en GitHub (`<org>/*`), 4 en GitLab (catalog, document, gateway, start). Hoy `gitlab` es remoto prohibido y la publicación es solo `gh`.
- 8 tienen `CLAUDE.md`, ninguno `AGENTS.md` → el runner debe inyectar también `CLAUDE.md` (Etapa 11 ya lo agrega al dossier).
- Todos tienen `Dockerfile`; 9 tienen `docker-compose.yml`.

## Modelo de repos (`repos.toml`)
- `kind = "frontend" | "backend" | "infra"` (define qué agentes se usan y qué preset de comandos aplica).
- `access = "read" | "write"`: los 3 frontends `write`; los repos de backend `read`. Con `read` el explorador/planificador los leen
  (contratos) y nadie escribe salvo `--allow-write` de esa tarea.

## Agentes nuevos
| Agente | Modelo | Herramientas | Escribe |
|---|---|---|---|
| backend_implementer | sonnet/medium | Read, Grep, Glob, Edit, Write, `Bash(./gradlew compileJava)` | `src/main/**` |
| backend_unit_tester | sonnet/low | igual + `Bash(./gradlew test)` | `src/test/**` |
| devops | sonnet/medium | Read, Grep, Glob, Edit, Write (sin Bash) | `Dockerfile`, `docker-compose*.yml`, `docker/**`, `entrypoint.sh`, `Jenkinsfile`, `scripts/*.sh`, `.github/workflows/**`, `k8s/**`, `helm/**` |
Reutilizados: explorador, analista (opus, sin herramientas), code_reviewer (opus, sin herramientas), release_manager.

- Evidencia del orquestador (no del agente): `./gradlew build -x test`, `./gradlew test`; devops: `docker compose config -q`
  y `actionlint` si están instalados (si no, se informa "sin validación automática" y no hay auto-cierre).
- Rutas protegidas nuevas para TODOS: `build.gradle.kts`, `settings.gradle.kts`, `gradle/**`, `gradlew*`, `gradle.properties`.
- Rutas de infra: protegidas para todos EXCEPTO `devops` (nuevo concepto `owned_paths` en `permissions.toml`).
- Lectura protegida (decidido 2026-11-25, criterio delegado): `**/application-*.yml|yaml|properties` (perfiles local/test),
  `**/bootstrap*.yml`, `**/*.pem`, `**/*.key`, `**/*.p12`, `**/*.jks`, `.env*`. `application.yml` SÍ se lee (secretos vía `${ENV}`).
  Evidencia: en 11 repos, `application-local.yml`/`application-test.yml` están en Git y tienen valores LITERALES en claves
  `password`, `client-secret`, `api-key`, `private-key` (valores no inspeccionados). La misma regla aplica al DOSSIER de la Etapa 11:
  el orquestador nunca lee una ruta protegida para armar contexto.

## ¿Cuándo entran?
1. Directo: tarea sobre un repo `kind=backend|infra`, o `--agent devops`.
2. Detectado: el planificador marca `needs_backend` / `needs_devops` con el contrato (endpoint, DTO, repo, archivo).
   En GATE-PLAN se PROPONE una tarea ligada; solo se crea si el usuario la aprueba con `--allow-write`. La tarea origen espera
   (`waiting_dependency`) hasta que la ligada llegue a GATE-CIERRE.

## Gates
- Tareas de backend/devops: GATE-PLAN **siempre humano** (`when_low_risk` no aplica). GATE-CIERRE de devops siempre humano.
- Repos en GitLab: cierran en GATE-CIERRE **sin publicar** (propuesta; pendiente de confirmar vs. agregar `glab`).

## Fase 0 (verificar antes de comprometer)
- S12a: ¿Claude Code en Windows ejecuta `./gradlew` (Git Bash) o requiere `gradlew.bat`? Define el patrón Bash exacto.
- S12b: ¿`./gradlew build` pasa en un worktree desde `origin/dev`? (bloqueo conocido: `core-starter` no publicado en mavenLocal).
- S12c: ¿`./gradlew test` necesita BD/Docker/Testcontainers? Si sí, `verify` no aplica en ese repo hasta preparar el ambiente.
- S12d: tiempo de build/test en worktree y uso de `~/.gradle` compartido (concurrencia con `max_concurrent_tasks = 2`).

## Decisiones (2026-11-25)
1. Los 12 repos de backend se declaran con `access = "read"` (incluye `involve-sb-core-starter`).
2. El usuario: "todo en GitHub". **Discrepancia verificada**: el `origin` LOCAL de catalog, document, gateway y start apunta a
   `gitlab.com/<org>/...`. No se cambia nada desde el orquestador; mientras `origin` no sea GitHub, esos repos no publican
   (regla de `forbidden_remotes`). Acción del usuario: `git remote set-url origin <url de GitHub>` si ya migraron.
3. `base_branch`: process y start están hoy en `main`, el resto en `dev` → confirmar la rama de integración de esos dos.
4. CI real = **Jenkins** (`Jenkinsfile` en 12 repos); no hay `.github/workflows` ni k8s/helm/terraform/nginx en Backend.
   Devops: GATE-PLAN y GATE-CIERRE siempre humanos (un `Jenkinsfile` ejecuta en el servidor de CI).
