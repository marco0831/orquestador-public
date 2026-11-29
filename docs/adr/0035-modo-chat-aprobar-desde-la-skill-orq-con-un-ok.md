+++
number = 35
title = "Modo chat: aprobar desde la skill /orq con un ok"
status = "accepted"
date = "2026-11-22"
supersedes = []
evidence = ["src/orquestador/auto_cierre.py", "src/orquestador/gates_api.py", "src/orquestador/cli.py", "tests/test_chat_mode.py"]
body_sha256 = "b652e8d7d14115c0ed8698abe5f2f92e64eed04ee89ce3c07f348f6bd380e548"
+++
## Contexto
Los gates (GATE-PLAN y GATE-RELEASE) y las confirmaciones de `run --real` y `jira take` exigen consola real y teclear id o hash. La persona responsable los encontró tediosos y pidió que un agente en el chat (skill `/orq`) le proponga la tarea y, con su "ok", la ejecute, conservando el modo anterior como opción.

## Decisión
1. Variable única `[gates] chat` en `config/scheduler.toml`, por defecto `false`. Apagada, todo funciona como antes.
2. Con `chat = true`:
   - `run --real --chat` y `jira take --chat` no piden teclear el id ni la clave.
   - `gate approve|reject <id> --chat <hash8>` decide SOLO GATE-PLAN sin TTY, como usuario `chat:<persona>`, atado al prefijo del plan_hash mostrado.
   - GATE-RELEASE se aprueba solo como `auto:release_green` si la evidencia está en verde (build/unit/e2e, review OK, sin halt) y no hay motivos de ADR; si no, queda para la consola.
   - GATE-CIERRE y HUMAN-INTERVENTION siguen siendo de consola.
3. La skill `/orq` propone repo, modo, tope y HU, y solo actúa tras un "ok" explícito del usuario en el chat.

## Consecuencias
- Riesgo aceptado: un agente con acceso a la sesión puede aprobar GATE-PLAN en nombre de la persona. Lo acotan el plan_hash, el tope de gasto, que `gates.chat` esté encendido y que la bitácora registre `chat:<persona>`.
- Con ADR 0034 (push directo a dev), un release en verde llega a `dev` sin revisión humana del diff.
- Apagar `chat` restaura el modelo de consola real sin cambios de código.
