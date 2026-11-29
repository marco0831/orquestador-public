+++
number = 7
title = "Worktrees desde `origin/dev` y `node_modules` por junction verificada"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa5-verificaciones.md — 2-gitguard-y-repomanager-sobre-repos-temporales", "docs/etapa5-verificaciones.md — 6-humo-real-en-involvemetria-ng-admin-autorizado", "docs/criterios-bloqueantes.md"]
body_sha256 = "9903e1aff474a00604e6fca453bd178e7b4dd1c0818f18bd16735267e9f5afdc"
+++
## Contexto
Los agentes no pueden trabajar sobre el `dev` local ni sobre cambios locales ajenos (p. ej. los 7 de `staffpanel`), y un worktree no trae dependencias (instalar exige confirmación).

## Decisión
`git worktree add --no-track -b orq/<ticket>-<slug> _wt\<repo>-<tarea> origin/<base>` tras `git fetch`, nunca desde el `dev` local; el upstream de la rama `orq/*` lo fija el orquestador y todo push va solo a `refs/heads/orq/*`. `node_modules` se comparte con una junction solo si `package-lock.json` coincide (si no, `human_intervention`); al retirar, primero se elimina el enlace (canario en el destino) y luego `git worktree remove` sin `--force`. GitGuard es el único punto de ejecución de Git.

## Consecuencias
`staffpanel` no puede recibir tareas mientras su lockfile principal difiera de `origin/dev`.
