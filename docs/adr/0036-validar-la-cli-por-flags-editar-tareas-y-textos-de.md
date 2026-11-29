+++
number = 36
title = "Validar la CLI por flags, editar tareas y textos de publicación en dev"
status = "accepted"
date = "2026-11-25"
supersedes = []
evidence = ["src/orquestador/config/runner.py", "src/orquestador/amend.py", "src/orquestador/graph/build.py", "tests/test_runner_config.py", "tests/test_amend.py", "tests/test_graph_mermaid.py"]
body_sha256 = "fce81f9ac2ac0167a7558aecc85b25d0de488c5c268155e611f3bf963066b4eb"
+++
## Contexto
Tres fricciones al usar el orquestador desde la skill `/orq`:
1. Claude Code se actualiza solo y el arranque exigía la versión EXACTA de `validated_version`; cada actualización bloqueaba los runs aunque no cambiara nada que usemos.
2. Pedir un cambio al plan obligaba a rechazar la tarea y crear otra (v2), perdiendo el id.
3. Los textos de GATE-RELEASE seguían describiendo un PR en borrador, aunque desde el ADR 0034 se publica directo en dev.

## Decisión
1. Si `claude --version` difiere de `validated_version` pero la versión mayor es la misma, el arranque lee `claude --help` y comprueba en vivo los flags que usa el runner (`REQUIRED_FLAGS`). Todos presentes: solo AVISO. Falta alguno o cambia la versión mayor: aborta y dice cuál falta.
2. `orq tasks amend <id> --requirement-file <archivo>`: solo en `pending` o con GATE-PLAN pendiente. Conserva el requerimiento anterior como `<id>.prev-<sha8>.md`, registra el GATE-PLAN como rechazado por `amend:<usuario>`, borra el hilo de LangGraph y devuelve la tarea a `pending` con el mismo id. Exige el candado de instancia (no con un run activo).
3. Los textos de GATE-RELEASE (CLI, TUI y borrador) dicen que aprobar publica en dev con push fast-forward, sin PR. `gate show` de un gate decidido muestra también el estado ACTUAL de la tarea, además de la evidencia congelada.
4. `orq graph` imprime en Mermaid la topología real del grafo (mismas aristas que `build_graph`).
5. La skill `/orq` lanza `run` sin `--watch` (el proceso termina en el gate y avisa), usa `tasks amend` para cambios al plan y confirma la publicación contra `origin/dev`.

## Consecuencias
- Un flag renombrado o eliminado sigue deteniendo el arranque; un cambio de comportamiento con el mismo nombre de flag ya no se detecta solo por la versión.
- `amend` no aplica después de aprobar el plan: ya hay código escrito y corresponde una tarea nueva.

