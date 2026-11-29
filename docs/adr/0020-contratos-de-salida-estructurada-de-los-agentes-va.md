+++
number = 20
title = "Contratos de salida estructurada de los agentes, validados y contrastados con evidencia del orquestador"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 41-sonda-de---json-schema-autorizada-haikulow-por-el-runner-con-spendguard", "docs/etapa7-verificaciones.md — 44-agentes-reales-contratos-y-perfiles"]
body_sha256 = "3d9672530f0c64bb68e82c0ac80cd389a1c3634f0818a3c176fdbe527572f721"
+++
## Contexto
Un agente puede afirmar que cumplió el plan, que el build pasó o que el cambio es seguro. Esas afirmaciones no son evidencia. Además, el texto libre no se puede validar ni mostrar de forma estable en un gate.

## Decisión
Cada agente real devuelve un objeto con contrato pydantic (`extra="forbid"`), pedido con `--json-schema` y leído de `structured_output` (verificado con una sonda de haiku; `result_text` como JSON es el respaldo). Una salida inválida se reintenta una vez con el motivo y, si persiste, falla la tarea sin mutar el estado. Lo que el agente afirma se contrasta con evidencia propia del orquestador: `plan_files` contra el repo (existencia, rutas protegidas, máximo 10), cambios contra git (capa 3), el build lo ejecuta el orquestador y el diff lo calcula el orquestador; el revisor no aprueba con hallazgos blocker o major ni con un diff truncado. Los prompts de rol y los límites por run viven en `config/prompts/*.md` y `config/limits.toml`, bajo la integridad de Git. `gate show` muestra esa evidencia, rotulando aparte lo que dijo cada agente.

## Consecuencias
El esquema que recibe el modelo no lleva límites (la sonda solo probó el subconjunto simple); los límites los impone pydantic. Cada reintento por contrato es un run cobrado.
