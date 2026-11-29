# Criterios bloqueantes por etapa

Una etapa no puede **arrancar ni cerrarse** mientras uno de sus criterios bloqueantes siga abierto.

## Principio transversal de verificación
**Toda verificación usa evidencia del arnés** (denegaciones de permisos del resultado de Claude Code, existencia o contenido de archivos,
códigos de salida, hashes, salida de Git), **nunca autoinformes del modelo** ("ya lo hice", "no pude", "tengo cargado X").
Un texto del agente puede orientar la lectura de un experimento, pero no es la prueba. (Ejemplo real: en S13 la comprobación automática
de `CLAUDE.md` bajo `--restricted` se basó en texto del agente y dio un falso positivo.)

## Etapa 7 (resto de agentes) — **CERRADA el 2026-11-16** por la persona (decisión registrada en `docs/etapa7-cierre.md` §4). Lo que queda abierto se lista abajo y se traslada a las Etapas 8-10.
1. **[RESUELTO en la Fase A, 2026-11-15: `docs/etapa7-verificaciones.md` § A1]** **Migración v3: estado `interrupted`.** `runs.status` debe admitir `interrupted`. Si al reanudar existe un run en estado `running` sin
   terminar para un nodo **con escritura**, se marca `interrupted` y la tarea va a `human_intervention`, **sin reejecución automática**.
   Los nodos de solo lectura sí pueden reejecutarse. (Hoy el scheduler reejecuta el nodo en vuelo: válido solo para stubs.)
2. **[RESUELTO en la Fase A: § A3]** **Cableado de la verificación cruzada.** `build_graph(..., release_verifier=make_release_verifier(conn))` debe ser el único constructor
   de producción (hoy el parámetro es opcional para los stubs). Debe existir una prueba que falle si el grafo real se construye sin verificador.
3. **[RESUELTO en la Fase A: § A4]** **Capa 3 en el flujo real.** Tras cada run de un agente con escritura se ejecuta `verify_changes(worktree, plan_files)`; un fallo detiene el run
   y manda la tarea a revisión humana sin revertir.
4. **Recalibrar** las reservas de gasto (0.05 / 0.40 / 0.80) y la concurrencia (2) con agentes reales. Datos medidos hasta hoy (`domain.sqlite`, 291 runs, 1.9963 USD):
   haiku 266 runs, media 0.0026, máx. 0.0283; **sonnet 25 runs, media 0.0525, máx. 0.3854**: 23 son tareas triviales del perfil real del implementer (media **0.0236**, máx. 0.0308) y 2 son mediciones antiguas de ≈0.385
   (casi al tope de la reserva de 0.40). **opus: 0 runs medidos.** Aclaración: los ≈0.024 USD por run del "perfil real" se debían al **modelo (sonnet)**, no al perfil. Con tareas reales (contexto de repo, varios turnos) sonnet puede costar un orden de magnitud más;
   no se recalibra con tareas triviales: ver el plan de la Etapa 7 (fase C, por percentil sobre corridas reales).
