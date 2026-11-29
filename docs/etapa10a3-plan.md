# Etapa 10a.3: GATE-CIERRE con huella de estado (Fase 0 y GATE-PLAN)

Estado: **GATE-PLAN aprobado e implementado sin commit.** Ver la sección 7 (estado, medición, ensayo de la v8 y comando real).

Decisión de origen (10a.2, punto 1, opción c): **bloquear** la aprobación si el estado cambió desde que se presentó el gate, comparando una **huella de estado** (base, árbol y resultados del arnés), no el texto renderizado. Aplica a **GATE-CIERRE**. GATE-PLAN ya liga su aprobación a `plan_hash`; GATE-RELEASE ya liga a `release_hash`.

---

## 1. Fase 0: lectura del estado actual (solo lectura)

### 1.1 Qué liga hoy cada gate
| Gate | Qué liga la aprobación | Dónde |
|---|---|---|
| GATE-PLAN | `plan_hash` (8 caracteres tecleados) | `gates_api.py:134` (`typed_prefix != info["plan_hash"][:8]`) |
| GATE-RELEASE | `release_hash` calculado en vivo + `snapshot_release_hash` dentro de la transacción | `gates_api.py:120-132` (`check`), `db/tasks.py:154-155` |
| **GATE-CIERRE** | **solo `plan_hash`** (mismo camino que GATE-PLAN) | `gates_api.py:134` |

Consecuencia: en GATE-CIERRE el diff, los resultados de build/unit/e2e y la revisión pueden cambiar entre que se presentan y que se aprueban, y **la aprobación no lo detecta**. Hoy el diff se muestra (`evidence.py`, `cierre_evidence`), pero no se liga.

### 1.2 Verificación al reanudar
- `release_check.make_release_verifier(conn, gate="GATE-CIERRE")` (`graph/production.py:55`) comprueba la fila contra el checkpoint: estado `approved`, `plan_hash` igual, `decided_by` igual, `decided_at` posterior al último run del implementer. **No mira árbol ni resultados.**
- El verificador no tiene un `extra` para GATE-CIERRE (solo lo tiene GATE-RELEASE, `release_flow.attach_release`).

### 1.3 Piezas reutilizables (ya existen)
- **Árbol del commit hipotético sin tocar el repo:** `RepoManager.would_commit_tree` (`git/repo_manager.py:282`), con índice temporal en el sandbox (`git/guard.py:142-175`, `TreeGit.tree_of`). Usa `read-tree HEAD`, `add -A`, `write-tree`. Ya lo usa el release (9.5).
- **Base:** `HEAD` del worktree en modo `experiment` (`release_draft.py:161-163`, fase `before_commit`). El experimento no commitea, así que `HEAD` es la base aprobada.
- **Resultados del arnés en el estado del checkpoint:** `build`, `unit_baseline`, `unit_run`, `e2e_run`, `review`, `implementation` (`graph/state.py:38-43`). Los escribe el orquestador (no los agentes), salvo `review` y `implementation`, que son afirmaciones de agentes.
- **Punto de inyección en la decisión:** `db/tasks.decide_gate(..., check=...)` ejecuta `check(conn)` dentro de la transacción (`db/tasks.py:155`). GATE-RELEASE ya lo usa.
- **Punto de congelación al abrir el gate:** `gates_api.make_gate_snapshotter` (`gates_api.py:45`), llamado desde `scheduler._snapshot_gate` (`scheduler.py:160`).

### 1.4 Lo que NO está verificado (PENDIENTE de prueba)
- Que el árbol calculado en el momento de presentar sea idéntico al de la aprobación si no cambió nada (estabilidad de `add -A` con `.gitignore`, `node_modules` como junction, CRLF).
- Coste de `would_commit_tree` por cada presentación (`add -A` en un worktree grande). Hay que medirlo en un worktree real antes de decidir si se calcula en cada `show`.
- Que los `vals` del checkpoint sean canónicos (JSON estable) y no cambien tras `verify_final`.
- Qué campos de `review` son deterministas (el texto del revisor puede variar entre ejecuciones, pero ya está congelado en el estado: no se vuelve a ejecutar).

