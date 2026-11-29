+++
number = 13
title = "`FileLockManager`: bloqueos por tarea sobre `(repo, ruta)`, conservados en revisión humana"
status = "accepted"
date = "2026-11-15"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — a2-filelockmanager-lockspy", "docs/criterios-bloqueantes.md"]
body_sha256 = "c3704f6e2c440b3b3a583d31e2fa36faaf503da0f75bc91869750eb242c39f63"
+++
## Contexto
Dos tareas del mismo repo pueden escribir los mismos archivos desde worktrees distintos y producir conflictos o pisarse el trabajo. El plan aprobado ya declara sus archivos (cubiertos por el `plan_hash`).

## Decisión
Cada tarea toma, todo o nada, un bloqueo por cada archivo de `plan_files` (más el `.spec.ts` derivado) antes del primer nodo con escritura; dos rutas conflictúan si son iguales o una contiene a la otra, sin distinguir mayúsculas. Los bloqueos son por tarea y se mantienen entre reintentos; se liberan en `done`, `failed` y `cancelled`, y se conservan en revisión humana e `interrupted`. Viven en `domain.sqlite`. La espera máxima es de 60 minutos, luego HUMAN-INTERVENTION, y tras la decisión humana la espera empieza de nuevo.

## Consecuencias
Una tarea puede esperar a otra que está en un gate humano; el límite de 60 minutos la lleva a una persona. Los specs nuevos no vinculados a un archivo del plan no se bloquean.
