+++
number = 3
title = "Aislamiento de configuración: flags explícitos y `--setting-sources project`"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/s1-s6-experimentos.md — S5", "docs/s1-s6-experimentos.md — S1", "docs/s1-s6-experimentos.md — S2"]
body_sha256 = "c93a4015ca211f2d3d139d9e4f498f62714eb3d1dbb564798ea32e9940c1e144"
+++
## Contexto
El `settings.json` de usuario (modelo `sonnet`, permisos) no debe influir en los agentes, pero `involve\CLAUDE.md` debe seguir cargándose.

## Decisión
El runner pasa siempre `--model`, `--effort`, `--permission-mode dontAsk`, `--permission-prompts none`, `--tools` y `--allowedTools` juntos, y `--setting-sources project` (S5: aísla al usuario y conserva `CLAUDE.md`). Los valores inválidos de `--effort` se ignoran sin error (S1), por eso el constructor del comando valida.

## Consecuencias
`--max-budget-usd` solo corta tras el turno que lo excede (S2): el control real de gasto está en el orquestador.
