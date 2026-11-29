+++
number = 19
title = "Modos de tarea y GATE-CIERRE: GATE-RELEASE queda reservado para publicar"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — 43-modos-de-tarea-y-grafo", "docs/adr/0005-los-gates-se-imponen-en-codigo-en-tres-capas.md"]
body_sha256 = "6de0281161a96228932deadd7a07308b608f1420f5a9e51c3546dc22cabba1ee"
+++
## Contexto
Las dos tareas de prueba de la Fase B (un análisis y un cambio mínimo en una rama que no se publica) no encajan en el DAG completo. Reutilizar GATE-RELEASE para cerrar un experimento mezclaría «dar por buena una revisión» con «publicar», y un día podría empujar una rama sin querer.

## Decisión
Cada tarea tiene un modo (`analysis`, `experiment`, `full`) guardado en la base (esquema v5) con su tope de gasto y el hash de su requerimiento. `analysis` termina en GATE-PLAN (aprobar = aceptar el análisis); `experiment` implementa, el orquestador ejecuta el build, un revisor independiente revisa y se cierra con un gate NUEVO, GATE-CIERRE, con su misma verificación cruzada contra la base; `full` conserva el DAG completo hasta GATE-RELEASE. GATE-RELEASE queda reservado para publicar (Etapa 9): las funciones de ruteo son puras y se prueba exhaustivamente (8 640 combinaciones de estado) y en el flujo real (sin gates de release, sin nodos del modo completo y sin ningún comando de Git que publique) que ninguna ruta de `analysis` ni de `experiment` lo alcanza.

## Consecuencias
Hay un gate más que la persona debe conocer. El modo `full` sigue sin poder ser real mientras `unit_tester`, `final_validator` y `release_manager` no estén registrados; y `final_validator` trata un `unit` no ejecutado como no aprobado.
