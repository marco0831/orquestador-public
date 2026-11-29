+++
number = 17
title = "`run` adquiere la instancia única antes de abrir la base o construir nada"
status = "accepted"
date = "2026-11-16"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — punto-2-instancia-unica-en-run-antes-de-cualquier-run-real", "docs/adr/0012-un-nodo-con-escritura-nunca-se-reejecuta-tras-una.md"]
body_sha256 = "15fec3fd12881c2ab497748618c90ea28429508e4b231e2282305d01453efe61"
+++
## Contexto
La recuperación tras una caída (matar al `claude` huérfano, marcar `interrupted`) solo es correcta si no hay otra instancia viva. Un candado adquirido después de abrir o migrar la base ya habría tocado el estado compartido.

## Decisión
`python -m orquestador run` rechaza sin efectos si no hay nodos reales ni `--stub-nodes`, adquiere el candado del sistema operativo (`data/orchestrator.lock`) y solo entonces verifica la configuración, abre y migra la base, crea los checkpoints y construye el scheduler; lo libera al terminar. Con otra instancia viva falla sin haber tocado nada. `Recovery` se niega a construirse sin el candado adquirido. Mientras no haya nodos reales, `run` solo acepta `--stub-nodes` (`REAL_NODES_ENABLED`).

## Consecuencias
Los comandos de solo lectura y los de decisión de gate no toman el candado. `--stub-nodes` es solo para ensayos.
