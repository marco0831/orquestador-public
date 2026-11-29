+++
number = 11
title = "Contexto por archivo temporal y memoria local tratada como dato no confiable"
status = "accepted"
date = "2026-11-15"
supersedes = []
evidence = ["docs/etapa6-verificaciones.md — s17", "docs/etapa6-verificaciones.md — append-system-prompt-file"]
body_sha256 = "94b7c9c05f9db710ff593f8d4b8c804b20303b45dc2badcd58c189e85dbddb61"
+++
## Contexto
Las notas de tareas anteriores se reinyectan en prompts futuros: es una vía de inyección persistente. Además, la línea de comandos de Windows no admite contextos grandes (31 000 caracteres pasan, 32 500 fallan con WinError 206).

## Decisión
El runner entrega el contexto (registro + `AGENTS.md` + memoria) por `--append-system-prompt-file` con un archivo temporal fuera del alcance de los agentes, borrado siempre al terminar; el tope es de presupuesto de contexto (40 000 caracteres), no de línea de comandos. La memoria (`.orchestrator/`, solo escribe el orquestador, nunca publicada) se sanea, se enmarca como DATOS NO CONFIABLES y las convenciones aprendidas son propuestas hasta que se confirman con `memory approve`. S17: enmarcada, 0/10 obedecieron una instrucción plantada; sin enmarcar, 10/10.

## Consecuencias
El enmarcado reduce el riesgo pero no es una garantía (n=5 por condición, un solo modelo); la contención real sigue siendo la capa 3 y los permisos.
