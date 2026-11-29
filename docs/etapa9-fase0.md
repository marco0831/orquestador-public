# Etapa 9, Fase 0: lectura (2026-11-17)

Solo lectura: se leyeron docs, código del grafo y estado de GitHub (únicamente `GET` y `--help`; nada con efecto). Lo que no se pudo comprobar queda como **[por verificar]** o **[pendiente de la persona]**. El plan aprobado está en `docs/etapa9-plan.md` § Plan aprobado.

## 1. Modo `full` hoy (código)
- **Grafo:** `... → reviewer → {unit, e2e, api} → final_validator → GATE-RELEASE → release → END`. La rama paralela sale de `route_review` (`graph/routes.py:125-126`, devuelve `["unit","e2e","api"]`); el join es `g.add_edge(["unit","e2e","api"], "final_validator")` (`graph/build.py:56`); `route_final` → `gate_release` (`routes.py:147-150`); `release` → END (`build.py:58-59`).
- **Agentes que faltan:** `missing_agents("full")` = {`release_manager`} (`graph/registry.py:188-189`, `193-199`). `api_tester` no figura en `MODE_AGENTS["full"]`.
- **Los nodos de `full` son stubs:** `make_real_nodes` solo define `verify_unit` y `verify_e2e` (`agents/nodes.py:162-163`); `unit`, `e2e`, `api`, `final_validator` y `release` son los stubs de `graph/nodes.py:185-220` (el de `unit` devuelve «ok» sin ejecutar nada; el de `release` solo marca `done`). Hoy los frena únicamente el registro (`cli.py` `_validate_real_tasks`). Habilitar `full` exige reemplazarlos.
- **Ramas paralelas con escritura en el mismo worktree:** `unit` y `e2e` están en `WRITING_NODES` (`graph/agents.py:14-16`) y nunca corrieron con agentes reales; el e2e necesita puerto asignado. Es el defecto de orden que se corrigió en `verify` (V1).
- **GATE-RELEASE:** `make_gate_release` reutiliza `_make_gate` con la verificación cruzada (`graph/gates.py:47-69`); su evidencia es un texto fijo «la publicación aún no está implementada» (`evidence.py:195-196`).
- **`release_manager`:** perfil de solo lectura (`config/permissions.toml:70-73`), modelo haiku (`config/models.toml:47-51`). No hay prompt (`config/prompts/` no lo tiene).

## 2. Qué existe para publicar y qué no
Existe (verificado): `RepoManager.commit` (`add -A` + `commit -m`, memoria nunca versionada, `repo_manager.py:259-266`) y `RepoManager.push` (`HEAD:refs/heads/<misma rama orq/*>`, exige `branch.<rama>.remote` permitido y `merge` propio, `:268-287`); GitGuard (lista de bloqueo `guard.py:60-71`, `commit` y `push` solo en worktrees, destino `refs/heads/orq/*` `:243-259`); `create_worktree` fija `remote` y `merge` (`repo_manager.py:149-152`) con pruebas (`tests/test_repo_manager.py` :122, :294, :303); filtro de secretos reutilizable `scrub_secrets` (`memory/sanitize.py:52`).

No existe: nada que ejecute ni controle `gh` (ninguna referencia en `src/`); `release_hash` (el verificador solo compara tiempos y el hash del plan, `release_check.py:27-35`); `release` no está en la bitácora de efectos (`WRITING_NODES` solo cubre agentes, `nodes.py:75-90`): una caída entre push y PR reejecutaría `release`; campo de slug de GitHub en `repos.toml` (`RepoConfig` tiene `extra="forbid"`, `config/repos.py:23-35`), necesario para comprobar que el slug de `origin` coincide con el repo configurado.

