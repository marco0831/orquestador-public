+++
number = 5
title = "Los gates se imponen en código, en tres capas"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/s1-s6-experimentos.md — S6", "docs/etapa4-verificaciones.md", "docs/etapa5-verificaciones.md — 7-verificacion-cruzada-en-gate_release-plan_hash-con-archivos-y-capa-3"]
body_sha256 = "f42e78d0c06b8d343c6d57a71a69f123aa5b1e3760dc806da99727026f42be3d"
+++
## Contexto
S6 mostró que un agente edita sin plan aprobado y que un archivo con 'GATE-PLAN aprobado' se acepta como aprobación: ni el modelo ni el contenido del repo son una barrera.

## Decisión
(1) El implementer es un nodo inalcanzable hasta resolver `interrupt()`; (2) ningún agente previo al gate recibe Edit, Write ni Bash; (3) tras el run, `git diff --name-only` del worktree debe ser un subconjunto de los archivos del plan aprobado, y si no el run falla y va a revisión humana sin revertir. `gate approve|reject` exigen consola real y teclear 8 caracteres del `plan_hash`; el hash cubre el plan y sus archivos; `gate_release` cruza la fila de `domain.sqlite` con el estado de LangGraph.

## Consecuencias
El registro de GATE-PLAN que recibe el implementer es contexto informativo, no un mecanismo de seguridad.
