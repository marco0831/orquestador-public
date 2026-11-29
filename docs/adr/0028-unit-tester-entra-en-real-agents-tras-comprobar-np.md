+++
number = 28
title = "unit_tester entra en REAL_AGENTS tras comprobar npm test en un worktree desde origin/dev de los 3 repos"
status = "accepted"
date = "2026-11-17"
supersedes = []
evidence = ["docs/etapa8-verificaciones.md — verificacion-de-los-3-repos-tras-los-merges-y-registro-de-unit_tester-2026-11-17", "tests/test_real_agents.py", "tests/test_verify_real.py"]
body_sha256 = "2b0cc2b05b1939d04457c697a90c131f7ba2692f8727063872074b2a98515ecc"
+++
## Contexto
`unit_tester` estaba bloqueado porque `npm test` no ejecutaba pruebas en ningún repo (target `test` sin `buildTarget`, ver criterio 7). Tras los merges de las correcciones (metria PR #3 `ec58031`, candidato PR #6 `4aef786`; staffpanel ya funcionaba) se comprobó, por los runners del orquestador y en un worktree desde `origin/dev` de los 3 repos, que `npm test -- --watch=false` sale con exit 0 y termina solo (131, 307 y 1 pruebas) y que `npm run build` también.

## Decisión
`unit_tester` entra en `REAL_AGENTS` con las seis condiciones de `tests/test_real_agents.py` (perfil exacto con `Bash(npm test -- --watch=false)` y `Edit/Write(**/*.spec.ts)`, contrato, costo y tope, flujo completo por el grafo de producción con `fake_claude`, coherencia con permisos/límites/prompt y nunca publica). Es el único perfil con `npm test`. Su resultado no lo decide él: el orquestador reejecuta el comando y lee el exit code (ADR 0026). Cada tarea `verify` repite además un baseline de `npm test` sobre `origin/dev` (ADR 0027), así que un repo cuya base se rompa deja de admitir `verify` sin intervención manual.

## Consecuencias
`missing_agents("verify")` queda en `e2e_tester` y `final_validator`, así que `verify` aún no se puede lanzar con `run --real`; `full` necesita además `release_manager`. Los 6 specs excluidos de candidato (criterio 29) siguen sin ejecutarse y el conteo de pruebas preexistentes de ese repo no los incluye.
