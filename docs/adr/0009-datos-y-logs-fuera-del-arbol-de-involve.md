+++
number = 9
title = "Datos y logs fuera del árbol de `involve`"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa5-verificaciones.md — 1-migracion-de-data-y-logs-a-localappdataorquestador"]
body_sha256 = "be03e7f4159e519cdebca3323ecdcbee859ddaff2453f44c2c20757e224fee6b"
+++
## Contexto
Un agente con `cwd` en un worktree bajo `involve\_wt` no debe alcanzar por accidente las bases de datos ni los logs (que contienen prompts y salidas).

## Decisión
Datos y logs viven en `%LOCALAPPDATA%\orquestador\{data,logs}`, resueltos por `paths.py`. La migración usó el backup de SQLite, verificó conteos y digest y reescribió los `log_path`.

## Consecuencias
Mueve el riesgo accidental, no el de un proceso malicioso con el mismo usuario del SO (ver `docs/modelo-amenaza.md`).
