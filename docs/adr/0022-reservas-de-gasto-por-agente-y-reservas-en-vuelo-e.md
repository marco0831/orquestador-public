+++
number = 22
title = "Reservas de gasto por agente y reservas en vuelo en memoria"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 412-c0-c2-reservas-por-agente-y-en-vuelo", "scripts/etapa7_calibracion.py"]
body_sha256 = "b82999c910be5063993605018cf1bcd1afe95d0eeec6a7a79bc297fa127c7884"
+++
## Contexto
Los topes (5 USD por tarea, 25 USD al día) son solo un freno contra ciclos; la cuenta es empresarial y el costo no decide. Pero el freno tenía dos defectos: las reservas eran por modelo y no por agente (el analista medía 0.176 y reservaba 0.40) y `SpendGuard.check` solo sumaba costos ya registrados, de modo que con dos tareas simultáneas ambas pasaban el freno a la vez.

## Decisión
La reserva puede calibrarse POR AGENTE en `scheduler.toml` (`reserve_by_agent_usd`), con respaldo en la del modelo. La regla es ceil(2 × máximo observado) y SOLO con 3 o más corridas reales; `scripts/etapa7_calibracion.py` (solo lectura) la calcula. Hoy solo el analista cumple la muestra (0.40 → 0.36); el resto conserva la reserva conservadora de su modelo. Además `SpendGuard` reserva EN MEMORIA cada run en vuelo (`reserve`/`release`, atómico en el bucle de eventos) y cuenta esas reservas en los tres topes. Si el tope salta SOLO por lo que otros runs tienen en vuelo, el lanzamiento ESPERA a que alguno termine (`reserve_wait`); un tope real (lo gastado, o una reserva que no cabe ni sola) lanza como antes. No hay migración v6: el candado de instancia garantiza un solo orquestador y, tras una caída, la recuperación ya mata los runs huérfanos; la reserva en memoria muere con el proceso.

## Consecuencias
Con muestras tan chicas (opus: 1 corrida; implementer: 1; UX: 2) la recalibración es casi nula por diseño; se repite con más datos. La reserva en memoria no sobrevive a una caída, y eso es correcto porque tampoco sobreviven los runs.