### 1.5 Riesgos encontrados en la lectura
1. **Esquema:** la huella necesita guardarse junto al gate. `gate_evidence` tiene `gate_id, path, sha256, bytes, created_at` (`db/schema.sql:105`); no hay columna para la huella. Añadirla exige una **migración a v8** con respaldo y verificación, como las anteriores (`db/migrations.py`). Es un cambio de base de datos: requiere tu aprobación explícita.
2. **Doble cálculo:** si la huella se calcula al abrir el gate (en el scheduler) y al decidir (en la CLI o TUI), hay que usar la **misma función** (`gate_flow`), o la comparación falla por diferencias de entorno (p. ej. otro `HOME` o `TEMP`).
3. **Escrituras en Git desde la lectura:** `write-tree` crea objetos en `.git/objects` (benigno, direccionado por contenido, pero es una escritura). La TUI de 10a.1 se comprometió a no escribir en la base; el árbol hipotético también escribe en el repo. Hay que decidir si se acepta (ya lo hace el release) o se evita.
4. **Huella del arnés inestable:** `unit_run` y `e2e_run` guardan la cola de salida y rutas de logs. Si la huella incluye la ruta absoluta de un log, cambiar `ORQUESTADOR_HOME` cambia la huella. Hay que hashear **contenido** (códigos de salida, conteos, digest del reporte), no rutas.
5. **Comparación con el snapshot:** el snapshot de apertura (scheduler) y la evidencia viva pueden diferir (ver `docs/pendientes-persona.md`, decisión 1 de 10a.2). La huella debe fijarse **al presentar** y **al decidir** con la misma función, no con el texto.

---

## 2. Alcance propuesto (GATE-PLAN)

### 2.1 Qué entra
- **Huella de estado de GATE-CIERRE**, con tres componentes:
  - `base`: el SHA de `HEAD` del worktree (base aprobada del experimento).
  - `tree`: el árbol que tendría el commit (`would_commit_tree`), con el índice temporal de 9.5.
  - `harness`: SHA-256 de la forma canónica (JSON ordenado) de `{build, unit_run, e2e_run, unit_baseline, review.verdict/passes, implementation.files_touched, plan_files, mode}`, sin rutas de logs; con códigos de salida, conteos y digest del reporte E2E.
- **Fijar al presentar:** la huella se calcula al abrir GATE-CIERRE y se guarda con el gate (requiere el esquema v8, ver 2.4).
- **Bloquear al decidir:** `gates_api.decide` recalcula la huella **dentro de la transacción** (con el mecanismo `check` de `decide_gate`) y compara con la fijada. Si difiere: `GateError` con el componente que cambió (base, árbol o harness). No hay aprobación parcial.
- **Verificación al reanudar:** `make_release_verifier(conn, gate="GATE-CIERRE", extra=...)` compara la huella de la fila con la del checkpoint (defensa en profundidad, igual que GATE-RELEASE).
- **Evidencia:** `cierre_evidence` muestra la huella fijada y, si cambió, qué componente.

### 2.2 Qué NO entra
- GATE-PLAN y GATE-RELEASE (ya ligados).
- Cambios en `config/`, en el modelo de agentes o en el grafo.
- Publicación (no hay publicación en experimento).

### 2.3 Diseño de la comparación
- Se compara **la huella** (tres SHA), nunca el texto renderizado ni el snapshot.
- Mismo orden que GATE-RELEASE: la huella viva se calcula dentro de la transacción y se compara con la fijada; el UPDATE solo ocurre si coinciden.

