+++
number = 38
title = "Explorador y analista en opus sin herramientas sobre un dossier del orquestador"
status = "accepted"
date = "2026-11-26"
supersedes = []
evidence = ["config/models.toml", "config/permissions.toml", "src/orquestador/agents/dossier.py", "tests/test_dossier.py", "tests/test_explorer_flow.py"]
body_sha256 = "dfd191cc70266ef4853c4493d1ab8c72172c1cb930a2a1261e15e2bcaba1fda4"
+++
## Contexto
Los `.md` del ADR 0038 se citaban en `config/scheduler.toml`, en el commit 7cdf8d9 y en `config/limits.toml`, pero el archivo nunca se escribió,
así que la numeración quedó con un hueco (1..37). El cambio que se cita sí existe: el analista pasó a planificar con opus sin herramientas,
apoyado en un explorador barato y en un dossier que construye el orquestador (S11c: 0.22 USD por plan con un dossier de 40k).

## Decisión
1. `explorador` (sonnet, esfuerzo bajo, solo Read/Grep/Glob) localiza archivos y rangos antes del analista. No planea.
2. `agents/dossier.py`: el orquestador (no un agente) lee los rangos dentro del worktree, con las mismas exclusiones de rutas protegidas,
   numera las líneas y limita el total a 40k caracteres con aviso de truncado. El CLAUDE.md del repo se incluye.
3. `analista` usa opus con esfuerzo medio y SIN herramientas (`context_only`): recibe el dossier. Si pide más contexto (`needs_context`),
   hay una sola vuelta extra; lo que quede sin resolver pasa a preguntas abiertas.
4. La reserva calibrada por agente del analista se retira; rige la reserva de opus (0.80 USD) hasta tener al menos 3 corridas reales.
5. El tope de 1.00 USD por lanzamiento del analista queda en `config/limits.toml`.

## Consecuencias
- Un plan cuesta una llamada de opus sin herramientas y, cuando hace falta, una exploración barata con sonnet.
- El analista no puede leer el repo por su cuenta: todo lo que necesita debe estar en el dossier o pasar a preguntas abiertas.
- La reserva de opus es conservadora hasta tener medición propia del analista.
