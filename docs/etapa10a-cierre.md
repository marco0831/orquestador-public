# Cierre de la Etapa 10a (TUI con Textual)

Estado (2026-11-19): **cerrada en lo técnico.** Lo único sin evidencia es la **prueba manual de la TUI en consola real de Windows**: no consta un resultado, así que queda **PENDIENTE** (procedimiento en `docs/pendientes-persona.md`, «Prueba manual de 10a.2»). Solo documentación: este cierre no cambia código.

## 1. Qué se hizo y con qué evidencia
| Sub-etapa | Commit | Qué | Evidencia |
|---|---|---|---|
| **10a.1** | `0f17fb9` | TUI de SOLO LECTURA (`orq tui`): tareas, evidencia congelada con verificación (VERIFICADO / ALTERADO / FALTA), logs con resumen y cola limitada, costos del día (misma cuenta que los topes), `worktree list`. Base con `mode=ro` + `query_only`; no crea ni migra. Texto siempre literal (`rich.text.Text`, sin markup ni ANSI). Dependencias fijadas: textual 8.2.8, mdit-py-plugins 0.6.1, platformdirs 4.14.5, linkify-it-py 2.2.0, uc-micro-py 2.0.0. | Suite completa 1058 pruebas OK. 4 mutaciones detectadas: quitar `mode=ro`, activar markup (render y pantalla), escribir desde una vista. |
| **10a.1b** | `b26284e` | `T.decide_gate` transaccional: `BEGIN IMMEDIATE`, relectura del gate dentro (sigue `pending`, mismo `plan_hash`), comprobación final dentro de la transacción, `rowcount == 1`, `busy_timeout` de 30 s (`db/tasks.py`), error «el gate ya fue decidido por … el … como …». La CLI ya no imprime «Registrado» si no cambió la fila. Corrige el riesgo hallado al analizar aprobar durante un run activo (éxito falso del segundo decisor). El checkpointer (`saver.setup()`) no bloquea con un run escribiendo: medido, 0,00 s. | Suite completa 1070 pruebas OK (462 s). 5 mutaciones detectadas: sin chequeo de rowcount, decidir fuera de la transacción, sin `busy_timeout`, comprobación del snapshot fuera de la transacción, no comparar el `plan_hash` releído. |
| **10a.2** | `9a589b5` | Decidir gates desde la TUI. `gate_flow.py` (presentar → congelar → decidir) compartido por la CLI y la TUI; la decisión es SIEMPRE `gates_api.decide`. Pantalla de decisión: prefijo de 8 caracteres (o `RECHAZAR`), paso de confirmación, y en GATE-RELEASE hash completo, destino, ramas y «PR EN BORRADOR; NO es merge». Consola real al arrancar y al decidir (sin ella, solo lectura). Pegado ignorado en el campo como freno de uso, NO garantía (`docs/modelo-amenaza.md` § 1.7). Solo `tui/decide.py` abre conexiones de escritura, por operación. | Suite completa 1082 pruebas OK (registrado al cierre de 10a.2 en `docs/etapa9-plan.md`). 9 mutaciones detectadas, verificadas de nuevo el 2026-11-19 (`scripts/mutants/tui_10a2.py`): a–g y las dos del GATE-PLAN («decidir sin hash vivo», «decidir sin `gates_api.decide`»). |
| **10a.3** | `25e892b` | GATE-CIERRE ligado a una HUELLA de estado (base, árbol con el índice temporal de 9.5 y resultados del arnés). Se fija al abrir el gate y se compara con la viva dentro de la transacción de la decisión; si cambió, bloquea nombrando el componente y se recupera como GATE-RELEASE (rechazar y crear tarea nueva). Esquema v8: tabla `gate_fingerprints` inmutable (triggers). `init_db` ya no migra solo: la v8 es explícita (`scripts/etapa10a3_migrate_v8.py`). | 7 de 7 mutaciones detectadas (`scripts/mutants/cierre_10a3.py`). Medición: 2,3 s por cálculo del árbol. Ensayo de la v8 sobre una COPIA de la base real: `RESULTADO: OK`, 10 comprobaciones (detalle en `docs/etapa10a3-plan.md` § 7.3). |
| **10a.3b** | ver nota | Fail-closed: aprobar GATE-CIERRE exige la huella (`allow_no_fingerprint=False` por defecto; solo ayudantes de pruebas heredados la pasan; prueba AST que ningún módulo de `src/` la usa). Backlog de ignorados documentado (`docs/etapa10a3-plan.md` § 8.2). | Suite completa 1107 pruebas OK (538 s); suite rápida 716 OK. 2 mutaciones detectadas (`scripts/mutants/cierre_10a3b.py`). |

