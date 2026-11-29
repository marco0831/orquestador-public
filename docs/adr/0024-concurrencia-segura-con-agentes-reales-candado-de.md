+++
number = 24
title = "Concurrencia segura con agentes reales: candado de Git por repo, worktree sin bloquear el bucle y cancelación limpia"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 413-c3-concurrencia", "tests/test_concurrency_real.py"]
body_sha256 = "1784819b7299edb3548579fa7b1d7fc09a7a94beb6c56899fe1f2ac94711eb4b"
+++
## Contexto
Con `max_concurrent_tasks = 2` y agentes reales, `prepare_worktree` bloqueaba el bucle de eventos durante el fetch, y al hacerlo en un hilo dos tareas del mismo repo podían ejecutar `git fetch` y `git worktree add` a la vez (una carrera de bloqueos de Git). Además, cancelar `run_until_idle` dejaba las tareas en curso huérfanas: seguían lanzando agentes y fallaban contra una base cerrada.

## Decisión
`WorkspaceService.aprepare` corre lo lento (fetch, worktree, junction) en un hilo y toca SQLite solo en el hilo del bucle; un candado por repo serializa fetch + `worktree add` de tareas del mismo repo (repos distintos corren juntos); si se cancela a mitad, el worktree creado se registra para reanudar de forma idempotente. `Scheduler.run_until_idle` cancela y espera a las tareas en curso al salir (el runner mata el árbol de `claude` y deja el run `cancelled`; la tarea queda `running` y la recuperación la retoma). Las pruebas con `fake_claude` cubren 2 y 3 tareas simultáneas, el límite de concurrencia, bloqueos de archivos entre tareas que tocan el mismo archivo, el bucle sin congelarse y la cancelación.

## Consecuencias
Los bloqueos de archivos no protegen operaciones de Git en el mismo repo; el candado por repo es de proceso y solo vale con un orquestador (garantizado por el candado de instancia). El comportamiento con dos `claude` reales simultáneos y los límites de tasa de la cuenta se verifica en el run C3.2 de la persona.
