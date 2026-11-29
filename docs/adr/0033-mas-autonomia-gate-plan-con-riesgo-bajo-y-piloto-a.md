+++
number = 33
title = "Más autonomía: GATE-PLAN con riesgo bajo y piloto automático por etiqueta"
status = "accepted"
date = "2026-11-20"
supersedes = []
evidence = ["src/orquestador/autopilot.py", "src/orquestador/auto_cierre.py", "tests/test_autonomy.py"]
body_sha256 = "ddd14658fe411afe4dbbd383a3a5677cffc608df64cbe5cef24b6725b82dd778"
+++
## Contexto
La Etapa 10b dejó automático solo GATE-CIERRE (`when_green`) y decidió que GATE-PLAN nunca lo fuera. Cada tarea exigía además tomar el ticket tecleando su clave (`jira take`) y lanzarla tecleando su id (`run --real`, ADR 0021). La persona responsable pidió más autonomía: que el orquestador tome trabajo y avance sin intervención en lo de bajo riesgo.

## Decisión
1. **GATE-PLAN `when_low_risk`** (`scheduler.toml [gates] plan`). El scheduler lo aprueba como `auto:low_risk` solo si `auto_cierre.plan_risk_blockers` no devuelve ningún motivo: análisis validado; esfuerzo `trivial` o `small`; como máximo 3 archivos; sin preguntas abiertas; sin `needs_api`; UX sin `changes_needed`; sin halt; y ningún motivo de ADR (riesgo `high`, rutas o federación, dependencias, servicio de API nuevo, propuesta de ADR). Misma transacción y prefijo del `plan_hash` que una aprobación humana. Por defecto en código es `always`.
2. **`gates_api.decide(auto=True)`**: cada usuario automático decide SOLO su gate (`auto:when_green` → GATE-CIERRE, `auto:low_risk` → GATE-PLAN) y solo aprueba. GATE-RELEASE y HUMAN-INTERVENTION nunca son automáticos.
3. **`orq auto --max-usd X`**: la confirmación pasa de por tarea a por SESIÓN. En consola real la persona ve el alcance y teclea `AUTO`. Desde ahí, cada ciclo toma de Jira solo tickets asignados a ella, en los estados de `[inbox]`, con la etiqueta `[auto] label`; el repo sale de exactamente una etiqueta de `repo_labels`; el modo es `verify` salvo `full_label`. Crea las tareas con `take.prepare` (mismo saneamiento, texto como dato no confiable) y `take.commit_auto` (exige sesión confirmada). La sesión solo ejecuta las tareas que ella tomó, y el tope de gasto cuenta desde el inicio de la sesión.

## Consecuencias
La autorización por ticket pasa a ser la etiqueta de Jira: quien pueda etiquetar un ticket asignado a la persona puede iniciar trabajo de agentes. Se mitiga con el tope de sesión, el tope por ciclo, el diario de `[spend]`, la consola real al iniciar y GATE-RELEASE humano: nada se publica sin la persona. Reemplaza la parte de la Etapa 10b que decía "PLAN nunca automático" y relaja ADR 0021 solo dentro de una sesión de `auto`. `scheduler.toml` y `jira.toml` cambian, así que deben estar comprometidos (ADR 0018) antes de usarse.