## 3. GitHub (solo lectura)
- **`gh`:** versión 2.97.0; cuenta activa `<gh-login>`; scopes del token `gist`, `read:org`, `repo`, `workflow`; `GH_TOKEN` y `GITHUB_TOKEN` no están definidos (las credenciales viven en el keyring).
- **`gh pr create`:** soporta `--draft`, `--body-file`, `--head`, `--base`, `--repo`. **`--dry-run` «puede seguir haciendo push»** (lo dice su `--help`): no se usa nunca, ni en pruebas.
- **Los 3 repos** (`<org>/involvemetria-ng-admin`, `involveconnect-ng-candidato`, `involve-ng-staffpanel`): privados; la cuenta tiene `push` y no `admin`; rama por defecto `main`; `dev` existe y **`protected: false`** en los tres. La API de rulesets responde HTTP 403 «Upgrade to GitHub Pro or make this repository public»: en este plan, sin Pro, los repos privados no admiten reglas de protección (**inferencia** a partir del mensaje). **Consecuencia: GitHub no protege `dev`; la única barrera hacia `dev` es GitGuard + `GhGuard`.**
- **Protección de `dev` con un admin y plan de la organización:** **[pendiente de la persona]** (confirmar en Settings → Branches / plan de la org).
- **Plantilla de PR, CODEOWNERS y workflows:** no existen en `dev` en ninguno de los 3 repos (404 en `.github/PULL_REQUEST_TEMPLATE.md`, `.github/pull_request_template.md`, `PULL_REQUEST_TEMPLATE.md`, `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS` y `.github/workflows`). `statusCheckRollup` del PR #5 vacío: no hay checks requeridos.
- **PR #5 (metria):** estado **MERGED** el 2026-11-17T22:07:12Z por `<gh-login>`, merge commit `7ff1695e29138f72110c14f176f11d6200e2be0a`; `git ls-remote origin refs/heads/dev` = `7ff1695…`. (La bitácora de 8.3 lo daba por abierto: actualizada en 9.0.)
- **Fine-grained PAT (ajuste D):** la política de la organización para tokens de acceso personal (`orgs/<org>/personal-access-tokens`, `.../personal-access-token-requests`) devuelve 404 sin ser owner; `two_factor_requirement_enabled` no es visible. **[pendiente de la persona]**: confirmar en Organization settings → Personal access tokens si se permiten fine-grained PAT, si exigen aprobación y que se pueda limitar a los 3 repos con `contents:write` y `pull_requests:write`. Si no se permiten, se documenta como riesgo aceptado en `docs/modelo-amenaza.md` (9.6).

## 4. Backlog (a–g): estado real tras leer
| | Hallazgo | Sub-etapa |
|---|---|---|
| a | `remove_worktree` ya exige árbol limpio, quita la junction, sin `--force`, `branch -d` (`repo_manager.py:226-242`); faltan guardado de patch, descarte y canario (hoy scripts sueltos). GitGuard no admite `restore` ni `clean`. | 9.2 |
| b | `decide` solo registra (`gates_api.py:50`); reanuda el scheduler, que corre solo dentro de `run --real` (`scheduler.py:111`, `128-156`). El mensaje de `gate approve` («El scheduler reanudará la tarea») engaña sin un `run` activo. | 9.1 |
| c | **Síntoma verificado:** `gate show E1` (tarea `done`) imprime `ERROR: La tarea E1 no tiene un gate pendiente` (`gates_api.py:23-25`). La evidencia de cierre se calcula del worktree, que ya no existe tras retirarlo. Decisión: snapshot inmutable al abrir cada gate (ajuste A). | 9.1 |
| d | El perfil del implementer permite `Edit/Write(./**)` (`permissions.toml:38`); solo la capa 3, contra `plan_files`, lo frena. Decisión: separar `plan_files` por nodo y prohibir `e2e/*` al implementer. | 9.4a |
| e, f | Producto (metria). staffpanel **no tiene AGENTS.md ni CLAUDE.md**; la regla de comentarios en inglés está en `AGENTS.md:12` de metria y candidato. | tareas de producto |
| g | **Ya cubierto** para ramas `orq/*`: `create_worktree` fija `remote` y `merge` y `push()` exige `merge` propio. Lo ocurrido fue el flujo manual con `feat/*`. | 9.1 (precondición del PR) |

## 5. Pendiente de la persona (no bloquea 9.1–9.6)
1. Protección de `dev` y plan de la organización (§3).
2. Política de fine-grained PAT de la organización (§3, ajuste D).
