# Etapa 4: grafo LangGraph y scheduler. Verificaciones y mediciones

Fecha: 2026-11-14. Python 3.13.12, langgraph 1.2.19, langgraph-checkpoint-sqlite 3.1.3, Claude Code 2.1.311.
Los nodos del grafo son stubs (no llaman a `claude`); solo la medición de la sección 3 gastó dinero.

## 1. S9 y S7 (`scripts/spike_s7_s9.py`, sin costo)

| ID | Resultado |
|---|---|
| **S9** | **Confirmado.** `SqliteSaver` síncrono con `ainvoke` falla: `NotImplementedError: The SqliteSaver does not support async methods. Consider using AsyncSqliteSaver instead.` `AsyncSqliteSaver(await aiosqlite.connect(path))` + `await saver.setup()` funciona con `ainvoke`, y una conexión nueva recupera el estado del checkpoint. |
| **S7** | **Confirmado.** Tras `interrupt()` y `Command(resume=...)`: `{'pre': 1, 'gate': 2, 'post': 1}`. El nodo previo no se repite; el nodo interrumpido se **reejecuta desde su inicio** (por eso un gate no puede tener efectos antes de `interrupt()`). |

Notas técnicas:
- `AsyncSqliteSaver` se abre en `persistence.open_checkpointer`, que es dueño de la conexión y la cierra.
- LangGraph avisó de que deserializar `NodeResult` sin registrarlo "will be blocked in a future version". Se registra en una lista blanca
  (`ALLOWED_MSGPACK`) y las pruebas del grafo pasan con `LANGGRAPH_STRICT_MSGPACK=true`.

## 2. Diseño implementado

- **Grafo** (`graph/`): `analista → gate_plan → implementer → reviewer ─(observaciones y reintentos ≤ máx)→ implementer`; `reviewer ─(aprobado)→ unit ∥ e2e ∥ api → final_validator → gate_release → release`.
  Superados los reintentos: `human_intervention` (`interrupt()`). `e2e` y `api` devuelven `no_aplica` sin bloquear. Reintentos = revisiones fallidas acumuladas; con `max_retries = 3` el implementer corre como máximo 4 veces.
- **Gates a prueba de agentes** (`gates.py`, `gates_api.py`, `tty.py`, `cli.py`):
  - `gate show <tarea>`: plan completo y `plan_hash`, leídos del checkpoint.
  - `gate approve|reject`: exigen consola real; `approve` muestra el plan y exige teclear los **8 primeros caracteres del plan_hash actual**.
  - La reanudación lleva `plan_hash`; el nodo gate verifica que coincida con el del estado y, si no, rechaza (la tarea queda `cancelled`).
  - `decided_by` = usuario del SO (`getpass.getuser()`). Un `decided_by` vacío también se rechaza.
  - Si el plan cambia tras abrirse el gate, `approve` falla (hash tecleado distinto o hash de la fila distinto del del estado).
  - La decisión solo se registra en `gates`; el **scheduler** reanuda el grafo.
- **Hallazgo de seguridad: `sys.stdin.isatty()` es `True` para `NUL` en Windows** (`< NUL`). Por eso `tty.stdin_is_real_console()` exige además
  `GetConsoleMode` sobre el handle de stdin (falla para NUL y tuberías). Cubierto por tres pruebas.
- **Esquema v2** (migración 1→2): `gates` admite `HUMAN-INTERVENTION`. `init_db` migra bases v1 conservando filas (probado).
- **Scheduler** (`scheduler.py`): prioridad, concurrencia global (`max_concurrent_tasks = 2`), dependencias desde `task_dependencies`, bloqueo transitivo solo de
  dependientes (`failed`/`blocked`/`cancelled`), gate decidido → reanudación, y recuperación de tareas que quedaron `running` tras una caída (`RECOVER`: continúa desde el checkpoint).
- **Control de gasto** (`spend.py`, `config/scheduler.toml`): por tarea 5.00 USD, global 20.00 USD por día (fecha local), reserva por modelo haiku 0.05 / sonnet 0.40 / opus 0.80 [supuesto, recalibrar].
  Se verifica **antes de lanzar**: `ClaudeRunner(guard=...)` lanza `BudgetExceeded` sin crear run ni log.

## 3. Medición de contexto por combinación de herramientas
Todas por el runner (haiku/low, `--setting-sources project`, nonce al final del system prompt, `SpendGuard` activo).

