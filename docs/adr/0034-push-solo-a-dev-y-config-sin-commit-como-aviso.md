+++
number = 34
title = "Push solo a dev y config sin commit como aviso"
status = "accepted"
date = "2026-11-22"
supersedes = []
evidence = ["src/orquestador/git/guard.py", "src/orquestador/release_service.py", "src/orquestador/config/integrity.py", "tests/test_release_service.py"]
body_sha256 = "b4401aaccf01703ee06a959be0388b9fbb9a306cbe1099c62d97a83049b6dc4d"
+++
## Contexto
La verificación de integridad de `config/` (ADR 0018) abortaba el arranque ante cualquier cambio sin commit, lo que bloqueaba las pruebas reales mientras la configuración estaba en revisión. Además, el release subía ramas `orq/*` y abría un PR en borrador.

## Decisión
1. La integridad de `config/` deja de bloquear: los cambios sin commit solo se muestran como AVISO en stderr.
2. El único destino de push permitido es `refs/heads/dev`. Las demás ramas (incluidas `master` y `orq/*`) quedan protegidas en `GitGuard`.
3. El release de modo full hace push directo del commit aprobado a `dev`, solo fast-forward: si `dev` remota ya no apunta a la base aprobada, se aborta (nunca force). No se abre PR; se devuelve el enlace del commit.

## Consecuencias
- GATE-RELEASE pasa a ser la única revisión humana antes de que el cambio llegue a `dev`.
- Un cambio de config sin commit ya no impide arrancar; la trazabilidad depende de revisar el aviso.
- Si `dev` avanza entre el plan y el release, la tarea debe rehacerse sobre el dev actual.