### 2.4 Esquema (requiere tu aprobación)
Opción A (recomendada): migración **v8** con una tabla `gate_fingerprints(gate_id PK, base, tree, harness, created_at)` con los mismos triggers de inmutabilidad que `gate_evidence` (UPDATE y DELETE prohibidos). Respaldo y verificación como las migraciones anteriores.
Opción B: guardar la huella dentro del snapshot de evidencia (`gate_evidence`), sin migración. Frágil: habría que parsear el texto congelado, y eso es justo lo que se quiere evitar.

---

## 3. Riesgos de seguridad
- **Falsa sensación de bloqueo:** si la huella no cubre algún componente que sí cambia (p. ej. ignorados por `.gitignore`), el bloqueo no protege. Mitigación: la prueba de mutaciones añade cambios en ignorados (p. ej. un archivo listado en `.gitignore`).
- **Bloqueo espurio:** si la huella cambia sin cambio real (rutas, entorno, orden), el operador no podrá aprobar nunca. Mitigación: la prueba de estabilidad (3.2) recalcula en dos entornos distintos.
- **Escritura en Git:** `write-tree` escribe objetos; ya lo hace el release. Decisión pendiente (1.5.3).
- **Migración:** un error en v8 dejaría la base sin tablas de decisión. Mitigación: respaldo verificado y la comprobación de digests que ya usan las migraciones.

---

## 4. Pruebas y mutaciones previstas
### 4.1 Pruebas
- Huella estable: presentar y decidir sin cambios → la aprobación funciona (con un `kit` y un worktree temporal, sin tocar la base real).
- Cambio de árbol (un archivo modificado, un ignorado nuevo, un archivo fuera del plan): bloquea con mensaje «árbol».
- Cambio de resultados (exit code de unit, digest de e2e): bloquea con mensaje «harness».
- Cambio de base (un commit nuevo sobre la base): bloquea con mensaje «base».
- Inmutabilidad: `gate_fingerprints` no admite UPDATE ni DELETE.
- Sin consola real o hash incorrecto: nada se escribe (como 10a.2).
- Reanudación: `make_release_verifier(..., gate="GATE-CIERRE")` rechaza una huella distinta de la de la fila.

### 4.2 Mutaciones (scripts/mutate.py, spec en `scripts/mutants/cierre_10a3.py`)
1. No recalcular la huella dentro de la transacción (se compara la fijada consigo misma).
2. Comparar solo `base` (ignorar `tree` y `harness`).
3. Excluir ignorados del árbol (`add -A` sin respetar `.gitignore`).
4. Incluir rutas de log en `harness` (la huella cambia con `ORQUESTADOR_HOME`).
5. Permitir UPDATE sobre `gate_fingerprints` (quitar el trigger).
6. Aprobar con huella distinta mostrando solo un aviso.
7. Calcular la huella solo en la presentación y no al decidir.

---

## 5. Decisiones que necesito de ti antes de implementar
1. **Esquema:** ¿opción A (migración v8 con tabla inmutable) u opción B (sin migración, frágil)? Recomiendo A.
2. **Escritura en Git:** ¿acepto que la huella de árbol escriba objetos en `.git/objects` (como el release), o la calculo sin escribir? Calcular sin escribir requiere otro método y no está verificado.
3. **Componentes del harness:** ¿incluyo `review` (afirmación del agente, aunque ya está congelada) o solo las ejecuciones del orquestador (`build`, `unit_run`, `e2e_run`)? Recomiendo solo las ejecuciones del orquestador: la revisión es un juicio, no un hecho medible.
4. **Coste:** ¿mido `would_commit_tree` en un worktree real antes de decidir si se calcula al abrir `show`? Recomiendo medirlo primero.
5. **Experimento sin pruebas:** en modo `experiment` no hay `unit_run` ni `e2e_run`. ¿La huella de harness se queda con `build` y `review` en ese modo? Recomiendo sí, documentado.
6. **Mensaje de bloqueo:** ¿qué componente se muestra (base, árbol o harness) y cómo se recupera el operador: reabrir el gate (como GATE-RELEASE) o repetir la presentación? Recomiendo reabrir, igual que GATE-RELEASE.

