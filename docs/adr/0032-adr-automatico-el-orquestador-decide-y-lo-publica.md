+++
number = 32
title = "ADR automático: el orquestador decide y lo publica con el cambio"
status = "accepted"
date = "2026-11-20"
supersedes = []
evidence = ["src/orquestador/adr_flow.py", "tests/test_adr_flow.py"]
body_sha256 = "63fad6858cca9cf6081811632385d2d8c0f61a59c549db83ea7e4d32e71fdc4d"
+++
## Contexto
Las tareas dejaban contexto solo como resumen en `.orchestrator/` (local, nunca publicado). Las decisiones de arquitectura de cada cambio se perdían: nadie las escribía y los agentes de tareas futuras no las conocían. La persona responsable pidió que el orquestador decida solo cuándo registrar una decisión y que la publique.

## Decisión
El ORQUESTADOR (no un agente) decide con reglas deterministas (`adr_flow.reasons`) si una tarea deja ADR: propuesta del analista (`AnalystOutput.adr`), cambio en `package.json`, rutas o federación, servicio de API creado, o riesgo `high` aceptado en GATE-PLAN. Sin propuesta, el cuerpo se arma del análisis con una plantilla (evidencia `auto`), sin otra llamada a un modelo.
- Modo `full`: se escribe en `docs/adr/` DENTRO del worktree tras `final_validator` y antes de GATE-RELEASE, como `accepted`. Entra en el árbol y en el `release_hash`, `gate show` muestra su texto completo y se publica en el MISMO commit y PR que el cambio. No hay commit ni push aparte.
- Modos sin publicación: `.orchestrator/adr/` del repo, `proposed`; se acepta o rechaza con `adr ok|no` (consola real y número tecleado).
- `docs/adr/**` es del dueño `orchestrator`: el contrato del plan lo rechaza y la capa 3 por delta lo bloquea para todo nodo con agente; solo la barrera del cierre (`release`) lo admite.
- Los ADR `accepted` (publicados y locales) se inyectan en el contexto de tareas futuras como DATOS NO CONFIABLES (presupuesto 4000 caracteres); los `proposed` nunca.
- Un fallo al escribir el ADR no tumba la tarea: queda en `adr.error` y en el cuerpo del PR.

## Consecuencias
Las decisiones quedan versionadas en Git junto al código que las motiva, y los agentes las reciben como contexto. GATE-RELEASE sigue siendo el único punto de publicación (no se relaja ADR 0005 ni 0019). Las reglas pueden producir ADR de poco valor (p. ej. un riesgo `high` trivial); se ajustan en `adr_flow`. Pendiente de verificar: si los repos de microfronts aceptan `docs/adr/` o su `AGENTS.md` pide otra carpeta.
