# Etapa 10b: autonomía operativa

Estado (2026-11-19): **10b.1–10b.5 + TUI backlog** en código.

## Objetivo
Intervenir solo en decisiones de riesgo (PLAN, RELEASE, HUMAN-INTERVENTION, CIERRE si no está en verde).

## Hecho
1. **`run --watch`**: espera gates/locks y reanuda; `watch.poll_s` en `scheduler.toml`; mensajes al reanudar / auto-cierre / retire.
2. **Auto GATE-CIERRE `when_green`**: `gates.cierre = "when_green"`; usuario `auto:when_green`; misma huella/transacción. PLAN/RELEASE/HUMAN nunca auto.
3. **Auto-retire limpio**: `retire.auto_clean_on_done = true`; si hay cambios sin confirmar, no toca nada.
4. **TUI Backlog** (`docs/backlog.toml`): colores, filtro (`f`), agrupación por carril (`g`), ciclo de status (`s`), resumen «Ahora:».
5. **Columna estado** de Tareas coloreada.

## Config (`config/scheduler.toml`)
```toml
[watch]
poll_s = 1.0
[gates]
cierre = "when_green"   # o "always"
[retire]
auto_clean_on_done = true
```

## Uso
```powershell
# Consola A
.venv\Scripts\python -m orquestador run --real --watch --tasks E1

# Consola B
.venv\Scripts\python -m orquestador tui   # 2=Backlog; f/g/s
```

## Invariantes
- Sin `--watch`, idle en `waiting_gate` sale.
- Instancia única; confirmación de `--real`; sin auto-merge; PR sigue en borrador.