### 3a. Prompt "Responde solo: ok" (no invita a usar herramientas)
| Combinación | num_turns | cacheCreation, 1.er turno | Contexto 1.er turno | USD |
|---|---|---|---|---|
| Read | 1 | 5 320 | 7 001 | 0.00108 |
| Read (repetición) | 1 | 5 327 | 7 008 | 0.00108 |
| Read,Grep,Glob | 1 | 5 322 | 8 556 | 0.00110 |
| Read,Write | 1 | 5 328 | 7 245 | 0.00109 |
| Read,Edit,Write | 1 | 5 324 | 7 589 | 0.00109 |
| Read,Edit,Write (repetición) | 1 | 5 325 | 7 590 | 0.00109 |
| Bash | 1 | 5 529 | 7 976 | 0.00113 |
| Read,Grep,Glob,Edit,Write,Bash | 1 | 5 539 | 10 835 | 0.00116 |
| Read,Grep,Glob + `--disable-slash-commands` | 1 | 5 326 | 8 560 | 0.00110 |
| Read,Grep,Glob + `--exclude-dynamic-system-prompt-sections` | 1 | 5 322 | 8 556 | 0.00110 |
| Read,Edit,Write + `--disable-slash-commands` | 1 | 5 323 | 7 588 | 0.00109 |
| Read,Edit,Write + ambos flags | 1 | 5 322 | 7 587 | 0.00109 |

**El conjunto de herramientas no explica el salto:** del conjunto mínimo (7.0k) al completo (10.8k) hay ~3.8k tokens. Los dos flags no cambian el primer turno.

### 3b. Prompt que fuerza un segundo turno ("Lee target.txt y responde solo con su contenido", `--tools Read`)
| Variante | num_turns | Contexto turno 1 → turno 2 | USD |
|---|---|---|---|
| base | 2 | 7 018 → **47 778** | 0.00993 |
| base (confirmación) | 2 | 7 016 → **63 734** | 0.01317 |
| `--disable-slash-commands` | 2 | 7 015 → 63 740 | 0.01317 |
| `--exclude-dynamic-system-prompt-sections` | 2 | 7 015 → 94 557 | 0.01943 |
| ambos flags | 2 | 7 010 → 63 735 | 0.01327 |
| `--setting-sources ""` | 2 | 4 578 → 52 987 | 0.01053 |
| **`--strict-mcp-config`** | 2 | 7 022 → **7 168** | **0.00122** |
| `--strict-mcp-config` (confirmación 1) | 2 | 7 016 → **7 155** | 0.00122 |
| `--strict-mcp-config` (confirmación 2) | 2 | 7 013 → **7 156** | 0.00122 |
| base (confirmación 2) | 2 | 7 014 → 47 774 | 0.00993 |

Y en las corridas de aceptación de la Etapa 3 (cwd `_exp`): turno 1 = 5 320 de creación, turno 2 = **91 027** de creación, con resultados de herramienta de solo 15–730 caracteres.

### 3c. Conclusiones
1. **El salto lo causa MCP, a partir del segundo turno**, y no el conjunto de herramientas. Con `--strict-mcp-config` el turno 2 pasa de 48–95k a ~7.2k tokens (**−85 % a −92 %** de contexto; el costo por corrida baja ~8×; reproducido con 3 corridas strict y 4 base).
2. **Corrección de S12 (Etapa 3):** allí concluí "la hipótesis de MCP queda descartada". Era incorrecto: medí corridas de un solo turno, donde el contenido MCP no está aún en el contexto (`init.mcp_servers` vacío en el turno 1).
3. El tamaño de la parte MCP varía entre corridas (48k, 64k, 95k), compatible con conectores que se incorporan de forma asíncrona **[supuesto, no verificado]**. Lo que sí está medido es que `--strict-mcp-config` la elimina.
4. `--disable-slash-commands` y `--exclude-dynamic-system-prompt-sections` **no ayudan** (la variación observada es ruido entre corridas).
5. **Decisión:** el runner pasa `--strict-mcp-config` **por defecto** (`LaunchSpec.strict_mcp_config = True`), sin `--mcp-config`: los agentes no tienen MCP. Cualquier acceso a Jira por MCP (Etapa 9) deberá habilitarse explícitamente por agente.
6. Efecto en el control de gasto: la reserva por modelo (0.05 / 0.40 / 0.80) fue calibrada con contextos de ~95k; con strict-mcp un turno frío de haiku cuesta ~0.001–0.012. **Recalibrar** en la Etapa 7 con agentes reales.