Nota sobre 10a.3b: el reporte de la persona dice que está commiteada, pero en el checkout donde se redactó este cierre `HEAD` era `25e892b` y sus archivos aparecían sin commitear. Verificar con `git log` antes del commit de este cierre.

## 2. Migración v8 (hecha)
La persona migró la base real a v8. Verificado en SOLO LECTURA el 2026-11-19:
- `schema_version` = 8; `PRAGMA integrity_check` = `ok`; `foreign_key_check` vacío.
- `gate_fingerprints` existe y está vacía (0 filas: ningún GATE-CIERRE se ha abierto desde la v8).
- Conteos iguales a los de la copia ensayada: 58 tareas, 11 gates, 322 runs, 320 costos, 2 evidencias de gate.
- Respaldo de la v7 presente en `data\backup\` (`domain.v7.20261119T175158.sqlite`).

## 3. Límites conocidos (aceptados)
- La decisión de GATE-CIERRE lleva ~2,3 s con el cerrojo de escritura tomado; otros escritores esperan hasta 30 s. A vigilar si los worktrees crecen.
- La huella no se muestra en la evidencia (solo se calcula al abrir y al decidir).
- Un `run --stub-nodes` no puede aprobar GATE-CIERRE (no hay worktree).
- Gates abiertos antes de la v8 no tienen huella: se rechazan y se recuperan con una tarea nueva.
- El freno del pegado en el campo no es una garantía si el pegado llega como teclas (Windows).
- La aprobación desde la TUI no toma `InstanceLock`; la protección es la transacción de `decide_gate`.
- Capa 3 y huella no ven cambios en archivos IGNORADOS (ver § 4, punto 4).
- Fuera de 10a: error de limpieza intermitente en `tests.test_cli_run.CliRunTests.test_real_run_also_takes_the_instance_lock_first` bajo carga paralela (no investigado).

## 4. Siguientes pasos
0. **Etapa 10b (autonomía operativa):** `run --watch` — ver `docs/etapa10b-plan.md` (10b.1/10b.2 implementados; 10b.3–10b.5 pendientes).
1. **Prueba manual de la TUI en consola real de Windows** (PENDIENTE de la persona): `docs/pendientes-persona.md`, «Prueba manual de 10a.2», con tareas M-A, M-B y M-C en una base temporal. Incluye comprobar el pegado (§ 1.7 del modelo de amenaza).
2. **`full` en metria y candidato.** Cambio de `config/` bajo integridad, de la persona, y solo con evidencia: revisar el GATE-RELEASE completo en cada repo antes de habilitarlo.
3. **Caché del baseline por SHA.** MEDIR primero (cuánto tarda el `npm test` de baseline por tarea y cuántas veces se repite el mismo SHA de `origin/dev`); si el costo es despreciable, no se implementa.
4. **Capa 3 sobre archivos ignorados** (`docs/etapa10a3-plan.md` § 8.2): marcar cambios en ignorados fuera de `node_modules`, `.angular`, `dist`, `test-results`, `playwright-report` y `coverage`. Costo de ejecución sin medir.
5. **Tareas de producto en metria:** `role="group"` y comentarios E2E en inglés (la lista completa la define la persona).
6. **Pendientes de la persona** (`docs/pendientes-persona.md`, «Antes de 9.7», puntos 1 y 2): protección de `dev` y plan de la organización; PAT fine-grained para `gh` (si la organización lo permite).
