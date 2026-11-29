+++
number = 39
title = "Sin topes de gasto por tarea ni diarios; aviso diario sin frenar"
status = "accepted"
date = "2026-11-26"
supersedes = []
evidence = ["src/orquestador/spend.py", "src/orquestador/config/scheduler.py", "src/orquestador/runner/runner.py", "config/scheduler.toml", "tests/test_spend_sin_topes.py"]
body_sha256 = "eb32b535a4d2f069c040c02123a3052546230617c062b1fe23fd0aafb4fcf6db"
+++
## Contexto
El ADR 0010 fijó topes de gasto por tarea (5 USD), diarios (20 USD en el texto; 25 USD en `scheduler.toml`) y reservas por modelo, como freno
contra ciclos descontrolados. La decisión del dueño del producto ahora es no frenar por gasto: el costo no es criterio de decisión y el riesgo
se vigila con un aviso, no con un bloqueo. Este ADR modifica SOLO la parte de topes del ADR 0010; las reservas por modelo y por agente siguen
vigentes porque sirven para el cálculo de `check()` cuando hay un tope configurado.

## Decisión
1. `scheduler.toml`: `per_task_usd` y `global_daily_usd` son opcionales; sin valor, no hay tope. Si se fijan, deben ser > 0.
2. `SpendGuard.task_cap()` devuelve `None` siempre, incluido `tasks.max_usd` (el `--max-usd` de `tasks create`). `check()` solo evalúa los
   ámbitos con tope configurado; el tope de la ejecución (`--max-usd` de `run` y `auto`) se mantiene.
3. Aviso diario, sin frenar: `alerta_diaria_usd` (200.00 USD). Tras registrar el costo de un run, si el gasto del día local cruza el umbral,
   se marca el día en la tabla `spend_alerts` (creada con `CREATE TABLE IF NOT EXISTS`) y se envía un único aviso por ntfy en segundo plano.
   El día se marca ANTES de enviar: a lo sumo un intento por día. Si el envío falla, el run continúa y no se reintenta ese día.
4. Excepción a la regla de `notify.py`: este aviso, y solo este, incluye el total del día.
5. `--max-usd` de `tasks create` solo exige > 0.

## Consecuencias
- Sin topes, un ciclo descontrolado puede gastar sin límite hasta que alguien vea el aviso. El aviso no detiene nada.
- El gasto sigue registrado en `costs` y `task_spent`/`daily_spent` para la TUI y la auditoría.
- La tabla `spend_alerts` se crea de forma idempotente al primer aviso; no es una migración versionada. Si se quiere registrarla como
  versión de esquema, hay que hacerlo en un ADR y una migración aparte (pendiente).
- Las pruebas de `reserve_wait` siguen funcionando porque usan un tope configurado explícitamente.
