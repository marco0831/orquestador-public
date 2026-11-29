+++
number = 40
title = "Revisor sin herramientas con contexto del orquestador y medición del ADR 0038"
status = "accepted"
date = "2026-11-29"
supersedes = []
evidence = ["config/permissions.toml", "config/limits.toml", "src/orquestador/agents/review_context.py", "src/orquestador/agents/dossier.py", "tests/test_review_context.py", "tests/test_dossier.py"]
body_sha256 = "36ebaabd6423e4a7c70fe6636d47bb2a3fed5ee91d53895300c6bdd412e23b01"
+++
## Contexto
El ADR 0038 dejó al analista en opus sin herramientas sobre un dossier del orquestador. La Etapa 11 añadió dos cambios que no estaban
en ese ADR y faltaba la medición con tareas reales (Fase 4 de `docs/etapa11-plan.md`).

## Decisión
1. Dossier: un archivo de 400 líneas o menos se entrega completo aunque el explorador pida rangos; el explorador pide unidades completas
   (función, método o clase). Objetivo: evitar la vuelta extra de opus pidiendo más líneas.
2. `code_reviewer` pasa a `context_only` (sin herramientas), en opus con esfuerzo medio. El orquestador arma su contexto
   (`agents/review_context.py`): CLAUDE.md del repo, contenido completo tras el cambio de los `plan_files` y usos de los símbolos
   cambiados fuera del plan (búsqueda en Python por regex para TS y Java; 15 símbolos x 10 apariciones, 2 líneas de contexto).
   Presupuesto `review_context_chars` = 80000, aparte del diff (`max_diff_chars`).
3. `review_passes` no aprueba si se truncó el diff o algún archivo del plan; si solo se recortan los usos, puede aprobar y el revisor
   lo sabe. El ADR 0038 queda aceptado con esta medición.

## Medición (Fase 4, modo verify, 2026-11-28)
- INV261030-30 (staffpanel): hasta GATE-PLAN 0.69 USD; revisor 0.27; total 1.17. Build, unit y revisión en verde.
- INV261030-131 (candidato): hasta GATE-PLAN 0.78; revisor 0.47; total 1.59. Build, unit y revisión en verde.
- SCRUM-4612 (metria): hasta GATE-PLAN 1.09; revisor 0.28; total 1.61. Build, unit y revisión en verde.
- Referencia anterior (SCRUM-4377-b, ADR 0038 sin estos cambios): 1.62 USD solo hasta GATE-PLAN; revisor con herramientas 0.31.

## Consecuencias
- Hasta GATE-PLAN el costo bajó entre 33 y 57 por ciento. Aún hay hasta 3 llamadas a opus antes del gate (analista, vuelta
  `needs_context` y revisión por UX); bajar la de UX (`ux_apply` minor a major) queda como opción pendiente.
- El revisor cuesta igual o menos que antes salvo en cambios con muchos archivos completos (0.47 con 7 archivos).
- El revisor no puede buscar fuera de lo que el orquestador le da: los usos son una pista por nombre, no una lista exhaustiva.
- Un repo sin AGENTS.md (staffpanel) deja al revisor solo con CLAUDE.md y las convenciones del prompt.

