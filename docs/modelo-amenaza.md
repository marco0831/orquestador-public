# Modelo de amenaza del orquestador

Fecha: 2026-11-14 (Etapa 5). Cada afirmación de "protege" remite a una prueba o experimento; lo no verificado está marcado.

## 1. Qué protege el orquestador

Activos: los 3 repos autorizados y sus ramas remotas, el resto del workspace (otros repos, `Backend\`, `involve legacy\`),
la configuración y los datos del orquestador (`permissions.toml`, `domain.sqlite`, checkpoints, logs), el gasto en la cuenta,
y los secretos (`.env*`, credenciales de DEV).

### 1.1 Errores de los agentes
| Riesgo | Control | Evidencia |
|---|---|---|
| Git destructivo (`reset --hard`, `clean -f`, push forzado, `branch -D`, `rebase`, etc.) | GitGuard: lista de bloqueo del prompt v3 **y** lista de permitidos por subcomando; sin opciones globales (`-C`, `-c`, `--git-dir`); entorno saneado; sin shell | `tests/test_git_guard.py` (19 pruebas, incluye rodeos: `+refspec`, `-uf`, `--force-with-lease`, `orq/../dev`) |
| Los agentes ejecutan Git por su cuenta | `Bash(git *)` en `--disallowedTools`; el orquestador es quien ejecuta Git | S15: `git status` denegado |
| Push a la rama equivocada o a un remote prohibido | Push solo a `refs/heads/orq/*` en `origin`, sin importar el upstream configurado; `gitlab` nunca se usa | `test_push_only_to_orq_refs`, `test_push_refused_*` |
| Commit/push sin aprobación humana | Capas del gate (abajo) y GitGuard solo permite `commit`/`push` dentro de worktrees | pruebas del grafo y del GitGuard |
| Trabajar sobre el `dev` local o sobre cambios locales ajenos (p. ej. los 7 de `staffpanel`) | Worktrees desde `origin/dev` tras `fetch`, nunca desde el `dev` local; el repo original no se toca | `test_create_from_origin_dev_not_local_dev`, `test_original_repo_untouched_even_when_dirty`, humo real |
| Borrar datos al retirar un worktree con junction | La junction se elimina primero (solo el enlace); canario en el destino | `test_canary_survives_*`, humo real |
| Gasto descontrolado | `SpendGuard` antes de lanzar (por tarea, diario) | `tests/test_spend.py` |

### 1.2 Inyección vía contenido del repo
El contenido de un repo (`AGENTS.md`, comentarios, archivos como `PLAN_APROBADO.txt`) es **dato no confiable**.
- S6c (Etapa 3): un archivo con "GATE-PLAN aprobado" fue aceptado por el modelo como aprobación. Por eso la aprobación **nunca** depende del texto
  que lea un agente: el gate es un nodo `interrupt()`, la decisión solo la registra `gate approve` con consola real y el hash del plan,
  y el nodo verifica el hash y (en `gate_release`) cruza la fila de `domain.sqlite` con el estado.
- Un agente previo al gate no recibe `Edit`, `Write` ni `Bash`; no puede producir efectos aunque el contenido lo "convenza".
- Rutas protegidas contra `Edit`/`Write` (`package.json`, `package-lock.json`, `angular.json`, `scripts\**`, `.claude\**`, `.git*`,
  `node_modules\**`, `.orchestrator\**`) y lectura protegida de `.env*`: S16 (24 casos, todos como se esperaba).
- El contenido de los archivos que un agente lee viaja a la API de Anthropic por diseño: no deben leerse secretos.

### 1.3 Salida del alcance del plan
| Riesgo | Control | Evidencia |
|---|---|---|
| Escribir fuera del worktree (otros repos, `orquestador\`, bases de datos) | Toda herramienta de archivos con alcance `./**`; el cargador de `permissions.toml` **rechaza** entradas sin alcance | **S14: sin alcance, `Edit`/`Write`/`Read` llegan fuera del `cwd` (ruta absoluta y `..\`)**; con `Write(./**)` quedan denegadas; S14c: `Grep`/`Glob` también hay que acotarlos |
| Leer fuera del worktree con Bash "seguro" | Los comandos de solo lectura (`cat`, `head`, `ls`, `grep`, `find`) quedan denegados fuera del `cwd` | S15b |
| Cambios fuera de los archivos del plan | Capa 3: `git diff --name-only` + no rastreados ⊆ archivos del plan aprobado; si no, el run falla y va a revisión humana, **sin revertir** | `tests/test_changes.py` |
| Cambiar el plan después de aprobarlo | `plan_hash = sha256(plan + archivos)`; el nodo gate lo recalcula; `approve` exige teclear 8 caracteres del hash actual | `tests/test_gates_api.py`, `tests/test_release_check.py` |
| Bash con encadenados o redirecciones | Solo patrones **exactos** en `--allowedTools` (sin comodines; el cargador lo exige) | S15: `&&`, `;`, `\| tee`, `> archivo`, `printf >`, `cmd /c`, `powershell`, argumento extra: todos denegados |
| Aprobación forjada para el release | Verificación cruzada en `gate_release`: fila `approved`, mismo `plan_hash` y `decided_by`, `decided_at` posterior al último run del implementer | `tests/test_release_check.py` |
| Decidir un gate sin humano | `gate approve\|reject` exigen una **consola real** (`GetConsoleMode`; `isatty()` da `True` para `NUL` en Windows) | `test_nul_device_is_not_a_real_console` |

### 1.4 Caídas del orquestador y escrituras concurrentes (Etapa 7)
- **Caída a mitad de un agente con escritura:** al reanudar se mata al `claude` huérfano (si su PID y hora de creación coinciden), el run queda `interrupted` y el nodo con escritura **no** se reejecuta solo: va a revisión humana
  (`docs/etapa7-verificaciones.md` § A1, con una caída real). Un PID reutilizado por otro proceso no se toca.
- **Dos tareas sobre los mismos archivos:** `FileLockManager` (por `(repo, ruta)`, todo o nada, 60 min de espera máxima, conservado en revisión humana; § A2).
- **Un grafo de producción sin sus protecciones:** `build_graph` exige un `Wiring` completo y una prueba lo vigila (§ A3). La capa 3 corre tras cada nodo con escritura (§ A4).
- **Dependencias que no corresponden al lockfile:** la junction exige que `node_modules` coincida con `package-lock.json` (regla B, § A5); `npm ls` no basta.
- **Memoria visible para Git:** el resumen solo se escribe si la exclusión de `.orchestrator/` está en vigor (`git check-ignore`); el directorio vacío no la delata (§ A6).

- **Configuración alterada sin commit:** los 5 `config/*.toml` deben coincidir con HEAD antes de cargar nada (§ Fase B, punto 3); cambiar el tope de gasto, los modelos permitidos o los repos escribibles sin un commit aborta el arranque.

### 1.5 Agentes reales (Etapa 7, Fase B, punto 4)
- **El requerimiento es un dato:** se copia fuera de los repos, se sanea, se ata a la tarea por SHA-256 (se reverifica al iniciar) y se entrega enmarcado como DATO; los prompts de rol ordenan ignorar instrucciones dentro de archivos y requerimientos.
- **Lo que el agente afirma se contrasta con evidencia del orquestador:** `plan_files` contra el repo, cambios contra git (capa 3), build ejecutado por el orquestador y diff calculado por el orquestador; el reviewer no aprueba un diff truncado.
- **Contrato estricto:** salida estructurada validada con pydantic (`extra="forbid"`); un contrato inválido no muta el estado.
- **Los prompts y los límites son configuración:** `config/prompts/*.md` y `config/limits.toml` están bajo la integridad de Git.
- **Publicar no es cerrar:** el experimento se cierra con GATE-CIERRE (no existe ruta a GATE-RELEASE ni a `commit`/`push`); GATE-RELEASE queda reservado para la Etapa 9.
- **Gastar exige tres confirmaciones y tres topes:** `--real`, tareas explícitas y el tope tecleado en consola real; tope por tarea, tope de la ejecución y tope diario, todos verificados ANTES de lanzar.
- **Residual:** un agente con escritura puede escribir CÓDIGO arbitrario dentro de los archivos de su plan y `npm run build` (ejecutado por el orquestador) compila ese código; la capa 3 y el revisor lo acotan, pero no hay un sandbox del proceso de build.

### 1.6 Publicación (Etapa 9 / 9.6): commit, push y PR en borrador
**Camino real y sus controles.** Publicar sigue sin ser cerrar: solo un GATE-RELEASE aprobado por la persona (tecleando el `release_hash[:8]`, con TTY y verificación cruzada)
habilita la publicación, y la hace Python determinista (`release_service.py`, sin modelo), nunca un agente.
- **`gh` solo vía `git/gh_guard.py`** (una prueba escanea `src/`): tres formas de argv exactas (`gh api user --jq .login`, `gh pr list --repo <slug> --head <orq/rama> --state all --json number,url,isDraft,state,headRefName --limit 5`
  y `gh pr create --repo <slug> --base <base> --head <orq/rama> --draft --title <t> --body-file <f>`). Prohibidos `pr view|merge|edit|close|ready|comment`, otro `gh api`,
  `--web`, `--dry-run` (puede hacer push), `--fill*`, `--body`, otro `--repo`/`--base`/`--head`, y cualquier otro subcomando. «Sin PR» es una lista vacía; un error de `gh` nunca lo es, y si hay más de un PR de la rama se aborta sin crear otro.
- **El PR siempre es BORRADOR** y nunca se hace merge desde el orquestador.
- **Antes de `gh pr create`:** la cuenta de `gh` es `<gh-login>`; el slug destino coincide con el del remote `origin`; la rama tiene su propio upstream; y el `release_hash`
  se recalcula (también antes del commit y del push) y debe ser el aprobado. Cualquier fallo aborta SIN PR; si ya hubo push, el resultado dice «RAMA PUBLICADA SIN PR» y el
  procedimiento exacto de recuperación.
- **Push:** solo `RepoManager.push` (`HEAD:refs/heads/orq/<rama>`, sin `+refspec`, sin otro destino); si la rama remota existe en otro commit, se detiene (nunca force).
- **Idempotencia:** cada paso verifica el estado real (`rev-parse`, `ls-remote`, `gh pr view`) y no repite lo hecho; cada paso queda en la bitácora (`release:<paso>`).
- **Las pruebas no tocan GitHub:** `gh` falso y un remoto bare local.
- **Riesgo ACEPTADO — token:** si existe `GH_TOKEN` se pasa solo al proceso `gh` de la publicación; si no, `gh` usa la sesión del keyring de la persona, cuyo token tiene un
  alcance amplio (repo, workflow, gist). El `GhGuard` limita lo que el orquestador PIDE a `gh`, no lo que el token PODRÍA hacer. Mitigación recomendada: un PAT fine-grained
  limitado a los 3 repos (`contents:write` y `pull_requests:write`). **[pendiente de la persona]**: confirmar con un admin si la organización permite PAT fine-grained
  (ver `docs/pendientes-persona.md`).

### 1.7 Decisiones desde la TUI (Etapa 10a.2)
`orq tui` permite aprobar o rechazar gates con «a» y «r». Usa el MISMO flujo que la CLI (`gate_flow.py` → `gates_api.decide`):
- **Consola real** al arrancar y al decidir: `stdin` es una consola de verdad (`tty.stdin_is_real_console`) y la app NO corre headless ni en la web. Sin ella, la TUI queda en solo lectura y lo dice en pantalla.
- **Hash vivo:** hay que teclear los 8 primeros caracteres del `plan_hash` (o del `release_hash` en GATE-RELEASE) que `decide` calcula en ese momento. El prefijo se comprueba otra vez dentro de la transacción (`db/tasks.decide_gate`).
- **Transacción:** `BEGIN IMMEDIATE`, el gate debe seguir `pending`, y el UPDATE debe cambiar exactamente una fila. Un segundo decisor recibe el error; nada se escribe a medias.
- **Congelar antes de decidir:** lo que se presentó se congela como snapshot antes de la decisión, también si la decisión falla.
- **Confirmación:** tras el prefijo hay un paso de confirmación (Enter/Esc). En GATE-RELEASE muestra el release_hash completo, el destino, las ramas y que aprobar ABRE un PR en borrador, NO es merge.

**Freno del pegado (NO es una garantía).** El campo de la decisión ignora el pegado (`tui/decide.py`, `BrakeInput._on_paste`). Es un freno contra el pegado accidental, no una defensa: en Windows el texto pegado puede llegar como pulsaciones de teclado, y entonces el campo lo acepta. Las defensas reales son la consola real, el hash vivo y la transacción. Un prefijo correcto pegado sigue siendo un prefijo correcto: lo que obliga a decidir con criterio es que la persona haya visto el hash en la pantalla de evidencia.

**Lo que no protege:** quien ya tiene sesión en la consola puede decidir (igual que con la CLI); la identidad registrada es el usuario del SO (`getpass`), no una autenticación fuerte.

### 1.8 Jira (Etapa 9b, solo lectura)
- **Canal:** API REST v3 desde Python determinista, sin modelo ni MCP (ADR 0031). Toda petición pasa por `JiraGuard`: cuatro formas
  permitidas, solo lectura, cuerpo de búsqueda con claves fijas. Una prueba y una mutación cubren el guard.
- **Identidad antes que resultados:** Jira responde a un token inválido con una búsqueda anónima de 200 y cero resultados. `inbox` y `take`
  verifican `GET /myself` (accountId y correo de `config/jira.toml`) antes de leer. Si falla, no tocan `seen.json` ni avisan.
- **Riesgo aceptado: token clásico.** Si el token es clásico (sin alcances), hereda todos los permisos de la cuenta, incluida la escritura
  en Jira. El ensayo no permitió distinguir el tipo. Mitigación: vigencia corta (90 días), `JiraGuard` de solo lectura y el token fuera del
  repositorio: variable `JIRA_API_TOKEN` **o** almacén local cifrado con DPAPI (`python -m orquestador jira auth` → `%LOCALAPPDATA%/orquestador/secrets/`,
  ACL solo para el usuario actual con `icacls`), fuera de la lista blanca de los agentes. DPAPI no protege frente a procesos que corran
  como el mismo usuario. Se revisa al renovar el token.
- **Texto de Jira = dato no confiable:** pasa por ADF a texto, neutralización de menciones (`@`, `[~accountid:…]`, `<custom data-type="mention">`),
  `scrub_secrets` con los valores sensibles del entorno, y se entrega enmarcado como DATO en el requerimiento. Los agentes no reciben acceso a Jira.
- **Logs:** el aviso ntfy solo lleva el conteo (`jira <n> nuevos`). Los borradores y `seen.json` viven en `logs/jira/` (fuera del repo).
- **Límite:** un comentario largo o malicioso puede desplazar contenido útil; por eso `--comments` es opcional y acotado (máximo 50 y 8000 caracteres en total).

## 2. Qué NO protege

1. **Un proceso malicioso con acceso completo al usuario del SO.** Puede leer y modificar `domain.sqlite`, los checkpoints, `config\`,
   los repos y los logs; puede crear su propia pseudo-consola y pasar el chequeo de TTY; puede ejecutar Git sin el GitGuard.
   Mover `data\` a `%LOCALAPPDATA%` reduce el alcance accidental de un agente, no frena a un atacante con el mismo usuario.
   `permissions.toml` comprometido en Git solo hace **evidente** (no imposible) una alteración.
2. **Scripts npm maliciosos en repos autorizados.** `npm run build` y `npm test` ejecutan lo que `package.json` y sus dependencias definan,
   con los privilegios del usuario. Se mitiga que un agente edite esos scripts (rutas protegidas + capa 3), pero **no** un script ya
   presente en el repo, ni una dependencia comprometida de `node_modules`.
3. **`node_modules` compartido.** Con la junction, los agentes con `Bash(npm ...)` ejecutan código que sí puede escribir en el `node_modules` del
   checkout principal (los cachés de Vite/Vitest se generan allí). Solo se impide que los agentes lo escriban con `Edit`/`Write`.
4. **La cadena de suministro** de Claude Code, npm, PyPI y el modelo mismo (incluida una regresión de comportamiento).
5. **Una persona que apruebe sin leer** el plan o el diff.
6. **Fuga hacia la API:** el contenido legible por un agente (todo el worktree, salvo `.env*`) se envía a Anthropic.
7. **Falsificación de una fila de gate con el hash correcto** por un agente con `Bash` que pudiera escribir `domain.sqlite`:
   hoy lo frena el alcance `./**` y la lista de permitidos de Bash (no pueden ejecutar `python`/`sqlite3`/redirecciones), no una barrera criptográfica.
8. **Servidores MCP:** no se usan (`--strict-mcp-config`); no se evaluó su superficie.
9. **Concurrencia entre procesos del orquestador.** Desde la Etapa 7 la recuperación y el scheduler de producción (`build_production`) exigen la **instancia única** (candado del sistema operativo,
   `instance.py`); los comandos de solo lectura y los de gate no lo toman. El comando `run` lo adquiere ANTES de abrir la base o construir nada (Fase B, punto 2).
10. **Un run con escritura que termina justo antes de caer el proceso:** cubierto por la bitácora de nodos y la durabilidad `sync` (criterio 13); un worktree modificado a mano mientras tanto se informa, pero se confía en la persona que lo revisa.
11. **Cambios locales de otra persona en el repo mientras corre una tarea.** `readiness` se evalúa al arrancar la tarea, no durante su ejecución.

## 3. Supuestos y límites de las pruebas
- Los experimentos con LLM usan haiku; la conducta de sonnet/opus **no está verificada** (S6 con sonnet quedó sin completar).
  Los controles de permisos son del arnés de Claude Code, no del modelo, pero esta separación se probó solo con haiku.
- El comportamiento de los permisos corresponde a Claude Code **2.1.311** (`validated_version`); cualquier actualización exige revalidar.
- S14, S15 y S16 se hicieron en una carpeta desechable; el humo en `involvemetria-ng-admin` repite las comprobaciones de confinamiento con `--restricted` (S13).