---

## 6. Orden de trabajo propuesto (si apruebas)
1. Medir coste y estabilidad de la huella en un worktree real (solo lectura, sin cambios).
2. Migración v8 con respaldo y verificación, probada en una copia.
3. `gate_fingerprint.py` (función única, compartida por el scheduler y la decisión).
4. Integración en `gates_api.decide` (check) y en `make_release_verifier` (extra).
5. Pruebas y mutaciones de 4.
6. Suite rápida durante el trabajo, completa al cierre. Sin commit.

**Detenido en el GATE-PLAN.** No hay código de 10a.3 en el árbol.

---

## 7. Estado (2026-11-19): GATE-PLAN aprobado e implementado

### 7.1 Decisiones aprobadas y dónde están
1. **Esquema v8 explícito.** Tabla `gate_fingerprints` (base, árbol, harness) con triggers UPDATE/DELETE que abortan. `init_db` NO migra a v8 por sí solo: sin `migrate_v8=True` rechaza la base ANTES de respaldar (`db/domain.py`, `db/migrations.py:migrate_to_v8`). Migración por `scripts/etapa10a3_migrate_v8.py` (sin argumentos no hace nada; `--db` ensayo; `--real` lo corres tú).
2. **Objetos en `.git/objects`:** aceptado (igual que el release).
3. **Harness = solo ejecuciones del orquestador** (`build`, `unit_baseline`, `unit_run`, `e2e_run`) + `plan_files` + `mode`, canónico (`gate_fingerprint.harness_payload`). Sin rutas de logs, tiempos, ids de run, costos ni la cola completa (solo el número de «N passed»). **Sin `review`.**
4. **Medición antes de decidir** (sección 7.2): 2,3 s < 3 s → la huella se calcula al abrir el gate y al decidir.
5. **Experiment:** harness = `build` + `plan_files` + `mode`.
6. **Bloqueo con el componente que cambió** (base, árbol o harness) y **recuperación como GATE-RELEASE**: rechazar el gate y crear una tarea nueva con el mismo requerimiento (la tarea rechazada queda cancelada; no se reabre).

### 7.2 Medición (worktree real desechable de metria, retirado al final)
Hecha con `RepoManager.create_worktree` (sin fetch) y `RepoManager.remove_worktree` (lo que usa `wt retire` por dentro; `wt retire` por CLI exige teclear el id en una consola interactiva y no se puede lanzar desde aquí).

| Operación | Mediana aprox. | Muestras |
|---|---|---|
| `rev-parse HEAD` (base) | 0,10 s | 5 |
| `would_commit_tree` (árbol), worktree limpio | 2,3 s | 5 |
| `would_commit_tree` con un archivo modificado | 2,3 s | 5 |

- Estable: mismo árbol en llamadas repetidas. Un cambio lo altera; al revertirlo vuelve al árbol original.
- Retirada: la carpeta del worktree ya no existe y la rama `orq/exp-med-10a3` se borró.
- **Caveat:** el worktree de medición no tenía `node_modules` ni archivos sin seguimiento. Con más archivos sin seguimiento el coste sube. Si la decisión de presentar tuviera que mostrar la huella y el coste superara 3 s, habría que calcularla solo al abrir y al decidir.

### 7.3 Ensayo de la v8 sobre una COPIA (resultado)
- Copia de la base real hecha con la API de backup desde una conexión de solo lectura (la real no se abrió en escritura). Antes: v7, 58 tareas, 322 runs, 320 costos, 11 gates, costo total 5,204004 USD.
- Resultado: **RESULTADO: OK**, las 10 comprobaciones pasan: versión 8; conteos y digests de las 5 tablas idénticos; `integrity_check` ok; `foreign_key_check` vacío; costo idéntico; `gate_fingerprints` existe y está vacía; 4 triggers; tablas previas conservadas; respaldo `copia.v7.*` fiel a la v7; y los triggers abortan UPDATE y DELETE (fila de prueba revertida).

