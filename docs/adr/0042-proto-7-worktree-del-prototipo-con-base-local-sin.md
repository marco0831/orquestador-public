+++
number = 42
title = "proto.7: worktree del prototipo con base local, sin push"
status = "proposed"
date = "2026-12-03"
supersedes = []
evidence = ["config/repos.py", "config/repos.toml", "src/orquestador/git/repo_manager.py", "tests/test_worktree_local_base.py"]
body_sha256 = "2320ce1ac166110b17414aa607731418894a6ea4b151e566a589d473983ddc91"
+++
## Contexto
El prototipo (`prototype_involve`) tiene como unica rama base `feat/integrar-genesis`, que vive solo en local;
`origin` no la tiene al dia. `RepoManager.create_worktree` creaba los worktrees desde `origin/<base_branch>` (y
`readiness` comparaba contra `origin/<base>`), asi que los commits locales del prototipo (IDEA.md, MVP.md, el avance
del PD) no llegaban al worktree de una tarea sin un `git push` previo. Obligar a una persona a hacer push antes de
cada run choca con la regla «nunca push» del kit (AGENTS.md) y del orquestador (ADR 0005/0019/0034/0035) y bloquea el flujo.

## Decision
Se anade una propiedad por repo `worktree_base` (`"origin"` por defecto | `"local"`) en `config/repos.py` y
`config/repos.toml`. Con `worktree_base = "local"` (puesto solo en el repo `prototipo`):
1. `create_worktree` parte de la rama LOCAL `base_branch` en vez de `origin/<base>`; con base local no hace `fetch`
   (no se necesita remote). La verificacion de que el worktree parte de `start` se mantiene (mensaje generalizado).
2. `readiness` compara `package.json`/lockfile contra la rama local, no contra `origin/<base>`.
3. `GitGuard` (la capa que IMPONE el invariante) gana una allowlist `allowed_local_bases` (en `GitPolicy`,
   poblada en `build_guard` con las `base_branch` de los repos marcados `local`). `_worktree` acepta como punto de
   partida `origin/<rama>` O una rama local presente en esa allowlist (validada con `SAFE_NAME`); cualquier otra rama
   local sigue bloqueada. Es la relajacion MINIMA y acotada del candado, no su eliminacion.
NO se habilita ningun push: `push` y `require_own_upstream` quedan igual, y como la `base_branch` del prototipo no
es `dev`, `push` sigue rechazando. El trabajo se integra en local (merge/cherry-pick), nunca publicando.

## Consecuencias
- Las tareas del prototipo ven el estado local real (IDEA/MVP y lo que lleva el PD) sin push.
- Se relaja la invariante «los worktrees salen de origin/<base>» SOLO para repos marcados `local`; los backends
  siguen en `origin`.
- Riesgo: un worktree basado en una rama local avanza con lo que haya sin publicar; es lo deseado para un prototipo
  de una sola persona. Para repos compartidos (backend) se mantiene `origin`.
- No se toca la regla «nunca push».