5. **[RESUELTO el 2026-11-17 (8.3): `docs/etapa8-verificaciones.md` § 8.3 cerrada; la tarea `verify` real E1 en metria completó con `e2e_tester` y pasó build, unit, e2e y capa 3 (PR #5). Matiz: el `e2e_tester` solo ejecutó la prueba, que escribió el implementer; su perfil exacto se probó con el CLI real en 8.2b]** *(Historial:)* Evidencia ya reunida en A1/B1/C1/C2 para analista, UX, implementer y reviewer. **Perfil de permisos con alcance**: ningún agente se lanza con herramientas de archivos sin alcance de ruta (el cargador ya lo exige; la prueba
   de aceptación debe lanzar agentes reales con el perfil).
6. **API Tester**: definir el script exacto (sin comodines) y el aislamiento de credenciales antes de habilitar `api_tester`.
7. **[RESUELTO el 2026-11-17 en los 3 repos: `docs/etapa8-verificaciones.md` § Verificación de los 3 repos; `npm test -- --watch=false` exit 0 y termina solo en un worktree desde `origin/dev`: metria 131 pruebas, candidato 307 con 6 specs excluidos (criterio 29), staffpanel 1]** *(Historial:)* **Pruebas unitarias ejecutables (`ng test`).** Estado verificado el 2026-11-14 (worktree desde `origin/dev`, sin LLM, sin instalar nada):

   | Repo | `package-lock.json` worktree vs checkout principal | `npm test` | Causa |
   |---|---|---|---|
   | `involvemetria-ng-admin` | iguales (`6340cc1791…`) | `npm test`: **exit 1**, 4.7 s, termina solo | `buildTarget` = `@angular-architects/native-federation:build`, no soportado por `@angular/build:unit-test` (`pluginOptions.instrumentForCoverage is not a function`) |
   | `involveconnect-ng-candidato` | iguales (`716fd89868…`) | `npm test -- --watch=false`: **exit 1**, 7.8 s, termina solo; el flag **se acepta** | la misma |
   | `involve-ng-staffpanel` | **distintos** (worktree `01b8cb3e55…`, principal `bf481d450b…`) | **no se ejecutó** | El checkout principal tiene `package.json` y `package-lock.json` modificados (de sus 7 cambios locales); instalar requiere confirmación humana. Detenido sin instalar. |

   - **Hecho (angular.json de `origin/dev`)**: en `candidato` y `metria` el target `test` (`@angular/build:unit-test`) **no define `buildTarget`**, así que toma el
     predeterminado (`<proyecto>:build:development`), que es el target `build` con `@angular-architects/native-federation:build`. Ambos repos tienen además un target
     `esbuild` con `@angular/build:application`. En `staffpanel` el target `build` ya es `@angular/build:application` (no usa el builder de Native Federation en `angular.json`).
   - **Hipótesis [supuesto, no probada] para corregir `angular.json`**: el target de pruebas debe apuntar al target interno de `@angular/build:application`
     (el target `esbuild`) y no al de Native Federation (p. ej. `test.options.buildTarget` hacia `<proyecto>:esbuild:development`). **Es un cambio a los repos,
     fuera del alcance del orquestador**; se propone a las personas responsables de cada repo.
   - **`involvemetria-ng-admin` (checkout principal): no requiere verificación adicional**: `dev` local = `origin/dev` = `dfd5aeb`, sin cambios locales,
     de modo que el worktree desde `origin/dev` es equivalente al checkout principal.
   - **Abierto**: (a) no se verificó que una corrida de `npm test` que **pasa** salga sola (ninguna llega a ejecutar pruebas); (b) `staffpanel` sigue sin verificar
     (necesita un lockfile coincidente o `npm ci` aprobado); (c) hasta resolver esto, el Final Validator y el Unit Tester **no pueden** depender de `npm test`
     en `candidato` ni `metria`. El patrón exacto de Bash para pruebas se mantiene como `Bash(npm test -- --watch=false)`.

8. **[RESUELTO en la Fase A: § A2]** **`FileLockManager`.** Impide que dos agentes escriban sobre los mismos archivos. **Bloquea por `(repo, ruta)`
   usando la lista de archivos del plan aprobado** (`plan_files`, cubierta por el `plan_hash`): antes de lanzar un agente con escritura se toman los bloqueos de todas sus
   rutas; si alguna está tomada por otra tarea del mismo repo, el agente espera o la tarea va a revisión humana, nunca escriben en paralelo. Los bloqueos se liberan
   al terminar o al marcarse `interrupted` (criterio 1) y sobreviven a una caída del proceso (se recuperan desde `domain.sqlite`). La Etapa 7 no arranca sin él.
9. **[RESUELTO el 2026-11-15, verificado de forma independiente: § A5 «staffpanel»]** *Historial: horas antes se comprobó el checkout principal de `staffpanel` tras la decisión (a) y la decisión NO estaba aplicada:* Evidencia: `dev` = `origin/dev` = `ca5289e`
   (alineado), pero **siguen los mismos 7 cambios locales** (`package.json`, `package-lock.json`, 3 `.ts`, `orval.config.ts`, `src/app/generated/`; `git diff HEAD` = 954 inserciones, 6 borrados);
   el SHA-256 de `package-lock.json` es `BF481D450B29…` (el mismo de antes) y difiere del de `origin/dev` (`A0DDDAB2CD8E…` leído como blob; el worktree CRLF daba `01b8cb3e55…`);
   `node_modules\.package-lock.json` es del 2026-11-04 y su contenido **coincide con el lockfile local modificado, no con `origin/dev`** (`undici` 7.30.1 frente a 7.29.0 y paquetes `orval` instalados que `origin/dev` no tiene).
   No hay stash ni otro worktree. **Parece que el descarte de cambios y el `npm ci` no se aplicaron en este checkout** (¿otra ruta, o no se ejecutó?). No se tocó nada y no se marca como resuelto.
   Criterio de cierre: `status --porcelain` vacío, hash del lockfile igual al de `origin/dev` y `node_modules` verificado con el criterio 12.
   **Cierre (2026-11-15, tras aplicar la persona responsable el descarte y `npm ci`):** `status` vacío; `HEAD` = `origin/dev` = `dev` = `ca5289e`; `git diff origin/dev -- package.json package-lock.json` sin diferencias;
   SHA-256 del lockfile local `01b8cb3e5557…` (el del worktree desde `origin/dev`); `node_modules` verificado con la regla B contra el lock local **y** contra el de `origin/dev` (0 diferencias);
   `RepoManager.readiness` = LISTO en los 3 repos. Los cambios descartados no son recuperables con Git (sin stash). Si el repo vuelve a divergir, `readiness` lo rechaza solo.
   *(Texto original:)* **`staffpanel` no puede recibir tareas** mientras el `package-lock.json` de su checkout principal difiera del de `origin/dev` (hoy difiere:
   `package.json` y `package-lock.json` están entre sus 7 cambios locales; `LockfileMismatch` lo detiene sin instalar). **Decisión pendiente de la persona
   responsable**: (a) resolver los cambios locales del repo, o (b) permitir `npm ci` en el worktree detrás de un gate humano. Hasta entonces el scheduler debe
   rechazar tareas de `staffpanel`.
10. **[RESUELTO en la Fase A: § A6]** **Cableado de la memoria** (Etapa 6 entrega los módulos, no el flujo): `memory.retrieval.select(...)` debe alimentar `LaunchSpec.memory_context`;
    el resumen de cada tarea (`write_task_summary`) lo escribe el orquestador solo tras superar la capa 3; `RepoManager.commit/push` ya exigen
    `verify_memory_not_tracked`. Una prueba debe fallar si algún camino publica sin esa verificación.
11. **[RESUELTO el 2026-11-16, decisión de la persona con la evidencia de A1/B1/C1/C2: el implementer real creó y editó archivos dentro de su worktree]** **Escritura en perfiles**: toda regla `Write(x)` necesita su `Edit(x)` (la regla Edit gobierna también a Write); el cargador ya lo exige y los perfiles reales
    de la Etapa 7 deben lanzarse con agentes reales para confirmar que pueden crear y editar archivos dentro de su worktree.

12. **[RESUELTO en la Fase A: § A5]** **`node_modules` debe corresponder al lockfile antes de crear la junction** (el hash igual del lockfile no lo garantiza). Probado el 2026-11-15 con `scripts/etapa7_nm_check.py`
    (solo lectura en repos reales; controles negativos con fixtures hechos a mano, sin instalar ni red):

    | Control | A: `npm ls --all` | B: lockfile oculto `node_modules/.package-lock.json` vs `package-lock.json` |
    |---|---|---|
    | árbol correcto | exit 0 | OK |
    | versión instalada distinta (`a` 1.1.0 vs 1.0.0) | exit 1 (`invalid`) | **detecta** (version/resolved/integrity) |
    | paquete del lock sin instalar | exit 1 (`missing`) | **detecta** |
    | paquete instalado que el lock no tiene | **exit 0** (solo imprime `extraneous`) | **detecta** |
    | misma versión, `integrity` distinta (otro tarball) | **exit 0** | **detecta** |
    | `node_modules` sin lockfile oculto | **exit 0** | **detecta** (no hay evidencia → falla) |

    Repos reales: `metria` y `candidato` dan A exit 0 (≈2 s, ~2 500 líneas con 270 `UNMET OPTIONAL`: ruido de binarios de otra plataforma) y B OK contra su lockfile local y contra `origin/dev`.
    `staffpanel` da A **exit 0** (!) y B OK contra su lockfile local, pero **B′ contra `origin/dev` falla** (3 diferencias en `undici` + paquetes de más): A no lo vio.
    **Decisión con evidencia: B es el verificador obligatorio** (A deja pasar 3 de 5 casos y su exit 0 es engañoso; además es ruidoso). Regla exacta: todo paquete del lockfile oculto existe en el lock con el mismo
    `version`/`resolved`/`integrity`/`link`; no hay paquetes instalados fuera del lock; lo que falta del lock solo se tolera si es `optional` (binarios de otra plataforma); sin lockfile oculto = fallo; y el lock de comparación es el
    del worktree (`origin/dev`), no solo el local. `npm ls --all` puede añadirse como señal secundaria, nunca como única.
    **Límite conocido:** B verifica el registro de npm, no el contenido de los archivos: editar a mano un archivo dentro de `node_modules` no se detecta [supuesto: el riesgo es aceptable con permisos que ya impiden a los agentes escribir ahí].

## Abiertos que deja la Fase A de la Etapa 7 (a resolver en la Fase B o después)
13. **[RESUELTO en la Fase B, punto 1: `docs/etapa7-verificaciones.md` § Fase B]** **Run con escritura terminado y nodo sin checkpoint.** Bitácora `node_journal` (`node_start` antes de lanzar, `node_end` al terminar, con hash del worktree); al reanudar, `node_start` sin `node_end` o `node_end` sin checkpoint → HUMAN-INTERVENTION, nunca se reejecuta, informando si el worktree difiere. Probado con una caída real entre `node_end` y el checkpoint. **Requisito descubierto:** durabilidad `sync` de LangGraph (el scheduler la usa en toda invocación) y los nodos con escritura se niegan a arrancar si su checkpoint no es durable.
14. **Specs sin archivo asociado.** Los bloqueos cubren `plan_files` y el `.spec.ts` derivado de cada `.ts`; un spec nuevo sin archivo del plan correspondiente no se bloquea (la capa 3 sí lo permite por `*.spec.ts`).
15. **Reintento siempre desde el implementer.** Tras una detención de capa 3 o una interrupción de `unit`/`e2e`, aprobar el reintento vuelve por `acquire_locks` y repite el implementer (seguro, pero costoso). Fase B: reintentar solo el nodo detenido.
16. **Rechazo previo del scheduler.** Un repo no listo deja la tarea `failed` ("repo no listo: …") y hay que recrearla; no hay un estado de espera que la reanude sola al resolverse.

17. **[RESUELTO el 2026-11-16: `docs/etapa7-verificaciones.md` § Migración v4 de la base real]** **Migración v4 de la base real.** El diario de nodos añade la tabla `node_journal` (esquema v4). Se probó sobre bases temporales y se aplicó a la real con autorización, respaldo verificado y comparación de conteos y digest (8 de 8 comprobaciones OK).
18. **La integridad de la configuración es contra el commit, no contra una persona.** Alterar un `config/*.toml` y comprometerlo pasa la verificación (queda en el historial de Git); la barrera detecta cambios que no pasaron por un commit visible.
19. **[RESUELTO en el punto 4: § 4.6]** `run --stub-nodes` no es un modo de producción. La constante `REAL_NODES_ENABLED` desapareció: la sustituye el registro `REAL_AGENTS` (`graph/registry.py`) con seis pruebas de entrada y `run --real` con cuatro condiciones (bandera, tareas explícitas, tope y confirmación tecleada en consola real).
20. **[HECHO, A1, B1 y C3.2: §§ 4.10, 4.11 y 4.17]** Primera ejecución real validada (análisis 3/5 contra la referencia, ciclo experimental completo hasta GATE-CIERRE) y concurrencia real (C1+C2: 4 agentes en 2 repos, solapados, conteos iguales a la referencia). Sin comprobar: `npm start` en el worktree y un rechazo real por límite de tasa (solo se vieron eventos `allowed`; el formato del rechazo es un **[supuesto]**, § 4.15).
21. **[SUPERADO en la Fase C: § 4.12]** Reserva de opus frente al tope de tarea. La cuenta es empresarial: los topes son solo un freno contra ciclos (5 USD por tarea, 25 USD al día) y `--max-usd` es opcional. La reserva por agente se calibra con `scripts/etapa7_calibracion.py` (regla: 2 × máximo con ≥ 3 corridas); opus tiene 1 corrida, así que conserva 0.80 hasta tener muestra. Las reservas de runs en vuelo viven en memoria.
22. **[RESUELTO en la Fase C: § 4.13]** `prepare_worktree` bloqueaba el bucle: ahora corre lo lento en un hilo (SQLite solo en el hilo del bucle) con un candado de Git por repo.
23. **[RESUELTO el 2026-11-17 (parcial en dos retiros previos): `docs/etapa8-verificaciones.md` § Retiro de los worktrees]** *(Historial:)* **Sin comando de limpieza** de worktrees y ramas `orq/exp-*`: quedan hasta que la persona los retire (`git worktree remove --force` está bloqueado por diseño). Se retiran con `RepoManager.remove_worktree` (junction primero, worktree limpio, sin `--force`, `branch -d`); un worktree con cambios sin confirmar NO se retira solo: la persona decide y autoriza descartar un cambio concreto. Siguen sin existir comando propio de limpieza (`orq` no tiene `worktrees clean`): cada retiro es un script puntual, y tras cada tarea `verify`/`experiment` queda un worktree que alguien debe retirar.
24. **Las pruebas de CLI que llegan hasta `bootstrap` se omiten con `config/` sin comprometer**; la verificación autoritativa es `python scripts/verify_clean_copy.py` (copia comprometida, no toca el repo real).

## Etapa 8 (testing)
- Habilitar `e2e_tester` solo tras el gate de Playwright y con patrones exactos de Bash. **[Preparado en 8.2a: § `docs/etapa8-verificaciones.md`]** perfil con `Bash(npm run test:e2e)` exacto y `e2e/**`, aún `enabled = false`; se habilita en 8.2b, tras mergear Playwright (8.1b, desde el 2026-11-19).
- **Etapa 8 CERRADA el 2026-11-17.** `unit_tester`, `e2e_tester` y `final_validator` son reales; `verify` es lanzable en los 3 repos y se completó una tarea `verify` real con E2E en metria (E1, PR #5 abierto). Evidencia: `docs/etapa8-verificaciones.md` § 8.3 cerrada. Siguen abiertos el criterio 29 (deuda de specs excluidos de candidato) y el backlog que pasa a la Etapa 9 (abajo).
25. **[RESUELTO el 2026-11-17: `docs/etapa8-verificaciones.md` § Verificación de los 3 repos]** *(Historial:)* **Merge de 8.1a en `origin/dev` sin verificar.** La persona informó el merge, pero `git ls-remote origin refs/heads/dev` devolvía `dfd5aeb` (sin él) en las dos comprobaciones del 2026-11-16. Hasta verificarlo (`ls-remote`, `angular.json` y `@empty` en `origin/dev`, readiness, `npm test` exit 0 en un worktree desde `origin/dev`) `unit_tester` no se habilita. Cierra el criterio 7 (`ng test`) para metria; candidato y staffpanel siguen abiertos.
26. **[RESUELTO el 2026-11-16, autorizado por la persona: `docs/etapa8-verificaciones.md` § Migración v6 de la base real]** `tasks.mode` admite `verify`. Aplicada a la base real con respaldo verificado (`domain.v5.20261116T214031.sqlite`) y comparación antes/después: v5 → v6, tasks 55, runs 306, costs 304, gates 5, node_journal 2, file_locks 0 (idénticos), digest v2 y columnas v5 idénticos, `foreign_key_check` vacío, `integrity_check` ok.
27. **[RESUELTO el 2026-11-17 (8.2b): `verify` lanzable con `run --real` en los 3 repos, con o sin `e2e`]** *(Historial:)* `verify` exigía `e2e_tester` solo si el repo tiene `e2e = true`; `unit_tester`, `final_validator` y ahora `e2e_tester` son reales (`missing_agents("verify")` = ∅). El gate de `e2e = true` en metria se aplicó el 2026-11-17 (`config/repos.toml`, pendiente del commit de la persona).
28. **[RESUELTO el 2026-11-17: build y pruebas reales en worktrees de los 3 repos, exit 0]** *(Historial:)* **Scripts de instalación de npm fuera de `allowScripts`** (esbuild, lmdb, `@parcel/watcher`…, 8 paquetes según `npm ci`): en el checkout principal, tras el `npm ci`, la persona informó que `npm run build` terminó bien (esbuild funciona). **[supuesto]** que tampoco afectan en los worktrees (reutilizan `node_modules` por junction); se comprueba con `npm run build` y `npm test` reales en un worktree desde `origin/dev`, cuando el merge de 8.1a esté hecho.
29. **Deuda visible: 6 specs de candidato excluidos de `npm test`** (`vi.mock` con ruta relativa, no soportado por `@angular/build:unit-test`): `cv-persist-education`, `perfil-item-validation`, `social-url`, `phone-verify.util`, `submitted-readout.util` y `video-capture-session` (rutas en `docs/etapa8-verificaciones.md` y `docs/prs/candidato-test-fix.md`). No se ejecutan hasta arreglarlos con inyección por `TestBed`; cada spec arreglado se quita de `exclude` en `angular.json`. Queda abierto hasta que la lista esté vacía. Además, el PR `chore/test-fix` de candidato (2 commits) debe estar mergeado y su `npm test` en verde en un worktree desde `origin/dev` antes de usar `verify` ahí (el orquestador lo comprueba con un baseline en cada tarea).
30. **[RESUELTO en 9.4b y 9.7: `docs/etapa9-plan.md` §§ 9.4b y 9.7. `full` real en staffpanel; V1F `done` con PR #1 MERGED. Metria y candidato siguen sin `full`]** (Historial:) Los nodos de `full` eran stubs (`unit`, `e2e`, `api`, `final_validator`, `release`: `graph/nodes.py:185-220`; `make_real_nodes` solo cubre `verify_*`): el stub de `unit` devuelve «ok» sin ejecutar nada y solo lo frena el registro. Ramas paralelas con escritura en el mismo worktree. `full` se admite en staffpanel desde 9.7; metria y candidato, después de probarlos allí.
31. **[RESUELTO en 9.6 y 9.6b: `GhGuard` es la única vía a `gh` (prueba que escanea `src/`); `docs/etapa9-plan.md` §§ 9.6 y 9.7. La política de fine-grained PAT sigue en el criterio 33]** (Historial:) Nada ejecutaba ni controlaba `gh` (sin `GhGuard`): argv exacto con `--draft`, sin `pr merge`, `api` (salvo `api user`), `--web` ni `--dry-run` (puede hacer push), verificación de la cuenta (`<gh-login>`) y del slug de `origin` contra `repos.toml` (hoy sin campo de slug), `GH_TOKEN` fine-grained solo para el proceso de release. El token actual tiene los scopes `repo`, `workflow`, `gist` y `read:org`.
32. **[RESUELTO en 9.5, 9.6 y 9.7: `release_hash` en el snapshot de `run --real` (`8da1301`), recálculo antes de cada paso y texto del gate según el cableado real; `docs/etapa9-plan.md` §§ 9.5 y 9.7]** (Historial:) El GATE-RELEASE no liga la aprobación al contenido (`release_check.py:27-35`): falta `release_hash` (HEAD + tree + rama + título + cuerpo del PR) mostrado en el gate y recalculado antes del push y de `gh pr create`. `release` no está en la bitácora de efectos: una caída entre push y PR lo reejecutaría; los pasos deben ser idempotentes y comprobarse contra `git`, `ls-remote` y `gh pr view`.
33. **[ABIERTO: riesgo aceptado pendiente de la persona]** La primera publicación (9.7, PR #1) se hizo con `dev` sin protección confirmada. Lo que queda por decidir: confirmar la protección de `dev` con un admin, el plan de la organización y la política de fine-grained PAT (`docs/modelo-amenaza.md` § 1.6). `dev` figura `protected: false` en los 3 repos y la API de rulesets exige GitHub Pro para repos privados (`docs/etapa9-fase0.md` §3): la única barrera hacia `dev` es GitGuard + `GhGuard`. La persona confirma con un admin la protección de `dev` y el plan de la organización, y la política de fine-grained PAT.

## Etapa 9 (release y Jira)
- **El modo `full` se rehabilita en la Etapa 9:** hoy ningún repo lo admite (`modes` de `repos.toml` no lo incluye) y `run --real` lo rechaza porque `MODE_AGENTS["full"]` exige agentes aún no reales (`unit_tester`, `final_validator`, `release_manager`). Se vuelve a admitir agregando `"full"` a `modes` de cada repo, junto con el registro de esos agentes en `REAL_AGENTS` y el GATE-RELEASE real.
- Cualquier acceso a Jira por MCP debe habilitarse explícitamente por agente (`strict_mcp_config` está activo por defecto).
- El push real solo desde `RepoManager.push` (GitGuard: destino `refs/heads/orq/*`).
- **Backlog de la Etapa 9, salido de la 8.3 (E1)** (detalle en `docs/etapa8-verificaciones.md` § 8.3 cerrada):
  - (a) Comando `orq wt retire`: cada retiro de worktree sigue siendo un script suelto sobre `RepoManager.remove_worktree`.
  - (b) `gate approve` no reanuda la tarea: hace falta otro `run --real` para que avance.
  - (c) `gate show` no imprime nada cuando la tarea ya está en `done`.
  - (d) **[RESUELTO en 9.4a]** Decidir si el implementer puede escribir en `e2e/`: en E1 escribió la E2E (estaba en `plan_files`) y el `e2e_tester` solo la ejecutó.
  - (e) `role="group"` + `aria-label` en los `.chip-row` de Pruebas asignadas (nit del revisor, fuera del alcance de E1).
  - (f) Comentarios de las E2E en inglés, según `AGENTS.md` (nit del revisor; el spec `assigned-tests-empty.e2e.ts` que se usa de patrón también está en español).
  - (g) Al crear una rama `feat` desde `origin/dev`, git deja su upstream en `origin/dev`; un `git push` sin refspec podría apuntar a `dev`. Fijarlo siempre a su propia rama remota (`--set-upstream-to=origin/<rama>`) en el flujo de la Etapa 9.

## Etapa 9b (Jira, solo lectura) — cierre con pendientes
- **Cerrado:** lectura de tickets por API REST con `JiraGuard` (ADR 0031); identidad verificada antes de cada lectura (`/myself`, con el
  correo de `config/jira.toml`); búsqueda anónima sin error corregida (hallazgo en `docs/etapa9b-fase0.md` § 6); `take` sin lanzar `run`,
  con confirmación tecleada y consola real; sin MCP ni agentes con acceso a Jira; token solo en `JIRA_API_TOKEN`.
- **Pendiente de la persona:** confirmar si el token de producción es con alcances o clásico (define el riesgo de escritura de la
  cuenta, `docs/modelo-amenaza.md` § 1.8) y la lista exacta de alcances, marcada como pendiente de verificar en `docs/etapa9b-fase0.md`.
- **Pendiente técnico:** paginación de comentarios. `--comments N` solo lee la primera página de `GET /issue/<clave>/comment`; el límite
  por página no está verificado. Hasta resolverlo, un ticket con muchos comentarios puede perder los más recientes.
- **Pendiente técnico:** la forma gateway (`api_base = "gateway"`) no se usa para búsquedas; `api_base` queda en `site`, verificado.
- **Pendiente de verificar:** el cuerpo exacto de `POST /search/jql` en la documentación oficial; hoy se aplica la lista aprobada y el
  resultado real del ensayo (búsqueda por la URL del sitio con 73 tickets asignados).

## Etapa 10 (pruebas integrales y documentación)
- **Política de retención de logs crudos** (`%LOCALAPPDATA%\orquestador\logs`). Hoy no hay ninguna: cada run deja su `stream-json` completo, sin sanear, y crece sin límite
  (170 archivos al migrar). Definir: tiempo máximo y/o tamaño total, qué se conserva para auditoría (p. ej. runs de gates y de releases) y qué se purga,
  borrado seguro, y que una purga nunca borre el log de un run `running`/`interrupted` ni la evidencia que citan los documentos. Los logs pueden contener secretos que un agente leyó (no se sanean);
  la política debe decidir si se cifran/restringen por ACL. Debe tener pruebas y un comando `logs purge` con confirmación.
