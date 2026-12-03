+++
number = 43
title = "proto.11: commit local del experimento y evidencia al cancelar"
status = "proposed"
date = "2026-12-03"
supersedes = []
evidence = ["src/orquestador/auto_retire.py", "src/orquestador/wt_retire.py", "src/orquestador/cli.py", "src/orquestador/cancel.py", "tests/test_experiment_commit.py"]
body_sha256 = "a092be9792ec9f21ff3c0292771fedec91aa188602412b6707fe6b5a72d7ec43"
+++
## Contexto
En las tandas de los hitos 6 y 7 se tiro trabajo hecho por los agentes: (1) en modo `experiment` la rama `orq/<...>`
quedaba SIN commits (el diff vivia en el worktree sin confirmar), asi que integrar exigia aplicar parches a mano y
resolver choques; (2) al cancelar o fallar una tarea el diff se respaldaba a mano con `git diff` a `_orq-hu/*.patch`;
(3) aprobar HUMAN-INTERVENTION reintenta en vez de aceptar el trabajo, y rechazar cancela sin entregar.

## Decision
Se implementa la parte que NO toca el grafo ni la regla «nunca publicar» (solo commits LOCALES, nunca push):
1. (c) Al llegar a `done` una tarea `experiment`/`verify` con worktree sucio, el orquestador hace un commit LOCAL en su
   rama `orq/<...>` antes del retiro automatico (`auto_retire.try_commit_experiment`, llamado desde
   `cli._run_scheduler.on_done`). La rama conserva el commit -> integrable con merge/cherry-pick. Nunca hay push.
2. (d) Al cancelar una tarea (`orq tasks cancel`) se guarda el diff del worktree como evidencia verificada en
   `logs/<id>/retire-*.zip` (`RetireService.save_patch_only`, que reusa el guardado+verificacion de
   `wt retire --save-patch` sin descartar ni retirar). El worktree se conserva.
Las tareas `failed` conservan su worktree sucio (no se auto-retiran): el diff no se pierde y queda disponible
`orq wt retire <id> --save-patch`.

## Pendiente (propuesto; requiere este ADR aceptado y trabajo aparte)
- (a) `orq tasks retry <id>`: reanudar una tarea `failed` desde el ultimo nodo bueno conservando plan y worktree.
  Toca la reanudacion de LangGraph y los estados de tarea: delicado; no se incluye aqui.
- (b) En HUMAN-INTERVENTION, opcion «aceptar tal cual» que cierre la tarea con su diff (ruta a `cierre`) sin mas
  reintentos. Toca `graph/gates.py`, `graph/routes.py::after_human` y la decision del gate. Se deja propuesto.

## Consecuencias
- El experimento se integra sin parches a mano: su rama tiene el commit.
- Cancelar deja evidencia verificada sin perder el worktree.
- Sin push: todo es local. (a) y (b) quedan para una decision y trabajo posteriores.
