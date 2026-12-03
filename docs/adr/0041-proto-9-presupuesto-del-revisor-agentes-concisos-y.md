+++
number = 41
title = "proto.9: presupuesto del revisor, agentes concisos y build preview por nodo"
status = "proposed"
date = "2026-12-03"
supersedes = []
evidence = ["config/limits.toml", "src/orquestador/config/limits.py", "config/stacks.toml", "src/orquestador/agents/review_context.py", "src/orquestador/agents/prompts.py", "src/orquestador/agents/nodes.py", "tests/test_pnpm_stack.py"]
body_sha256 = "a6f566d8dc9737870a4060d1e862bdae8f80995f295e983a5f41df2fe258a10a"
+++
## Contexto
En la rama `feat/proto9-reviewer-experiment` (proto.9) se ajusto como los nodos del grafo (LangGraph) obtienen
y aprovechan su contexto. Se vio que tareas grandes nunca aprobaban (el orquestador recortaba lo que el revisor
veia) y que el build gateaba contra la configuracion de produccion, mas estricta que lo que el kit del prototipo
entrega y verifica. Este ADR ajusta y cita el ADR 0040 (no lo reemplaza: su diseno de revisor sin herramientas sigue vigente).

## Decision
1. Nodo `reviewer` (`src/orquestador/agents/nodes.py::reviewer` -> `src/orquestador/agents/review_context.py::build_review_context`):
   el revisor no tiene herramientas; el ORQUESTADOR le arma el contexto con el CLAUDE.md del repo, el contenido COMPLETO
   tras el cambio de los `plan_files` y los usos de los simbolos cambiados fuera del plan. Se subio el presupuesto
   `review_context_chars` de 80000 a 300000 y `max_diff_chars` de 60000 a 200000 (`config/limits.toml`), y se elevaron
   los techos de ambos a 500000 en `config/limits.py`. Se mantiene la regla del ADR 0040: si no cabe algo esencial
   (CLAUDE.md o un archivo del plan), `review_passes` NO aprueba. Antes, con 80000, las tareas grandes se truncaban y
   caian en el ciclo de rechazo hasta HUMAN-INTERVENTION aunque el trabajo siguiera el plan y compilara.

2. Prompt de sistema de TODOS los agentes (`src/orquestador/agents/prompts.py::load_system_prompt`): se antepone una
   directiva breve de estilo conciso al prompt de rol de cada agente. Va en `load_system_prompt` (la fuente del prompt
   de rol), NO en `compose_append_prompt`, para no tocar el presupuesto de contexto/memoria ni la invariante de que
   sin contexto no se agrega `--append-system-prompt`. Objetivo: respuestas al grano, menos tokens.

3. Nodo de build (`build_check`; comando autoritativo del stack en `config/stacks.toml`): el stack `angular-pnpm`
   verifica con `pnpm build:preview` (configuracion `preview`: budget inicial 3MB, aviso 2MB) en vez de `pnpm build`
   (que cae en `production`, budget 2MB, por `defaultConfiguration` del angular.json del prototipo). Asi el gate del
   orquestador coincide con lo que el kit del prototipo entrega y declara en su definition of done.

## De donde saca el contexto cada nodo (resumen)
- `reviewer`: lo que el orquestador le pasa en el prompt (diff + CLAUDE.md + plan_files completos + usos). Sin herramientas: no lee nada mas.
- Cualquier agente real: su prompt de rol (`config/prompts/<agente>.md`) via `load_system_prompt`, mas el AGENTS.md del repo y la memoria seleccionada via `compose_append_prompt` (dentro del presupuesto de contexto).
- `build_check` / verificaciones: el comando AUTORITATIVO del stack (`config/stacks.toml`), que ejecuta el orquestador; el informe del agente no cuenta.

## Consecuencias
- Las tareas grandes pueden aprobar: el revisor ve los archivos completos dentro de 300000 caracteres.
- Respuestas mas cortas de los agentes (menos tokens), sin alterar la salida con esquema (`--json-schema`).
- El build gatea igual que el kit (`pnpm build:preview`, 3MB). El orquestador ya NO valida el budget de produccion (2MB);
  esa optimizacion (p. ej. cargar una ventana de forma diferida) queda como trabajo aparte del prototipo.
- Los techos a 500000 dan margen; un cambio que aun no quepa sigue bloqueando la aprobacion (correcto, regla de 0040).
