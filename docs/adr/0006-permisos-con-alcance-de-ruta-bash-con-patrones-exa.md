+++
number = 6
title = "Permisos con alcance de ruta, Bash con patrones exactos y rutas protegidas"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa5-verificaciones.md — 3-permisos", "docs/etapa6-verificaciones.md"]
body_sha256 = "ea6c42d8199283e7a57f066b980538c721f7a6caab17b48ee7452ddac883ad4c"
+++
## Contexto
S14: sin alcance de ruta, `Edit`/`Write`/`Read` salen del `cwd`. S15/S15b: un patrón exacto de Bash no admite encadenados ni redirecciones. S16: las rutas protegidas y `Read(.env*)` funcionan. Diagnóstico de la Etapa 6: la regla `Edit(<alcance>)` gobierna también a `Write`.

## Decisión
`config/permissions.toml` define el perfil de cada agente y el cargador rechaza: herramientas de archivos sin alcance, comodines en Bash, escritura sin `Edit(<alcance>)`, agentes previos al gate con Edit/Write/Bash. Rutas protegidas contra Edit/Write (`package.json`, `package-lock.json`, `angular.json`, `scripts/**`, `.claude/**`, `.git*`, `node_modules/**`, `.orchestrator/**`), lectura protegida de `.env*` y `Bash(git *)` denegado. La integridad del archivo se verifica contra su commit al arrancar.

## Consecuencias
Los experimentos se hicieron con haiku y Claude Code 2.1.311; cualquier actualización exige revalidar.
