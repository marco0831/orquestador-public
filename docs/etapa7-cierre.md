# Cierre de la Etapa 7 (resto de agentes): borrador para decisión de la persona

Estado: **CERRADA el 2026-11-16 por la persona** (decisiones del §4 respondidas; ver abajo). Lo abierto se traslada a las Etapas 8-10. Evidencia detallada: `docs/etapa7-verificaciones.md` (§§ 4.10-4.17), `docs/criterios-bloqueantes.md` y los ADR 0016-0024.

## 1. Qué se construyó
- **Fase A:** migración v3 (`interrupted`), verificación cruzada cableada, capa 3 (`verify_changes`) tras cada agente con escritura, `FileLockManager` por `(repo, ruta)`, `node_modules` verificado contra el lockfile, memoria cableada.
- **Fase B:** bitácora `node_journal` (v4, migrada en la base real con respaldo y comparación), recuperación sin reejecución de nodos con escritura, integridad de `config/` contra el commit, modos `analysis` y `experiment`, **GATE-CIERRE** (el experimento nunca llega a GATE-RELEASE ni a commit/push), registro `REAL_AGENTS` y `run --real` con condiciones de seguridad.
- **Agentes reales operativos:** analista (sonnet/medium), UX validator (sonnet/low), frontend implementer (sonnet/medium) y code reviewer (opus/medium), con perfiles de permisos con alcance.
- **Fase C:** reservas de gasto por agente y reservas en vuelo en memoria (topes 5 USD por tarea y 25 USD al día como freno contra ciclos, no como criterio de costo); concurrencia segura (candado de Git por repo, worktree en un hilo, cancelación limpia); manejo de límite de tasa (reintento acotado, HUMAN-INTERVENTION sin consumir reintentos reviewer→implementer); límites del contrato declarados en el prompt del analista; `--tasks` acepta `C1,C2` y `C1 C2`.
- **Corridas reales:** A1 (análisis metria, 3/5 contra la referencia, 0 falsos positivos), B1 (ciclo experimental completo, +2 líneas, build exit 0, reviewer opus sin hallazgos), C1+C2 (4 agentes en paralelo en 2 repos; 7 y 9 archivos, igual que la referencia).
- **Defectos reales encontrados por pruebas o corridas** (todos corregidos): carrera de Git entre tareas del mismo repo, tareas huérfanas al cancelar el scheduler, `gate show` sin plan tras agotar el analista, run `running` por cancelación durante la creación del proceso, y varios de las corridas A1/B1 (rechazo por límites del contrato, saltos de línea del requerimiento, UTF-8 redirigido).

## 2. Criterios bloqueantes
**Resueltos o superados:** 1, 2, 3, 8, 9, 10, 12, 13, 17, 19, 21, 22 (y el 20 en lo ya probado).
**Abiertos, con su dueño y si bloquean la Etapa 7:**
| # | Tema | Estado | ¿Bloquea el cierre de la Etapa 7? |
|---|---|---|---|
| 20 | `npm start` desde un worktree; rechazo real por límite de tasa (solo se vieron eventos `allowed`; el formato del rechazo es **[supuesto]**) | Sin comprobar | No: queda documentado; revisar el log la primera vez que ocurra un rechazo |
| 4 | Recalibrar reservas y concurrencia | Parcial: solo el analista (0.40 → 0.36); UX 2 corridas, implementer 1, opus 1 | No: se repite con más datos (`scripts/etapa7_calibracion.py`) |
| 7 | `ng test`: `angular.json` de candidato y metria apunta al builder de Native Federation; staffpanel sin verificar | Abierto, **fuera del alcance del orquestador** (cambio en los repos) | **Bloquea `unit_tester` real y la Etapa 8**; el final validator trata «unit no ejecutado» como no aprobado |
| 5, 6, 11 | Perfiles con alcance probados con agentes reales; API Tester; Write+Edit | 5 y 11 tienen evidencia en A1/B1/C1/C2 (el implementer creó y editó dentro de su worktree) pero no se cerraron formalmente; 6 pendiente | 6 solo si se habilita `api_tester` |
| 14, 15, 16 | Specs sin archivo asociado; reintento siempre desde el implementer; repo no listo deja la tarea `failed` | Abiertos, mejoras | No |
| 23 | Sin comando de limpieza de worktrees/ramas `orq/exp-*` (hoy: `orq/exp-a1/b1/c1/c2`) | Abierto | No |
| 24 | Pruebas de CLI se omiten con `config/` sin comprometer | Mitigado: `scripts/verify_clean_copy.py` | No |

## 3. Qué queda para las Etapas 8-10
- **Etapa 8 (testing):** que la persona corrija `angular.json` (`ng test`) para habilitar `unit_tester`; instalar Playwright tras su gate y habilitar `e2e_tester` con patrones exactos de Bash; verificar `staffpanel` (lockfile ya alineado desde el 2026-11-15); probar `npm start` en worktrees.
- **Etapa 9 (release y Jira):** GATE-RELEASE, push solo desde `RepoManager.push` hacia `refs/heads/orq/*` (GitGuard), Jira por MCP habilitado explícitamente por agente (`strict_mcp_config`), y el flujo de commit hoy manual (la persona lo hace con `!`).
- **Etapa 10 (integral y documentación):** política de retención de logs crudos (hoy sin límite y sin sanear) con `logs purge`; pruebas integrales de punta a punta (análisis → implementación → revisión → tests → release); documentación final; comando de limpieza de worktrees; recalibración con más corridas; capturar y ajustar la detección de un rechazo real por límite de tasa.

## 4. Decisiones de la persona (respondidas el 2026-11-16)
1. Commit de lo pendiente (§4.17, criterios, este documento, `--tasks`): **hecho** (`7a9364f`).
2. Criterios 5 y 11: **el 11 se cierra** con la evidencia de A1/B1/C1/C2; **el 5 queda abierto** hasta probar `e2e_tester` con un agente real.
3. Etapa 8: **avanza en lo que no depende del merge de 8.1a**; `unit_tester` espera al merge.

**Etapa 7: cerrada.**
