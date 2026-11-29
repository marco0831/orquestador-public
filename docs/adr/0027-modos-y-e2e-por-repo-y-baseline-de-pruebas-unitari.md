+++
number = 27
title = "Modos y E2E por repo, y baseline de pruebas unitarias como habilitación de verify"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa8-verificaciones.md — pruebas-unitarias-en-los-3-repos-y-e2e-solo-en-metria", "tests/test_verify_real.py", "tests/test_repos_config.py"]
body_sha256 = "7c0ea4c4f76b15bf881d13f1180e2b767e635e3d06849ec7d608225ecdc88c0a"
+++
## Contexto
La persona decidió (2026-11-16) pruebas unitarias en los 3 repos y E2E solo en metria. En candidato y staffpanel `npm test` no estaba comprobado en `origin/dev` (candidato nunca ejecutaba pruebas) y no todo repo tiene Playwright. Declarar a mano «este repo ya funciona» envejece y no es evidencia.

## Decisión
`repos.toml` declara por repo los modos que admite (`modes`: analysis, experiment, verify) y si tiene E2E (`e2e`). El modo `full` no lo admite ningún repo hasta la Etapa 9, donde se rehabilita agregándolo a `modes` junto con el registro de `unit_tester`, `final_validator` y `release_manager` en `REAL_AGENTS` y el GATE-RELEASE real. `tasks create` y `run --real` rechazan un modo no admitido. **`e2e = false` en los 3 repos, metria incluido:** pasa a `true` en 8.1b, cuando Playwright esté mergeado en `origin/dev` y `npm run test:e2e` pase en un worktree; hasta entonces un `needs_e2e` hace que `verify` no se apruebe. Si el analista marca `needs_e2e` en un repo con `e2e = false`, GATE-PLAN lo advierte, `verify_e2e` no lanza al agente y `verify_final` responde «e2e requerido pero no disponible» (no aprobado, con motivo). Para habilitar `verify` por evidencia y no por declaración, `prepare_worktree` ejecuta en cada tarea `verify` un baseline de `npm test -- --watch=false` sobre `origin/dev`: si no pasa, la tarea falla antes de lanzar ningún agente; si pasa, sus pruebas en verde son las preexistentes y GATE-CIERRE muestra cuántas agregó la tarea (conteo de las ejecuciones del orquestador).

## Consecuencias
Un repo cuyo `npm test` esté roto no puede usar `verify` aunque `repos.toml` lo liste: la comprobación es en cada tarea (cuesta una ejecución de `npm test`). El conteo sale del resumen de vitest; si el formato cambia, el gate dice que no pudo leerlo. Mientras `e2e = false` en metria, ninguna tarea `verify` con `needs_e2e` puede aprobarse; el cambio a `true` es una edición de `config/repos.toml` bajo integridad (commit de la persona) que debe hacerse solo con la evidencia de 8.1b.
