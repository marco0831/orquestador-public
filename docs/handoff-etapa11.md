# Handoff: orquestador — Etapa 11 en curso y plan de generalización (2026-11-27)

Contexto para continuar en Claude Code. Repo: `<WORKSPACE>\orquestador`, rama `feat/etapa11-opus-piensa`
(tracking `origin` = github.com/<gh-login>/orquestador). Disciplina del usuario: plan antes de código, checkpoints explícitos, nada de supuestos
como hechos, respuestas directas y con evidencia. Commits/push los corre el usuario en su consola (mensaje en
`%LOCALAPPDATA%\orquestador\tmp\commit-*.txt`); nunca commitear `estado/`, `suite.txt`, `grafo.md`.
Pruebas: `.venv\Scripts\python scripts\run_tests.py` (completa, paralela, ~6 min) o `--fast`; NO usar `unittest discover` serial (se cuelga).

## Objetivo general
1. Etapa 11 — "Opus solo piensa" (ADR 0038). En curso.
2. Etapa 12 — agentes de backend y devops (plan en `docs/etapa12-plan.md`; su ADR será la **0041**: la 0039 ya se usó para topes de gasto y la 0040 para el cierre de la Etapa 11).
3. Generalizar el orquestador para compartirlo (cualquier persona y SO) y publicarlo en github.com/Marquito3108/orquestador (repo vacío
   que ESPERA hasta terminar la generalización; publicar con historial nuevo, sin el actual).

## Estado de commits
- `85771fb` 11.1 — `context_only` en LaunchSpec/AgentProfile; `build_command` lanza `--tools ""` sin `--allowedTools` + `CONTEXT_ONLY_DENY`.
- `7cdf8d9` 11.2 — agente `explorador` (sonnet/low, Read/Grep/Glob, pre-gate) DENTRO del nodo `analista`; `agents/dossier.py` (el orquestador
  lee los rangos: `clean_path`, dentro del worktree, sin `protected_read`/.git/node_modules/.orchestrator, líneas `L<n>| `, tope 40k,
  CLAUDE.md incluido); analista opus/medium `context_only`; `needs_context` con UNA vuelta extra, lo restante va a `open_questions`;
  reserva calibrada del analista retirada; `test_dossier.py`, `test_explorer_flow.py`; `test_notify.CliWiringTests` corregida (fallaba desde 10b).
- `622a10c` 11.3 (hecho por el usuario fuera de esta sesión) — sin topes de gasto por tarea ni diarios; aviso diario 200 USD (ADR 0039).
- **Sin commit** (listo): límite de requerimiento 8000 → 40000 (`requirements.py`, help de `cli.py`, `tests/test_jira_text.py`).
  Mensaje: `commit-req-40k.txt`. Antes: `run_tests.py tests.test_jira_text tests.test_task_data tests.test_cli_tasks`.

## Evidencia clave
- S11 (`docs/etapa11-fase0.md`, `scripts/etapa11_s11.py`, Claude Code 2.1.326): `--tools ""` deja solo `StructuredOutput` (es la salida de
  `--json-schema`, no cuenta como herramienta). Solo `--disallowedTools` FALLA (16 herramientas no integradas y usó ToolSearch→Read).
  Con `--setting-sources project` (producción ya lo usa) no se cargan plugins/skills del usuario; quedan 6 agentes y 5 plugins builtin.
- Costo real SCRUM-4377-b antes de GATE-PLAN: **1.62 USD** (explorador 0.218+0.077, analista opus 0.451+0.453+0.372, ux 0.047) vs ~0.18
  histórico con sonnet (~9x, no 2x). Causa: salida de opus 13–14k tokens/llamada (razonamiento), 3 llamadas (vuelta needs_context + revisión UX).
  El explorador dio 19 archivos con 1 rango cada uno → el analista pidió más líneas.
- Suite en Linux: requiere shims de `mklink`/`taskkill`; fallas residuales son preexistentes (rutas C:\ de repos.toml, LOCALAPPDATA,
  `test_release_hash` intermitente por timestamps al segundo).

