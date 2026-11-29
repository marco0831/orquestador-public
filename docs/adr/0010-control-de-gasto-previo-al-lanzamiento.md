+++
number = 10
title = "Control de gasto previo al lanzamiento"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/s1-s6-experimentos.md — S2", "docs/etapa4-verificaciones.md — 2-diseno-implementado"]
body_sha256 = "a3445cbc1a06c4c063dd6d70446e0649a5d60fc06ef7ba56088f61e926bee234"
+++
## Contexto
`--max-budget-usd` no frena el gasto de un turno y una corrida fría de sonnet con herramientas llegó a costar 0.38 USD.

## Decisión
`SpendGuard` verifica, antes de crear el run, el acumulado por tarea (5.00 USD) y global por día local (20.00 USD) más una reserva por modelo (haiku 0.05, sonnet 0.40, opus 0.80). Si excede, no se lanza el agente ni se crea ningún run.

## Consecuencias
Las reservas fueron calibradas con contextos de ~95k tokens y deben recalibrarse con agentes reales (Etapa 7).
