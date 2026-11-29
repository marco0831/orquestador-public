+++
number = 18
title = "Todos los `config/*.toml` se verifican contra Git antes de cargar ninguna configuración"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — punto-3-integridad-contra-git-de-todos-los-configtoml", "docs/adr/0006-permisos-con-alcance-de-ruta-bash-con-patrones-exa.md"]
body_sha256 = "ae9802eb078059599dcbdbf0e5bbfc33c2ca0af9a93a6b69c06228416eadd58c"
+++
## Contexto
El ADR 0006 solo verificaba `permissions.toml`. Pero `scheduler.toml` (topes de gasto, concurrencia, espera de bloqueos), `models.toml` (modelos y efforts), `repos.toml` (repos escribibles) y `runner.toml` (versión validada) gobiernan igual la seguridad, y se leían antes de verificar nada.

## Decisión
El arranque exige que cada `config/*.toml` esté rastreado y sin cambios respecto a HEAD (modificado, preparado sin commit, borrado, nuevo, ignorado o repo sin commits), se verifica ANTES de interpretar ninguna configuración con un `GitGuard` de solo lectura que no depende de `repos.toml`, e informa todos los problemas a la vez. `Bootstrap` entrega además `scheduler.toml` ya verificado.

## Consecuencias
Detecta cambios que no pasaron por un commit visible, no a quien tenga acceso al repositorio y comprometa la alteración.