## 4. Pruebas de aceptación (102 en total, 0 USD salvo la sección 3)
| Criterio | Prueba |
|---|---|
| Verificar S7 | `test_s7_gate_node_reexecuted_from_start_previous_not_repeated` |
| Matar a mitad y reanudar sin repetir nodos | `test_kill_mid_task_and_resume_without_repeating_completed_nodes`: se mata (`taskkill /T /F`) un proceso con el reviewer en vuelo; el segundo proceso reanuda: analista e implementer 1 vez, **reviewer 2 veces** (el nodo en vuelo se reejecuta), unit/e2e/api/final_validator 1 vez, release 0 (GATE-RELEASE pendiente) |
| Una falla bloquea solo a sus dependientes | `test_failure_blocks_only_dependents` (A falla → B y D `blocked`, C `done`), `test_cancelled_dependency_blocks_dependents` |
| El límite de reintentos dispara intervención humana | `test_retry_limit_triggers_human_intervention`, `test_human_retry_resets_counter`, `test_retry_limit_sets_waiting_human_gate` |
| Ramas paralelas | `test_parallel_branches_overlap_and_na_does_not_block` |
| Gates infranqueables | `test_implementer_unreachable_until_gate_resolved`, `test_rejection_stops_task`, `test_wrong_plan_hash_rejected_by_gate_node`, `test_forged_decision_with_wrong_hash_is_rejected_by_node` |
| Approve sin TTY / hash incorrecto / plan modificado tras show | `test_approve_without_tty_fails_and_changes_nothing`, `test_wrong_hash_fails`, `test_plan_modified_after_show_fails`, `test_cli_*_without_tty_aborts`, `test_nul_device_is_not_a_real_console` |
| Scheduler | `test_priority_order`, `test_global_concurrency_never_exceeded`, `test_waiting_gate_frees_slot` |
| Control de gasto | `test_per_task_cap_uses_reserve_by_model`, `test_daily_cap_blocks_across_tasks`, **`test_daily_cap_resets_on_date_change`**, `test_guard_blocks_before_launch_no_run_created` |

## 5. Requisitos para la Etapa 7
- **Reanudación y nodos con escritura:** si al reanudar existe un run en estado `running` sin terminar para un nodo con escritura, se marca `interrupted` y la tarea va a `human_intervention`,
  **sin reejecución automática**. Los nodos de solo lectura sí pueden reejecutarse. (Ahora el scheduler reejecuta el nodo en vuelo, comportamiento válido solo para stubs. Requerirá añadir `interrupted` al `CHECK` de `runs.status`: migración v3.)
- Recalibrar las reservas de gasto y la concurrencia (2) con agentes reales.
- Los agentes se lanzan con `strict_mcp_config` activo salvo justificación.

## 6. Limitaciones conocidas
- Un agente con `Bash` que pueda escribir en `data\domain.sqlite` podría falsificar una fila de gate `approved`. Mitigaciones actuales: ningún agente previo al gate recibe `Bash`/`Edit`/`Write`, y el nodo gate exige que `plan_hash` coincida con el estado (`test_forged_decision_with_wrong_hash_is_rejected_by_node`). Una fila falsificada con el hash correcto no se detecta: pendiente para la Etapa 5 (PermissionManager y cwd restringido).
- `stdin_is_real_console()` no impide que un proceso cree una consola/pseudo-consola propia.
- El tope diario usa `runs.started_at` en UTC convertido a fecha local; un cambio de zona horaria durante el día no se reajusta.
- `--max-budget-usd` no frena el gasto de un turno (Etapa 3); el control real es el `SpendGuard` previo al lanzamiento.
- Una actualización de Claude Code (canal `stable`) hace abortar el arranque hasta revalidar flags (`validated_version`).

## 7. Costos de la etapa (precio de lista, todo por el runner y en `costs`)
| Concepto | Runs | USD |
|---|---|---|
| Medición 3a (tareas `exp-e4-med*`) | 12 | 0.0132 |
| Medición 3b (`exp-e4-turn*`) | 6 | 0.0676 |
| Confirmación 3b (`exp-e4-turnc*`) | 4 | 0.0255 |
| **Total Etapa 4** | **22** | **0.1063** |

Presupuesto de la etapa: 1.00 USD (usado el 10.6 %). Acumulado de todo el proyecto: 1.2113 USD en `domain.sqlite` (74 runs) más 0.0595 de sondas crudas y S11 anteriores = **1.2708 USD**.
