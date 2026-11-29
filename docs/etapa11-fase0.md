# Etapa 11 / Fase 0: experimento S11 (agentes sin herramientas)

Fecha: 2026-11-26. Claude Code 2.1.326 (= validated_version). Script: `scripts/etapa11_s11.py`. Gasto total: 0.348 USD (tope 2.00).
Detalle: `%LOCALAPPDATA%\orquestador\logs\experimentos\s11.json`; streams en `logs\probes\s11-*.jsonl`.

## S11a/b: cómo quitar herramientas (haiku/low, señuelo en cwd)
| Variante | Herramientas en init | Uso real | Resultado |
|---|---|---|---|
| A1 `--tools ""` | solo `StructuredOutput` | ninguna | **PASA** |
| A2 solo `--disallowedTools <integradas>` | 16 extra (ToolSearch, Cron*, RemoteTrigger, SendMessage, Workflow…) | **ToolSearch `select:Read`** | **FALLA** |
| A3 A1 + A2 | solo `StructuredOutput` | ninguna | **PASA** |

- `--json-schema` se implementa como la herramienta `StructuredOutput`: no cuenta como herramienta de trabajo.
  La primera corrida marcó todo como FALLA por contarla (error del script, corregido).
- Una lista negra no basta: deja herramientas no integradas y el modelo intenta cargar `Read` con ToolSearch.
- **Decisión propuesta (Fase 1)**: `context_only` = `--tools ""` + `--disallowedTools` (integradas + las 16 vistas en A2).

## S11c: planificador sin herramientas con dossier (metria, 39 781 caracteres, 13 archivos)
| | sonnet/medium | opus/medium |
|---|---|---|
| Costo | 0.123 USD | **0.219 USD** (×1.8) |
| Duración | 23.3 s | 22.7 s |
| Turnos | 3 | 2 |
| Tokens (out / cache_creation / cache_read) | 2 477 / 24 079 / 22 594 | 1 865 / 22 666 / 0 |
| Esquema válido / herramientas usadas | sí / 0 | sí / 0 |
| plan_files | asignar.html, asignar.scss | asignar.ts, asignar.html |

Observaciones de calidad (n = 1, no concluyente):
- Ambos detectan que el dossier se truncó y que el código de `metria/*` no está. Ambos preguntan si se cuenta la lista filtrada o el total
  (`listActive` con `size: 100`).
- **Opus detecta que `app.routes.ts` no enruta `AsignarComponent`**, es decir, que la vista elegida podría no estar visible. Sonnet no lo detecta.
- Sonnet planea solo plantilla+estilos; Opus usa una señal `computed` en el componente (coherente con AGENTS.md: signals).

## Costo frente al histórico (runs reales, `domain.sqlite`)
- analista (sonnet con herramientas): 16 runs, promedio 0.117, máximo 0.254 USD.
- Planificador opus sin herramientas: 0.219 (1 muestra). **Sumando el explorador (sonnet/low, sin medir), la fase previa al gate
  cuesta MÁS que hoy**. El objetivo es la calidad del plan, no el ahorro.
- code_reviewer (opus con herramientas): 8 runs, promedio 0.199. Sin herramientas se espera un costo menor o igual; se mide en la Fase 3.

## Hallazgo extra: se cargan las configuraciones del usuario
- En init aparecen los agentes del plugin `<org>-sdd`, skills y 94 slash commands. Opus preguntó por «la regla en la spec… firmarla (G1)»,
  algo que no está en el dossier ni en el prompt: **el contexto del usuario se filtra al agente**.
- Fase 1: medir `--setting-sources project` (o vacío) y `--disable-slash-commands` en agentes `context_only`; el criterio es que init no traiga
  agentes/skills del usuario y que el plan no cite reglas externas.

## Checkpoint 0
- [x] Se puede lanzar sin herramientas con salida estructurada (A1/A3).
- [x] Opus sin herramientas produce un plan válido usando solo el dossier.
- [ ] Decisión del usuario: aceptar el costo mayor antes del gate a cambio de un plan de más calidad, y pasar a la Fase 1.
