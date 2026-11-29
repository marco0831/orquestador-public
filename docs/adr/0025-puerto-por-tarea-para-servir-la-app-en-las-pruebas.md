+++
number = 25
title = "Puerto por tarea para servir la app en las pruebas E2E, asignado en memoria"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa8-verificaciones.md — 82a-preparacion-en-el-orquestador", "tests/test_ports.py"]
body_sha256 = "31e6e0970c67599a9d53aacb22f68eda40f4e4172e93ae80c6c534a6865c4747"
+++
## Contexto
Con `max_concurrent_tasks = 2`, dos tareas que sirvan la misma app para Playwright chocarían en el mismo puerto. Un puerto fijo por repo no basta (dos tareas del mismo repo) y uno aleatorio no es reproducible ni auditable.

## Decisión
`PortAllocator` (`src/orquestador/ports.py`) asigna un puerto por tarea del rango `[ports]` de `scheduler.toml` (base 4400, 100 puertos). El punto de partida es `sha256(task_id) % count`, estable por tarea; si lo tiene otra tarea o lo ocupa un proceso ajeno (se prueba con un `bind` real a 127.0.0.1, sin `SO_REUSEADDR`), se sondea linealmente con vuelta al inicio. `acquire` y `release` son idempotentes y el rango agotado lanza `NoFreePort`: nunca se entrega el puerto de otra tarea. La reserva vive en memoria, igual que las reservas de gasto (ADR 0022): el candado de instancia garantiza un solo orquestador y la reserva muere con el proceso, como los runs. El nodo `verify_e2e` la toma antes de lanzar al agente y la libera en un `finally` (éxito, fallo, cancelación); llega al agente y al comando como `E2E_PORT`, que la configuración de Playwright (8.1b) lee para `webServer` y `baseURL`.

## Consecuencias
Entre probar que el puerto está libre y que el servidor lo enlace hay una ventana pequeña: la reserva y `reuseExistingServer: false` la acotan y un choque falla con un error claro en vez de usar un servidor ajeno. El rango 4400-4499 se confirmó con la persona; si algo suyo lo usa, se cambia en `scheduler.toml`.