### 7.4 Qué comandos migrarían solos, y qué pasa ahora
- **Antes de este cambio**, cualquier comando que llamara a `init_db` habría migrado la base sola al subir `SCHEMA_VERSION`: `init-db`, `tasks create`, `tasks list`, `gate show|approve|reject`, `run`, `wt retire`. Por eso `init_db` se cambió.
- **Ahora** todos esos comandos fallan con un mensaje ANTES de respaldar o migrar (verificado sobre una copia v7 en un home temporal: ningún respaldo, versión intacta). `orq tui` también rechaza una base que no sea v8 (`tui/readonly.py`).
- **NO corras antes del script:** `scripts/etapa9_migrate_real_v7.py`. Es histórico: la base real ya es v7 y ese script llama a `init_db` sin el flag, así que ya no hace lo que decía. Tampoco corras los comandos de `orq` hasta después de la migración: fallarán, y no hace falta probarlo.

### 7.5 Estado de la base real (solo lectura, al cierre)
- Versión 7. Gates: 3 GATE-CIERRE aprobados, 7 GATE-PLAN aprobados, 1 GATE-RELEASE aprobado.
- **Ningún GATE-CIERRE pendiente** y **ninguna tarea en `waiting_gate`**: la migración no afecta a ningún gate activo.

### 7.6 Mutaciones (spec `scripts/mutants/cierre_10a3.py`)
7 de 7 **DETECTADA**: comparar la fijada consigo misma; solo la base; árbol = `HEAD^{tree}`; el log en el harness; UPDATE permitido en `gate_fingerprints`; aviso sin bloqueo; calcular la huella solo al presentar.
- **Corrección a la sección 4.1:** la prueba de «ignorado nuevo bloquea» no se mantuvo. Un archivo ignorado no entra en el árbol del commit, igual que en el release (9.5), así que no debe bloquear. La prueba comprueba lo contrario: que un ignorado nuevo NO mueve el árbol.
- En la prueba de UPDATE se usan valores válidos (40 caracteres) para que solo el trigger pueda rechazar el cambio.

### 7.7 Límites y decisiones tomadas durante la implementación
- **La decisión lleva ~2,3 s con el cerrojo de escritura tomado** (la comprobación del árbol corre dentro de `BEGIN IMMEDIATE`, como pide el TOCTOU). Otros escritores esperan hasta el `busy_timeout` de 30 s. Aceptado; a vigilar si los worktrees crecen.
- **La huella no se muestra en la evidencia** (ni en `gate show` ni en la TUI). Solo se calcula al abrir y al decidir, y el bloqueo nombra el componente. Mostrarla al presentar sería ~2,3 s por presentación.
- **Stubs:** un `run --stub-nodes` no puede aprobar GATE-CIERRE (no hay worktree: la huella falla y se rechaza). Es esperado.
- **Gates abiertos antes de la v8** (los 3 GATE-CIERRE ya aprobados no cuentan; los pendientes hoy no existen) no tienen huella: se rechazan y se recuperan creando una tarea nueva, como GATE-RELEASE.
- **Cambios en pruebas existentes** (todos mecánicos, explicados): las migraciones históricas v1–v6 pasan `migrate_v8=True` (un alias en cada archivo) y su versión final esperada pasa de 7 a 8; `test_domain_db`, `test_gate_snapshot` (MigrationV7Tests) y `test_cli_run` (base nueva = v8) igual; `test_tui_readonly` espera la nueva referencia a `etapa10a3_migrate_v8`; `realkit` y `test_production_flow` fijan la huella de GATE-CIERRE al abrir el gate (con la función real y el mismo sandbox que producción; `test_production_flow` no tenía sandbox y se le añadió).
- **`gates_api.decide` sin `fingerprint`: FAIL-CLOSED (decisión posterior, ver 8.1).** Aprobar GATE-CIERRE sin huella lanza `GateError("GATE-CIERRE exige la huella de estado…")`. Las rutas de producción (`gate_flow.decide_gate`, con `fingerprint` obligatorio; la CLI; la TUI) siempre la pasan.

