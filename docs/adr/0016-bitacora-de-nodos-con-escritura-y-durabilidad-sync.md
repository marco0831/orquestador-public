+++
number = 16
title = "Bitácora de nodos con escritura y durabilidad `sync`: un agente no se reejecuta tras una caída"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — punto-1-bitacora-de-nodos-con-escritura-criterio-13", "docs/adr/0012-un-nodo-con-escritura-nunca-se-reejecuta-tras-una.md"]
body_sha256 = "213dcc34ccc22ba971d52bdd9acb9565a456b1d5236e242513469a34874c66d4"
+++
## Contexto
El ADR 0012 detiene un nodo con escritura cuando hay un run `interrupted`, pero no cubre un agente que TERMINÓ y cuyo resultado no llegó al checkpoint de LangGraph. Una caída real lo demostró: con la durabilidad por defecto (`async`) el checkpoint desde el que arranca el nodo no llegaba a disco; al reanudar, LangGraph regeneraba ids nuevos y el implementer se reejecutaba.

## Decisión
Cada nodo con escritura registra `node_start` (antes de lanzar) y `node_end` (al terminar) en `node_journal`, con el checkpoint de LangGraph y el hash del estado del worktree (cada archivo modificado, borrado o nuevo: ruta y sha256). Si LangGraph vuelve a ejecutar el nodo desde un checkpoint del que ya había arrancado, el nodo no se lanza: va a HUMAN-INTERVENTION e informa si el worktree difiere del registrado. El scheduler invoca siempre con `durability="sync"` y los nodos con escritura se niegan a arrancar si su checkpoint de arranque no está en disco. Si no se puede determinar el checkpoint, falla cerrado.

## Consecuencias
Cada paso del grafo escribe su checkpoint de forma síncrona (más lento, pero seguro). La bitácora no distingue una edición manual del worktree de una del agente: solo informa que difiere. Requiere esquema v4 en la base.
