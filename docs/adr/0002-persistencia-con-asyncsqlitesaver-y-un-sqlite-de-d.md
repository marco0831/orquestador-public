+++
number = 2
title = "Persistencia con AsyncSqliteSaver y un SQLite de dominio separado"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa4-verificaciones.md — S9-y-S7", "src/orquestador/db/schema.sql — esquema de dominio"]
body_sha256 = "9439564b38c0992582c847fa4bb1cdc68e4c48f4a49cc73cd22866d42ed3bfba"
+++
## Contexto
Los nodos son asíncronos y las tareas deben sobrevivir a la muerte del proceso sin repetir nodos completados.

## Decisión
Checkpoints de LangGraph con `AsyncSqliteSaver` (aiosqlite) en `checkpoints.sqlite`; tareas, runs, costos y gates en `domain.sqlite`, en archivos separados. El `SqliteSaver` síncrono no sirve con `ainvoke` (S9). Un nodo interrumpido se reejecuta desde su inicio (S7).

## Consecuencias
Un gate no puede tener efectos antes de `interrupt()`. Un nodo en vuelo se reejecuta al reanudar: válido solo para nodos de solo lectura (criterio bloqueante de la Etapa 7).
