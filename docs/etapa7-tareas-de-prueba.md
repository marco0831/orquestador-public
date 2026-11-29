# Tareas de prueba de la Fase B (A1 y B1): requerimientos para tu revisión

Estado: **NO creadas, NO lanzadas.** Los textos son borradores para que los apruebes o corrijas antes de crear las tareas.
Decisiones vigentes (actualizadas): el costo ya no es criterio de decisión; no hay presupuesto por etapa ni por fase. Solo rigen los frenos contra ciclos (5 USD por tarea, 25 USD al día, en `config/scheduler.toml`); `--max-usd` es opcional. Se avisa únicamente si una tarea llega al freno. B1 ya no espera al costo de A1.

## Antes de crearlas (lo único que necesito de ti)
1. **Commit** de los cambios pendientes (incluye `config/permissions.toml` sin `npm test` en el implementer, `config/limits.toml` y `config/prompts/*.md`).
   Mientras `config/` no esté comprometida, `tasks create`, `run` y `check` se niegan a arrancar (es la integridad contra Git, a propósito).
2. **Tu OK a los textos** de abajo.

## A1: solo análisis (analista + ux_validator)
Archivo sugerido: `a1.md` (cualquier ruta; se copia fuera de los repos, se sanea y se ata a la tarea por su SHA-256).

```
Estados vacíos y «sin coincidencias» en las listas de Metria (SOLO ANÁLISIS).

En las pantallas de lista de Metria, cuando la lista queda vacía o un filtro o búsqueda no devuelve resultados, algunas pantallas
muestran un mensaje y otras dejan la tabla vacía, solo con su encabezado, sin ninguna explicación.

Se necesita:
1. Un inventario de las listas y tablas de Metria y de qué hace cada una cuando no hay filas o no hay coincidencias.
2. Un criterio único: texto en español, componente o clase compartida que debe usarse y accesibilidad (por ejemplo, anunciar el estado).
3. La lista de pantallas que incumplen ese criterio, con archivo y línea, y el cambio mínimo que cada una requeriría.

No hay que implementar nada.
```

**Verdad de referencia (la verifiqué yo en el código, en solo lectura, antes de pedir el análisis):** de las 8 plantillas con `<tbody`, 5 tienen `@for` y **ningún** `@empty`:
`comparativo`, `assigned-tests`, `metria-api`, `metria-pruebas-table` y `resultados`; `users`, `dashboard` y `evaluations` sí lo tienen. Podrás comparar el análisis del agente contra esto.

```
python -m orquestador tasks create --repo metria --mode analysis --title "A1 estados vacios Metria" --requirement-file a1.md --id A1
python -m orquestador run --real --tasks A1                          # teclea A1 para confirmar
python -m orquestador gate show A1                                  # GATE-PLAN: plan, UX, evidencia, costos
python -m orquestador gate approve A1                               # aprobar = ACEPTAR el análisis (no se implementa nada)
python -m orquestador run --real --tasks A1
```

## B1: cambio mínimo (analista + ux + implementer + reviewer), rama `orq/exp-b1` sin publicar
Se crea y lanza cuando tú lo ordenes.

```
Estado vacío en «Pruebas asignadas».

En la pantalla «Pruebas asignadas» (ruta assigned-tests), cuando el filtro de estado, el filtro de prueba o la búsqueda no devuelven
ninguna fila, la tabla se muestra solo con su encabezado, sin ningún mensaje.

En la pantalla «Usuarios» ya existe el patrón: una fila `@empty` con la clase compartida `empty-cell` y el texto
«Sin usuarios para este filtro.».

Se necesita el mismo comportamiento en «Pruebas asignadas» con el texto «Sin pruebas asignadas para este filtro.», reutilizando la
clase existente y sin tocar estilos ni otros archivos.
```

**Cómo lo verificas:** `gate show B1` en el GATE-CIERRE muestra el diff real calculado por el orquestador (esperado: una sola edición en `metria-assigned-tests.page.html`, ~3 líneas),
la capa 3, el `npm run build` ejecutado por el orquestador y los hallazgos del revisor. Para verlo en pantalla: servir el worktree (`npm start` dentro de `_wt/metria-B1`, **[supuesto]** sin probar);
en «Pruebas asignadas» filtrar por «Vencido» o buscar un texto absurdo: antes la tabla queda vacía, después aparece el mensaje.

