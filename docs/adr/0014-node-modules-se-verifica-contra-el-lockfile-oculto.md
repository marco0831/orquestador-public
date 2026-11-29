+++
number = 14
title = "`node_modules` se verifica contra el lockfile oculto de npm antes de la junction"
status = "accepted"
date = "2026-11-15"
supersedes = []
evidence = ["docs/criterios-bloqueantes.md", "docs/etapa7-verificaciones.md — a5-node_modules-contra-el-lockfile-y-repos-no-listos"]
body_sha256 = "dd736c8883b4bd06bd67b970f3dbaae17ee77074750901f4f7c9d0232c1d8ecd"
+++
## Contexto
Que `package-lock.json` coincida no garantiza que `node_modules` coincida. Probado: `npm ls --all` da exit 0 con paquetes de más, con otra `integrity` y sin lockfile oculto (3 de 5 casos), y es ruidoso (~270 líneas `UNMET OPTIONAL`).

## Decisión
Se compara `node_modules/.package-lock.json` con `package-lock.json`: mismo `version`/`resolved`/`integrity`/`link`, sin paquetes de más y con faltantes solo si son `optional`; sin lockfile oculto no se aprueba. Se exige antes de crear la junction y como condición de `readiness`, que además compara los manifiestos del checkout principal con `origin/<base>`. Un repo no listo no recibe tareas.

## Consecuencias
Verifica el registro de npm, no el contenido de los archivos; ningún agente puede escribir en `node_modules` (rutas protegidas).
