# Etapa 9b, Fase 0: lectura y endpoints (2026-11-19, sin token)

Estado: lectura sin credenciales. Nada de esta fase toca Jira ni usa red. Todo lo marcado **[pendiente de verificar]** se confirma
con el token de lectura antes de la primera llamada real (9b.8).

## 1. Autenticación (verificado en la documentación de Atlassian)
- Básica: `Authorization: Basic base64("<correo>:<API token>")`. La documentación de Atlassian indica que la autenticación con
  contraseña está obsoleta y que la básica requiere API token.
  Fuente: https://developer.atlassian.com/cloud/jira/platform/basic-auth-for-rest-apis/
- Forma de URL del sitio: `https://<sitio>.atlassian.net/rest/api/...`. Los ejemplos de la página usan `/rest/api/2`;
  el orquestador usa `/rest/api/3`.
- **[pendiente de verificar]** la forma con gateway `https://api.atlassian.com/ex/jira/<cloudId>/rest/api/3` para tokens
  con alcances. La página no la menciona. Por eso `config/jira.toml` tiene `api_base = "site" | "gateway"`; la elección
  se fija en 9b.8 con una llamada real a `myself`.
- **[pendiente de verificar]** si los tokens con alcances existen como "solo lectura" en Jira Cloud. Las fuentes que encontré
  son de foros; no hay confirmación oficial.

## 2. Búsqueda (endpoint)
- El endpoint heredado `GET /rest/api/3/search` se retiró; el vigente es `/rest/api/3/search/jql`.
  Fuente de referencia (foro, no oficial): https://community.atlassian.com/forums/Jira-questions/REST-The-new-rest-api-3-search-jql-endpoint-is-a-complete/qaa-p/3125912
- **[pendiente de verificar]** el cuerpo exacto de `POST /rest/api/3/search/jql` (nombres de campo, `nextPageToken`, respuesta
  `issues` / `nextPageToken` / `isLast`) y la regla de JQL acotado. La página oficial de búsqueda no se pudo leer en la
  fase de lectura. El guard solo permite `{jql, fields, maxResults, nextPageToken}` según la decisión aprobada.

## 3. Datos del sitio (aprobados por la persona)
- Sitio `example.atlassian.net`, proyecto `SCRUM` (team-managed), cloudId `00000000-0000-0000-0000-000000000000`.
- Estados en español: `Definición`, `Por hacer`, `En curso`, `DESPLIEGUE` y finales.
- `Por hacer` tiene categoría `indeterminate`: el filtro usa el **nombre** del estado, nunca la categoría.
- El campo Sprint no es confiable: no se filtra por sprint.
- Criterios de aceptación: no hay campo; van en la descripción, en una sección `## Criterios de aceptación` con casillas.

## 4. Decisiones de diseño derivadas
- Un solo cliente HTTP (`urllib`), sin reintentos automáticos de escrituras (no hay escrituras).
- 401 y 403 → `token inválido, caducado o sin alcance`; no se hace nada más.
- El token solo se lee de `JIRA_API_TOKEN` (nombre configurable). Nunca va a `config/`.

## 5. Corrección de `config/models.toml`
- La justificación de `release_manager` decía que Haiku redacta "comentario de Jira". Eso no existe en el plan 9b (solo lectura).
  Se corrige el texto. El commit lo hace la persona.

## 6. Ensayo real (diagnóstico manual, 2026-11-19): búsqueda anónima sin error (defecto corregido)
- Hallazgo: con el token de prueba, `GET /myself` devuelve **401** tanto por la URL del sitio como por la forma gateway, y
  `POST /search/jql` por la URL del sitio devuelve **200 con 0 issues**. Jira responde a la búsqueda como **anónimo**, sin error.
- Consecuencia: `orq jira inbox` mostró «0 asignados» como si fuera un resultado válido. Defecto **fail-open** confirmado.
- Corrección (9b.8): `inbox` y `take` llaman primero a `GET /myself` (`JiraClient.verify_identity`). Si no es 200 con `accountId`
  y `emailAddress` igual a `site.email` de `config/jira.toml`, fallan con «identidad no verificada (Jira respondió como anónimo o
  con otra cuenta): revisa token, alcances (lectura de usuario e issues) o api_base». No tocan `seen.json` ni avisan por ntfy.
- Con identidad verificada y 0 resultados, la CLI lo muestra con la nota «si esperabas tickets, revisa el alcance de lectura de
  issues del token».
- Requisito del token: para que `/myself` devuelva `emailAddress`, el token necesita el alcance de **lectura de usuario** además
  del de issues. **[pendiente de verificar]** la lista exacta de alcances en la documentación de Atlassian.
- Mutación 17 (`inbox` sin verificar) y 18 (`take` sin verificar) detectadas por `tests/test_jira_client.py` y
  `tests/test_jira_take.py`.

## 7. Resultado con token real (2026-11-19, cierre de 9b.8)
- Con el token real (192 caracteres, a nivel usuario), `/myself` responde accountId y `emailAddress` por la URL del sitio y por la
  forma gateway. La búsqueda devuelve resultados por la URL del sitio. `api_base` se queda en `"site"`.
- `orq jira inbox` con el token real: 73 tickets asignados, sin error de identidad.
- Sigue **pendiente de verificar**: la forma gateway para búsquedas (no se usa), la lista exacta de alcances del token, y el
  cuerpo de `POST /search/jql` en la documentación oficial.
- Paginación de comentarios: pendiente (ver `docs/criterios-bloqueantes.md`, Etapa 9b).
