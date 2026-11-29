+++
number = 21
title = "Registro REAL_AGENTS y `run --real` con cuatro condiciones"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 46-registro-real_agents-y-run---real", "docs/etapa7-verificaciones.md — 47-las-seis-pruebas-del-registro-teststest_real_agentspy-dirigidas-por-sortedreal_agents"]
body_sha256 = "5ee962c001aace394e81b3dec021e28738de67ff7df854eb521fa2785da5a5a4"
+++
## Contexto
Pasar de nodos stub a agentes reales gasta dinero y escribe en worktrees. Una constante booleana (`REAL_NODES_ENABLED`) no dice qué agentes están listos ni impide mezclar reales con stubs, y un comando que gasta no debe poder lanzarse por accidente ni por un tercero.

## Decisión
`graph/registry.py` lista los agentes reales y qué agentes exige cada modo; un agente entra solo con seis pruebas (perfil exacto en la línea de comandos real, contrato, costo y tope que bloquea antes de lanzar, flujo completo con `fake_claude` por el grafo de producción, coherencia con permisos, límites, prompts y modos, y modo experiment sin publicación), dirigidas por el propio registro. El grafo no se construye si un agente que usa no está registrado. `run --real` exige las cuatro condiciones: la bandera, `--tasks` explícito (solo esas tareas se tocan), `--max-usd` y teclear ese tope en una consola real tras ver el resumen; antes valida las tareas y el `ClaudeRunner` solo se crea después de la confirmación. Hay tres topes (por tarea, por ejecución y diario), todos verificados antes de lanzar.

## Consecuencias
`unit_tester`, `e2e_tester`, `api_tester`, `final_validator` y `release_manager` quedan fuera del registro. La confirmación tecleada protege contra lanzamientos accidentales, no contra quien tenga acceso a tu consola.
