# Etapa 11: Opus solo piensa (ADR 0038, propuesta)

Estado (2026-11-26): Fase 0 cerrada (`docs/etapa11-fase0.md`), Fase 1 en `85771fb`, **Fase 2 en código** (pendiente de commit).

Desviaciones del plan en la Fase 2 (decididas al implementar):
- El explorador NO es un nodo nuevo del grafo: corre DENTRO del nodo `analista` (sin escritura, reejecutable). `routes.py`, `build.py`,
  `after_human` y los checkpoints no cambian.
- Si tras la vuelta extra sigue faltando contexto, NO va a HUMAN-INTERVENTION: pasa a `open_questions` (y un dossier truncado también).
  GATE-PLAN es humano de todos modos y `when_low_risk` no aprueba un plan con preguntas abiertas.
- El dossier va en el prompt (stdin), no en el archivo de contexto: no compite con el presupuesto de 40k de AGENTS.md + memoria.

## Objetivo
Opus (planificador y reviewer) no lee ni busca: recibe el contexto ya armado por el orquestador y solo razona.
Leer/buscar lo hace un agente barato (`explorador`). El orquestador sigue siendo la fuente de evidencia.

## Hechos verificados en el código (no supuestos)
- `final_validator` y `release_manager` YA son deterministas (`graph/registry.py::DETERMINISTIC_AGENTS`): no lanzan `claude`.
  Sus entradas en `models.toml` son vestigiales (se mantienen porque `permissions.toml` y `models.toml` deben coincidir).
- `runner/command.py:66` rechaza `--tools`/`--allowedTools` vacíos → hoy es imposible lanzar un agente sin herramientas.
- `runner/command.py:33` inyecta solo `AGENTS.md` del cwd (no `CLAUDE.md`).
- El reviewer ya recibe el diff calculado por el orquestador (`agents/nodes.py::reviewer`), pero conserva Read/Grep/Glob.
- `analista` tiene reserva calibrada con sonnet (`scheduler.toml [spend.reserve_by_agent_usd] analista = 0.36`): deja de valer con opus.

## Modelos
| Agente | Antes | Después | Herramientas |
|---|---|---|---|
| explorador (NUEVO, pre-gate) | — | sonnet/low | Read, Grep, Glob (`./**`) |
| analista (planificador) | sonnet/medium | **opus/medium** | **ninguna** (`context_only`) |
| ux_validator | sonnet/low | sonnet/low | igual + recibe el dossier |
| frontend_implementer | sonnet/medium | igual | igual |
| code_reviewer | opus/medium | opus/medium | **ninguna** (`context_only`) |
| unit_tester / e2e_tester | igual | igual | igual |

## Flujo nuevo (todos los modos)
`prepare_worktree -> explorador -> analista -> [ux] -> GATE-PLAN ...`
1. **explorador** devuelve `ExplorerOutput`: archivos relevantes `{path, why, ranges[{start,end}]}` (máx. 20), símbolos, preguntas abiertas.
   No propone solución. NO se confía en texto citado por él.
2. **El orquestador arma el dossier**: lee él mismo los rangos del worktree (rutas validadas: dentro del worktree, no protegidas,
   existentes), + `AGENTS.md`/`CLAUDE.md`, con tope `dossier_max_chars` (propuesta 40 000). Se guarda en `logs/<tarea>/dossier.md`.
3. **analista** recibe requerimiento + dossier por archivo de contexto (`--append-system-prompt-file`, ya existente).
   Contrato `AnalystOutput` + `needs_context: list[{path|question}]` (máx. 5).
   - `needs_context` vacío → sigue igual que hoy (`validate_plan_files` contra el repo, UX, GATE-PLAN).
   - No vacío y vuelta 0 → explorador otra vez SOLO con esas peticiones → dossier ampliado → analista.
   - No vacío en vuelta 1 → HUMAN-INTERVENTION con las peticiones.
4. **Revisión UX (ADR 0037)**: la segunda pasada del analista también va sin herramientas y con el mismo dossier.
5. **code_reviewer** recibe: diff + plan + AGENTS.md/CLAUDE.md + contenido COMPLETO post-cambio de `plan_files` + build/tests.
   Tope `reviewer_context_chars` (propuesta 80 000). Si diff O contexto se truncan → no puede aprobar (`review_passes` se extiende).

## Cambios por archivo
- `runner/command.py`, `runner/spec.py`: permitir `tools=[]` SOLO si el perfil es `context_only` (flag explícito; sin `--allowedTools`).
- `permissions.py`: `context_only: bool`; si es true exige `tools=[]`, `allowed=[]`, `writes=false`; prohibido para agentes con escritura.
- `config/permissions.toml`, `models.toml`, `limits.toml`: agente `explorador`; analista y code_reviewer `context_only = true`.
- `scheduler.toml`: quitar `reserve_by_agent_usd.analista` (vuelve a la reserva de opus, 0.80) hasta recalibrar con ≥3 corridas.
- `agents/contracts.py`: `ExplorerOutput`, `ContextRequest`, `AnalystOutput.needs_context`.
- `agents/dossier.py` (nuevo, < 300 líneas): validar rangos y armar el dossier con tope.
- `agents/nodes.py`, `graph/build.py`, `graph/routes.py`: nodo `explorador`, bucle acotado a 1 vuelta, `after_human` incluye `explorador`.
- `graph/registry.py`: `explorador` en `MODEL_AGENTS` y en todos los `MODE_AGENTS`.
- `config/prompts/explorador.md` (nuevo); `analista.md` y `code_reviewer.md` reescritos (trabajan SOLO con el contexto recibido).
- `db`: `agent_name` es TEXT libre (schema.sql:31) → sin migración (verificar en Fase 0).

## Fases y checkpoints
- **Fase 0 (sin código de producción)**: experimento S11 con `claude -p` 2.1.326:
  a) ¿cómo se lanza sin herramientas? (`--tools ""` vs. omitir vs. `--disallowedTools` total) y que `--json-schema` siga funcionando;
  b) que no haga ninguna llamada a herramienta (stream-json);
  c) costo/tiempo de opus/medium con dossier de ~40k vs. analista actual.
  **Checkpoint 0**: resultados en `docs/etapa11-fase0.md`; si (a) o (b) fallan, se replantea (p. ej. `Read` limitado a un archivo).
- **Fase 1**: `context_only` en permisos/runner + pruebas. **Checkpoint 1**: suite completa verde.
- **Fase 2**: explorador + dossier + bucle `needs_context` + seis condiciones de `test_real_agents`. **Checkpoint 2**.
- **Fase 3**: reviewer `context_only`. **Checkpoint 3**.
- **Fase 4**: 3 tareas reales (una por repo, modo analysis) comparando plan y costo vs. histórico. **Checkpoint 4**: ADR 0038 aceptada.

## Riesgos
- El explorador omite un archivo clave → plan peor. Mitigación: `needs_context` + GATE-PLAN humano.
- Dossier truncado → el analista no lo sabe. Mitigación: el dossier declara qué se truncó; el plan lo hereda como pregunta abierta.
