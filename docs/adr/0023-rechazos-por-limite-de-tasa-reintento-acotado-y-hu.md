+++
number = 23
title = "Rechazos por límite de tasa: reintento acotado y HUMAN-INTERVENTION, sin contar como fallo del agente"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 415-c5-limite-de-tasa", "tests/test_rate_limit.py"]
body_sha256 = "df8d7b3866c166d1a09c2c5960e96d7a0efd0027f9e2875c9ecf0e8d8a342d9e"
+++
## Contexto
Un rechazo por límite de tasa o de uso no es un error del agente: reintentarlo como tal gastaría los reintentos de contrato o los de reviewer→implementer y fallaría la tarea por algo transitorio. Nunca se capturó un rechazo real, así que el formato exacto es un **[supuesto]**.

## Decisión
El `StreamParser` detecta varias señales (evento `rate_limit_event` con estado distinto de allowed/allowed_warning, HTTP 429/529, texto de límite en un resultado con error, o stderr). `ClaudeRunner.run` reintenta con espera creciente y tope de intentos (`[rate_limit]` en `runner.toml`: 4 intentos, 30 s × 2, techo 300 s), cada intento es un run propio con su verificación de gasto y sin reservas retenidas durante la espera. Agotados los intentos lanza `RateLimited`, que NO es `AgentFailed`: el nodo lo convierte en `halt` + `rate_limited_node`, el grafo manda la tarea a HUMAN-INTERVENTION con el motivo (y la hora de reinicio si el evento la informó), no consume los reintentos reviewer→implementer, y al aprobar se retoma ESE nodo sin reiniciar el contador. Si aún no hay plan, se pone un marcador con hash para que `gate show` y la decisión funcionen.

## Consecuencias
Si el formato real difiere de lo supuesto, un rechazo se tratará como error del agente (falla la tarea con su motivo) hasta ajustar la detección: la primera vez que ocurra hay que revisar el log del run. El analista y el UX son un solo nodo: si el UX agota los intentos, se repite también el análisis.
