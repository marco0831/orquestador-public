Archivos de Metria que exceden el límite de 300 líneas (SOLO ANÁLISIS).

El AGENTS.md de este repositorio fija un máximo de 300 líneas por archivo .ts, .html y .scss. Se necesita saber qué archivos de la
carpeta src/app/metria/ lo incumplen hoy y cómo se podría partir cada uno.

Se necesita:
1. La lista de archivos .ts, .html y .scss dentro de src/app/metria/ que tienen más de 300 líneas, con su número de líneas.
   Se excluyen los archivos .spec.ts y cualquier carpeta generated/.
2. Para cada archivo de la lista, una propuesta mínima de cómo dividirlo (qué partes saldrían a archivos nuevos, con nombres sugeridos)
   y qué otros archivos habría que tocar para que nada se rompa.
3. Un orden de trabajo sugerido, del menor al mayor riesgo.

No hay que implementar nada.
