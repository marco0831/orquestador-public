+++
number = 8
title = "No usar `--restricted`"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa5-verificaciones.md — 4-s13---restricted-en-un-worktree-real-involvemetria-ng-admin"]
body_sha256 = "9c5b9b33fd45f35b062ea8ff4da10a1aab0940f4c87ae32f09eaaa0e36982ebd"
+++
## Contexto
`--restricted` confina las herramientas de archivos al worktree, pero descarta los settings y deja de cargar `involve\CLAUDE.md` (S13).

## Decisión
No se usa (`restricted=False` por defecto). Los patrones con alcance `./**` consiguen el mismo confinamiento (S14, S14c, S16) conservando `CLAUDE.md`.

## Consecuencias
Si se quisiera usar en el futuro habría que inyectar `involve\CLAUDE.md` como ya se hace con `AGENTS.md`.
