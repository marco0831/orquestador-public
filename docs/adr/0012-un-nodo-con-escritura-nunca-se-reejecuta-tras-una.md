+++
number = 12
title = "Un nodo con escritura nunca se reejecuta tras una caída: instancia única y estado `interrupted`"
status = "accepted"
date = "2026-11-15"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — a1-migracion-v3-y-recuperacion-tras-una-caida", "docs/etapa4-verificaciones.md — S9-y-S7"]
body_sha256 = "cc39286d2c44863b492c14a17d31e895b12162436ee56c34629beaaac9144512"
+++
## Contexto
S7 mostró que LangGraph reejecuta desde su inicio el nodo que estaba en vuelo al caer el proceso. Para un nodo de solo lectura es inocuo; para un agente con escritura puede duplicar o corromper cambios, y el proceso `claude` huérfano puede seguir escribiendo en el worktree.

## Decisión
Al reanudar, todo run `running` de la tarea se marca `interrupted` y, si su proceso sigue vivo, se mata el árbol (solo si el PID coincide con la hora de creación registrada). Los nodos de solo lectura se reejecutan; los nodos con escritura se detienen con una guarda previa a lanzar nada y la tarea va a HUMAN-INTERVENTION, sin revertir. La recuperación exige la instancia única (candado del sistema operativo). `runs` guarda `pid` y `pid_started`; la migración v3 es transaccional, con respaldo verificado y comparación de datos antes del commit.

## Consecuencias
Un run con escritura que terminó pero cuyo nodo no llegó a checkpointearse sí se reejecuta (límite conocido). Un reintento tras una interrupción exige aprobación humana.
