# Propuesta: operar el kit de prototipado (`prototype_involve`) con el orquestador

> Fecha: 2026-11-30 · Estado: propuesta (sin aprobar) · Ítems del backlog: `proto.1` a `proto.6`.

## Contexto
El repo `DobleCinco/prototype_involve` es el kit de prototipado (Angular 21 + PrimeNG + Genesis, pnpm, datos con MSW).
Su flujo (`/idea`, `/mvp`, `/explorar`, `/contrato`, `/construir`, `/ajustar`, `/revisar`) está pensado para una persona
en una sola conversación. Con la spec 1.0.2 el MVP pasó a 10 hitos (101 historias R1, 94 por construir), así que conviene
repartir `/contrato` y `/construir` en tareas del orquestador. Las decisiones (`/idea`, `/mvp`, `/explorar`, `/ajustar`)
siguen siendo de la persona en el chat.

Es un prototipo: se acepta empezar con lo mínimo y dejar fuera la verificación visual automática.

## Lo que falta hoy (verificado en el código el 2026-11-30)
| ID | Hueco | Evidencia [V] |
|---|---|---|
| proto.1 | No hay stack pnpm | `stacks.toml` solo trae `angular-npm` y `spring-gradle`; `build.stack_argv` solo acepta `npm` o `./gradlew`; `deps_check.py` compara contra `package-lock.json`; los prompts dicen `npm run build` y `npm test` |
| proto.2 | El repo vive fuera del workspace | `config/repos.py` rechaza rutas fuera de `root` («fuera del workspace»); el prototipo está en `C:\Users\marco.marquez\prototype_involve` por decisión del usuario |
| proto.3 | Sin rama de integración | El prototipo solo tiene `feat/integrar-genesis` (local y remota); no hay `dev` ni `main` |
| proto.4 | Tareas del kit sin plantilla | Los comandos del kit preguntan y esperan confirmación; el orquestador corre `claude -p` sin persona |
| proto.5 | Sin verificación visual | `/construir` toma capturas con `pnpm captura` y el servidor encendido; el orquestador no levanta servidores |
| proto.6 | Método distinto | El kit no exige spec firmada; el marco spec-anchored sí (G1). Si el orquestador exige anclas en este repo está pendiente de verificar [S] |

## Propuesta
1. **proto.1 · Stack `angular-pnpm`.**
   - `stacks.toml`: `build = "pnpm build"`, `unit = "pnpm test"`, `test_report` equivalente a `npm-count` (medir antes la salida de Vitest).
   - `stack_argv` acepta `pnpm` (o `corepack pnpm` si no está en el PATH: hoy solo existe vía corepack).
   - Dependencias: compartir `node_modules` por junction solo si coincide con `pnpm-lock.yaml`. Evidencia propuesta: `node_modules/.modules.yaml` y `node_modules/.pnpm/lock.yaml`. Si no es fiable, `pnpm install --frozen-lockfile --offline` por worktree.
   - Prompts: el comando de build y de pruebas sale del stack del repo, no de un texto fijo.
   - Paso previo del kit: `pnpm contracts` (orval) antes de compilar, porque `**/generated/` no está en Git.
2. **proto.2 · Repos externos. [Hecho 2026-11-30]** `orquestador-public` vive en `C:\Users\marco.marquez`, junto al prototipo, y con `root = ".."` el prototipo ya queda dentro del workspace. Si algún día hiciera falta otra ubicación: una lista `external_roots` en `orq.local.toml`, fuera de `config/` y con una entrada por máquina. Un repo puede vivir bajo una de esas raíces, y sus worktrees van en `<raíz externa>/_wt`. Se conservan las demás reglas: `.git` presente, raíces prohibidas y remotes prohibidos.
3. **proto.3 · Rama base (decide persona).** Crear `dev` en el remoto del prototipo o declarar `base_branch = "feat/integrar-genesis"` mientras dure el prototipo. Crear la rama y hacer push es decisión humana.
4. **proto.4 · Plantillas de tarea del kit.** Dos tipos de requerimiento:
   - «Contrato de `<dominio>` para el hito N»: sigue `.claude/skills/contrato/SKILL.md` sin preguntas.
   - «Construir hito N»: sigue `.claude/skills/construir/SKILL.md`, toma `proyecto/MVP.md` como fuente y actualiza `ESTADO.md`.

   En ambas, lo que el skill preguntaría va a `proyecto/ESTADO.md › Preguntas abiertas` y GATE-PLAN se aprueba en el chat. Modo inicial `experiment`, y `verify` cuando pnpm funcione.
5. **proto.5 · Verificación visual (después).** Fase 1: la persona revisa con `/ajustar` en su sesión. Fase 2: un nodo levanta `pnpm start:mocks` en un puerto por tarea, corre `pnpm captura` y adjunta las imágenes al gate de cierre.
6. **proto.6 · Método.** Declarar en el repo un `method = "kit"` que desactive la exigencia de `anchors.yml` y spec firmada para este repo, y mantener spec-anchored en los demás. Verificar antes si el flujo actual las exige.

## Orden sugerido
`proto.3` (persona) → `proto.1` → `proto.4` → primera tarea real: «Construir hito 5» en modo `experiment` → `proto.6` según lo que salga → `proto.5`.

## Fuera de alcance
- Cambios en `prototype_involve` más allá de lo que pida cada tarea.
- Push y merge: siempre humanos.