## PENDIENTE — decisión del usuario (siguiente paso)
Bajar costo de opus (propuesto **a + b**, medir con la misma tarea):
- a) analista opus effort `low` (opus permitido, effort high prohibido).
- b) dossier: archivo ≤400 líneas completo aunque pidan rangos; prompt del explorador con rangos más amplios.
- c) `ux_apply` minor→major para evitar la 3.ª llamada a opus.
Luego: **Fase 3** = `code_reviewer` `context_only` (diff + plan + AGENTS.md/CLAUDE.md + contenido completo post-cambio de plan_files, tope
~80k; si algo se trunca, no aprueba). Hoy el reviewer usa 5 herramientas (0.311 USD). **Fase 4** = 3 tareas reales y aceptar ADR 0038.
GATE-RELEASE de SCRUM-4377-b pendiente (decide el usuario; observación: botón aria-disabled sin estilo `.is-disabled`).

## Etapa 12 (backend + devops) — decisiones tomadas
- Agentes SIEMPRE registrados aunque no se llamen: `backend_implementer` (sonnet/medium, `src/main/**`, `Bash(./gradlew compileJava)`),
  `backend_unit_tester` (sonnet/low, `src/test/**`, `Bash(./gradlew test)`), `devops` (sonnet/medium, sin Bash; dueño de Dockerfile,
  docker-compose*, docker/**, entrypoint.sh, Jenkinsfile, scripts/*.sh, .github/workflows/**, k8s/**, helm/**). CI real = Jenkins.
- Los 12 repos Spring Boot (Gradle KTS, Java 25) en `involve\involve ms\Backend` son `access = "read"`; escribir solo con permiso POR TAREA
  (`--allow-write <ruta>` confirmado en consola real, atado al plan_hash, visible en GATE-PLAN) = "opción a". Gates de backend/devops siempre humanos.
- El usuario: "todo en GitHub", pero el origin LOCAL de catalog, document, gateway, start apunta a gitlab.com → no publican hasta `git remote set-url`.
  process y start están en `main` (confirmar base_branch).
- Lectura protegida (criterio delegado): `**/application-*.yml|yaml|properties`, `bootstrap*.yml`, `*.pem|*.key|*.p12|*.jks`, `.env*`
  (en 11 repos `application-local/test.yml` están en Git con valores literales en password/client-secret/api-key/private-key).
- Build files protegidos para todos: build.gradle.kts, settings.gradle.kts, gradle/**, gradlew*, gradle.properties.
- Fase 0 por verificar: `./gradlew` vs `gradlew.bat` desde Claude Code en Windows; build en worktree (core-starter en mavenLocal);
  si `gradlew test` necesita BD/Docker; tiempos y caché `~/.gradle`.
- Planificador marca `needs_backend`/`needs_devops` → tarea ligada propuesta en GATE-PLAN; la de front espera.

## Generalización (después de 11 y 12) — decisiones
- Para cualquier persona y SO. Se queda LangGraph + SQLite (NO Postgres/pgvector).
- Fases: 1) config fuera del repo (`ORQ_CONFIG`/platformdirs, su propio repo git para la integridad) + `orq config migrate` + pruebas con
  fixtures (no el repos.toml real); 2) repos.toml v2 (`kind`, `access`, `read_only`, `forbidden`, `push_branch`, `commands`); 3) presets de
  stack (`angular-npm`, `spring-gradle`; frontend_*/backend_* se unen en implementer/unit_tester); 4) identidad en config (gh login hoy fijo
  `<gh-login>` en `git/gh_guard.py`, `PUSH_BRANCH="dev"`, remotes, jira host/email/cloud_id/prefijo `SCRUM-`/labels) + `orq init` + `orq doctor`;
  5) empaquetado (`[project.scripts] orq`, reemplaza `orq.cmd`) y repo limpio.
- Portabilidad: `msvcrt`→fcntl, DPAPI→keyring, `mklink /J`→symlink o instalar deps, `taskkill`→kill de árbol, separadores `\`, `%LOCALAPPDATA%`;
  `validated_version` exacta → solo aviso salvo `strict`.
- Carpetas de solo lectura: nadie escribe salvo que el usuario lo pida por tarea (opción a).
