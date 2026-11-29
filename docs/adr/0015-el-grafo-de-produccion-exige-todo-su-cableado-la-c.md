+++
number = 15
title = "El grafo de producción exige todo su cableado; la capa 3 y la memoria se aplican por nodo"
status = "accepted"
date = "2026-11-15"
supersedes = []
evidence = ["docs/etapa7-verificaciones.md — a3-verificador-de-release-obligatorio", "docs/etapa7-verificaciones.md — a4-capa-3-en-el-flujo-real", "docs/etapa7-verificaciones.md — a6-cableado-de-la-memoria"]
body_sha256 = "97062c0f5a4fe14db0fe56f7ae0b22c7e431233f2da56ec5b0d8fc25b5ead3db"
+++
## Contexto
El verificador de release era opcional y la capa 3 y la memoria eran módulos sin cablear: un grafo construido sin ellos habría funcionado sin ninguna protección. Además `verify_memory_not_tracked` no detecta una memoria sin excluir si el directorio está vacío (Git no ve directorios vacíos).

## Decisión
`build_graph` exige un `Wiring` completo (verificador, bloqueos, capa 3, guarda de interrupciones, memoria) y solo `production.py` lo construye; una prueba lo vigila. La capa 3 se ejecuta tras cada nodo con escritura y un fallo detiene el run y lleva la tarea a revisión humana sin revertir; al cierre se vuelve a verificar con los patrones de todos los nodos con escritura. El resumen de la tarea lo escribe el orquestador solo si la capa 3 sigue pasando y si la exclusión de `.orchestrator/` está en vigor (`git check-ignore`).

## Consecuencias
Los nodos siguen siendo stubs hasta la Fase B; los reintentos tras una detención vuelven siempre por `acquire_locks` y el implementer.