## 8. Después del cierre de 10a.3

### 8.1 Fail-closed de GATE-CIERRE (implementado)
- `gates_api.decide(..., allow_no_fingerprint=False)`: para aprobar GATE-CIERRE la huella es OBLIGATORIA; sin ella, `GateError`. Rechazar no la exige.
- La bandera `allow_no_fingerprint=True` existe solo para ayudantes de pruebas heredados (`tests/graphkit.py`, `tests/harness_task.py`). Una prueba AST (`test_no_module_of_src_passes_the_legacy_flag`) falla si algún módulo de `src/` la pasa o la usa, y comprueba que el default es `False`.
- Mutaciones (`scripts/mutants/cierre_10a3b.py`): default que vuelve a permitir decidir sin huella y quitar la rama fail-closed. Ambas DETECTADAS.

### 8.2 BACKLOG (solo documentado, NO implementado): cambios en archivos IGNORADOS
**Hecho verificado en el código.** La capa 3 (verificación de cambios por nodo, `git/changes.py:changed_paths`) combina `git diff --name-only HEAD` con `git ls-files --others --exclude-standard`; el árbol de la huella (`gate_fingerprint`, índice temporal de 9.5) usa `add -A`. Ambos respetan `.gitignore`: **un archivo ignorado que un agente con escritura amplia modifique o cree no se ve en la capa 3 ni mueve el árbol.** (La orden exacta es `diff` + `ls-files --others --exclude-standard`, no `git status`.)

**Riesgo.** Un agente puede cambiar un archivo ignorado que afecta al build o a las pruebas (p. ej. `tsconfig.federation.json` si estuviera ignorado, `.env.*`, configuraciones locales) sin ser detectado. El único rastro indirecto es que el arnés (`harness`) cambiaría si el resultado del build cambia; no nombra la causa y no cubre efectos que no alteran el resultado. Severidad: media (requiere un archivo ignorado que influya y un agente con escritura amplia); probabilidad hoy: baja.

**Propuesta.** Que la capa 3 marque como cambio todo archivo ignorado modificado o creado FUERA de una lista de directorios de artefactos: `node_modules`, `.angular`, `dist`, `test-results`, `playwright-report`, `coverage`.
1. Línea base: al crear el worktree se registra el conjunto de ignorados fuera de esa lista (ruta, tamaño y sha256 de los pequeños) en el estado de la tarea (sin migración de esquema).
2. En cada verificación se recalcula y se compara; cualquier diferencia entra en `unexpected` con el mensaje «archivo ignorado modificado: <ruta>».
3. La lista de directorios de artefactos vive en `config/` (decisión tuya cuando se implemente).
4. Cambio en `git/guard.py:89` (lista blanca de banderas de `ls-files`): hay que permitir `-i`/`--ignored`; hoy no están admitidas.

**Costo estimado** (sin medir; pendiente de verificar con un worktree real).
- Implementación: ~0,5–1 día (guard, función, línea base, pruebas y mutaciones).
- Ejecución: enumerar ignorados con `ls-files -o -i --exclude-standard` recorre también los directorios de artefactos; con `node_modules` grande puede ser de segundos. Alternativas: `git status --ignored=matching` (colapsa directorios ignorados en una entrada) más recorrido propio solo fuera de la lista. Hay que medir antes de elegir.
- Falsos positivos: herramientas que escriben ignorados fuera de la lista (cachés) bloquearían tareas; se resuelve ampliando la lista, a costa de afinarla con uso real.
