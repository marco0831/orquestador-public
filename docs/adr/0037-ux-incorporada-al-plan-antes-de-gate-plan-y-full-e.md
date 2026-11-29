+++
number = 37
title = "UX incorporada al plan antes de GATE-PLAN y full en candidato y metria"
status = "accepted"
date = "2026-11-25"
supersedes = []
evidence = ["src/orquestador/agents/nodes.py", "src/orquestador/agents/contracts.py", "src/orquestador/agents/prompts.py", "config/repos.toml", "tests/test_ux_apply.py", "tests/test_full_real.py"]
body_sha256 = "d789f192552b0620858607fa36c50be37c56acfa4c9253353e66f8acdf6b3b8c"
+++
## Contexto
UX revisaba el plan del analista, pero sus hallazgos solo se añadían al final como notas: el plan no cambiaba, el implementer los trataba como opcionales y la persona tenía que pedirlos y rehacer la tarea varias veces. Además, `full` solo estaba habilitado en staffpanel.

## Decisión
1. `[gates] ux_apply` en `scheduler.toml` (`off` | `major` | `minor`; en código, `off` por defecto; configurado en `minor`). Si UX devuelve hallazgos de esa severidad o mayor, el analista hace una segunda pasada que reescribe el plan incorporándolos (pasos y archivos) y llena `ux_applied` y `ux_deferred` (con motivo).
2. El plan que ve la persona en GATE-PLAN incluye las secciones «UX APLICADO (obligatorio en la implementación)» y «UX DESCARTADO (motivo)», y el `plan_hash` las cubre.
3. El reviewer exige que cada punto de «UX APLICADO» esté en el diff; si falta, es hallazgo major y vuelve al implementer.
4. `full` se habilita en candidato y metria (`repos.toml`, con su `slug` de GitHub). En metria el push sigue yendo solo a `origin`; `gitlab` sigue prohibido.

## Consecuencias
- Una llamada más al analista solo cuando UX encuentra algo de la severidad configurada.
- La UX se decide una sola vez, en el plan que se aprueba, en vez de rehacer la tarea después.
- candidato tiene `e2e = false`: en `full`, su release se apoya en build, pruebas unitarias y revisión.