```
python -m orquestador tasks create --repo metria --mode experiment --title "B1 estado vacio pruebas asignadas" --requirement-file b1.md --id B1
python -m orquestador run --real --tasks B1
python -m orquestador gate show B1 ; python -m orquestador gate approve B1       # GATE-PLAN
python -m orquestador run --real --tasks B1
python -m orquestador gate show B1 ; python -m orquestador gate approve B1       # GATE-CIERRE (no publica nada)
python -m orquestador run --real --tasks B1
```
Si la tarea llega al freno (5 USD), el SpendGuard bloquea antes de lanzar el siguiente agente y la tarea falla con el motivo; te aviso.


## Qué hace falta para que funcione y todavía no he comprobado con agentes reales
- `git fetch origin` en `metria` (autorizado) y que `readiness` siga en LISTO (manifiestos iguales a `origin/dev` y `node_modules` coherente).
- Que `--json-schema` con los cuatro esquemas reales se comporte como en la sonda (la sonda usó un esquema pequeño con `$defs`, enum y lista anidada; los reales tienen la misma forma).
- Que `npm run build` funcione en el worktree con la junction (se verificó en la Etapa 5: 45 s, sin cambios en el worktree).

## C3.2 (Fase C): dos análisis de solo lectura SIMULTÁNEOS, uno en Metria y otro en el candidato
Autorizado por la persona **si C3.1 pasa completo** (pasó: ver `etapa7-verificaciones.md` §4.12). Ambas tareas son modo `analysis` (analista + UX, sin implementar, sin escribir en los repos más que su worktree local `orq/exp-<id>`), con los topes por defecto de la configuración.
Qué se mide: que las dos lleguen a GATE-PLAN a la vez sin errores, el tiempo real de `prepare_worktree` con dos repos distintos, y cómo reacciona el runner si tu cuenta devuelve un rechazo por límite de tasa **[supuesto]**: nunca se capturó uno real.
Los requerimientos están en `docs/requerimientos/c1-metria.md` y `c2-candidato.md`.

**Verdad de referencia (la verifiqué yo en solo lectura con `wc -l`, antes de pedir el análisis)** de archivos `.ts/.html/.scss` con más de 300 líneas, sin `.spec.ts` ni `generated/`:
- **Metria, solo `src/app/metria/` (7):** `metria-reporte.component.scss` 941, `metria-api.component.scss` 713, `metria-admin-shared.scss` 458, `metria-dashboard.facade.ts` 450, `metria-api.component.html` 421, `metria-modals.facade.ts` 352, `metria-dashboard-charts.scss` 312.
- **Candidato, todo `src/app` salvo `generated/` (9):** `postulacion.store.ts` 707, `postulacion.page.ts` 551, `section-cursos.ts` 459, `section-educacion.ts` 413, `postulaciones.store.ts` 412, `perfil-satellites.util.ts` 377, `app.html` 344, `candidate-profile.service.ts` 332, `step-psico-list.ts` 319. Ningún `.scss`.
(El conteo de `wc -l` cuenta saltos de línea; un agente puede diferir en ±1.)

Comandos (los tecleas tú; `run --real` te pide teclear los ids para confirmar):
```
orq tasks create --repo metria    --mode analysis --title "C1 archivos >300 lineas Metria"    --requirement-file <WORKSPACE>\orquestador\docs\requerimientos\c1-metria.md    --id C1
orq tasks create --repo candidato --mode analysis --title "C2 archivos >300 lineas candidato" --requirement-file <WORKSPACE>\orquestador\docs\requerimientos\c2-candidato.md --id C2
orq run --real --tasks C1,C2          # también vale: --tasks C1 C2 (PowerShell separa "C1,C2" en dos argumentos); teclea C1,C2 para confirmar
orq gate show C1 ; orq gate show C2   # GATE-PLAN de cada una
```
`run` hace `git fetch origin` en **metria y candidato** (lectura de red, como en A1/B1) y crea los worktrees `orq/exp-c1` y `orq/exp-c2`. Si una tarea agota los reintentos por límite de tasa, aparece un `HUMAN-INTERVENTION` con el motivo: `gate show` lo muestra y `gate approve` retoma el agente que quedó pendiente.
