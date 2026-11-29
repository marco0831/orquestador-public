+++
number = 31
title = "Jira por API REST de solo lectura con identidad verificada (sin MCP ni modelo)"
status = "accepted"
date = "2026-11-20"
supersedes = []
evidence = ["docs/etapa9b-fase0.md — 6-ensayo-real-busqueda-anonima-sin-error-defecto-corregido", "tests/test_jira_guard.py", "tests/test_jira_client.py", "tests/test_jira_take.py", "scripts/mutants/jira_9b.py"]
body_sha256 = "09d3b08b64e2fd1a514d3f2b732bb219418c8bc44189eaedf93fcdd3324f9673"
+++
## Contexto
La Etapa 9b necesita traer tickets de Jira al orquestador sin copiarlos a mano. El GATE-PLAN comparó dos vías: (a) el conector MCP de Atlassian dentro de `claude -p`, donde un modelo leería el texto del ticket, que es dato no confiable; y (b) la API REST v3 desde Python determinista, sin modelo. ADR 0004 exige habilitar explícitamente cualquier acceso a Jira por agente; esta decisión no usa MCP ni ningún agente.

El ensayo real de 9b.8 encontró un defecto. Con un token inválido, `GET /myself` respondió 401, pero `POST /search/jql` respondió 200 con cero resultados: Jira trata la búsqueda como anónima y no falla. Sin verificar la identidad, `orq jira inbox` mostraba «0 asignados» sin error (fallo fail-open).

## Decisión
1. Acceso por API REST v3 con autenticación básica: correo de `config/jira.toml` y token en la variable de entorno `JIRA_API_TOKEN`. El token nunca va a `config/` ni al repositorio, y el entorno de los agentes no lo recibe (lista blanca de `runner.py`).
2. Sitio `tu-sitio.atlassian.net` con `api_base = "site"`. Verificado con un token real: `/myself` devuelve accountId y correo por la URL del sitio y por la forma gateway, y la búsqueda devuelve resultados por la URL del sitio.
3. `JiraGuard` es la única vía a la red. Solo permite cuatro peticiones: `GET /myself`, `POST /search/jql` con cuerpo limitado a `jql`, `fields`, `maxResults` y `nextPageToken`, `GET /issue/<clave>` y `GET /issue/<clave>/comment`. Cualquier otro método o ruta se rechaza antes de salir.
4. Antes de cualquier lectura, `inbox` y `take` llaman a `GET /myself`. Si no devuelve 200 con accountId y el correo de la configuración, fallan con «identidad no verificada» y no tocan `seen.json` ni avisan.
5. El texto de Jira entra solo como requerimiento saneado y enmarcado como dato. Ningún agente de trabajo tiene acceso a Jira.

## Consecuencias
- El token del ensayo no permite distinguir si es con alcances o clásico. Si es clásico, hereda todos los permisos de la cuenta, incluida la escritura. Se acepta como riesgo con vigencia corta (90 días) y se mitiga con el guard de solo lectura; ver `docs/modelo-amenaza.md` § 9.
- Una búsqueda anónima sin error ya no pasa desapercibida: la identidad se verifica antes que cualquier resultado.
- La forma gateway no se usa en producción; queda configurable y sin verificar para búsquedas.
- La paginación de comentarios no está verificada: `--comments N` usa solo la primera página de `GET /issue/<clave>/comment`. Pendiente.
- Pendiente de verificar: la lista exacta de alcances que necesita el token (lectura de usuario para `/myself` y lectura de issues para la búsqueda).
