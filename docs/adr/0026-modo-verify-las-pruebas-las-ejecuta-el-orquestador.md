+++
number = 26
title = "Modo verify: las pruebas las ejecuta el orquestador y el final_validator decide solo con esa evidencia"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa8-verificaciones.md — modo-verify-adr-0026", "tests/test_verify_mode.py", "tests/test_verify_real.py", "tests/test_migration_v6.py"]
body_sha256 = "6fa81a6e0d317b2cfced30d9277359fbadd82ce8992e610e74c7085ff20beff9"
+++
## Contexto
Un agente de pruebas puede decir «todo en verde» sin que lo esté, y el criterio de la persona es que la evidencia venga del arnés (exit codes, archivos), no de autoinformes. Además el modo `full` usa ramas paralelas con un `join` que no admite una secuencia unit → e2e, y la base de datos solo aceptaba los modos `analysis`, `experiment` y `full`.

## Decisión
Se crea el modo `verify`: analista → UX → implementer → build → reviewer → `verify_unit` → `verify_e2e` → `verify_final` → GATE-CIERRE → cierre, sin publicar (nunca alcanza GATE-RELEASE ni los nodos del modo `full`; la prueba exhaustiva de «nunca publica» lo cubre y se verificó por mutación). Son nodos propios para no alterar `full`. Los agentes `unit_tester` y `e2e_tester` escriben pruebas (capa 3: `*.spec.ts`, `e2e/*`) pero **el orquestador reejecuta los comandos autoritativos** (`npm test -- --watch=false`, `npm run test:e2e`: comando fijo, sin shell, entorno por lista blanca, timeout, log) y guarda exit code y, en E2E, el reporte JSON de Playwright escrito fuera del worktree. `verify_final` decide en Python (`agents/verify.py`), sin modelo: un exit distinto de 0, un reporte ilegible, con pruebas fallidas o sin ninguna prueba en verde es «no aprobado»; en producción exige además los registros `unit_run`/`e2e_run` del orquestador. El perfil de `e2e_tester` queda con `Bash(npm run test:e2e)` exacto y `e2e/**`, y deshabilitado hasta que Playwright esté mergeado. Migración v6: `tasks.mode` admite `'verify'` (reconstrucción de `tasks` en una transacción con conteos, digest y `foreign_key_check`, respaldo previo y rollback); se ensayó sobre una copia de la base real y la real se migra al primer comando `orq` tras el commit, con la autorización de la persona.

## Consecuencias
`unit_tester`, `e2e_tester` y `final_validator` no están en `REAL_AGENTS`, así que `run --real` rechaza `verify` hasta registrarlos con las seis condiciones (8.2b). El resumen del final_validator con haiku no se hace todavía. Un nodo con escritura se reanuda por HUMAN-INTERVENTION, como el implementer (criterios 1 y 13).
