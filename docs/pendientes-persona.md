# Pendientes de la persona

Cosas que el orquestador NO puede decidir ni verificar por sí mismo. Se actualiza al avanzar.

## Antes de 9.7 (primera publicación real)
1. **Protección de `dev` y plan de la organización** en GitHub: confirmar con un admin que `dev` exige PR (el orquestador solo abre PR en borrador y nunca hace merge).
2. **Token de `gh`:** confirmar si la organización permite PAT fine-grained. Si sí, crear uno limitado a los 3 repos (`contents:write`, `pull_requests:write`) y exportarlo como
   `GH_TOKEN` solo en la consola que corra `gh pr create` del release (el `GhGuard` lo pasa únicamente al proceso `gh` de la publicación). Si no, queda el riesgo aceptado del
   keyring documentado en `docs/modelo-amenaza.md` § 1.6.
3. **`full` en `repos.toml`** (cambio de `config/` bajo integridad, tuyo): añadirlo a `modes` de staffpanel para la primera publicación; hoy NINGÚN repo lo admite.
4. **`slug` en `repos.toml`** (opcional, también `config/`): `slug = "<org>/<repo>"` por repo. Sin él, el slug destino se deriva del remote `origin` y se compara con él.
5. **Cuenta de `gh`:** `gh auth status` debe ser `<gh-login>` (el release la comprueba y aborta si no).
6. **Relanzar V1 en modo `full`** en staffpanel (9.7) y revisar el GATE-RELEASE completo (bloque RELEASE, `release_hash`, borrador) antes de teclear el hash.

## Notas
- `gh pr view` NO tiene la bandera `--head`; el `GhGuard` consulta con `gh pr list --repo <slug> --head <rama> --state all --json number,url,isDraft,state,headRefName --limit 5`
  (comprobado con `gh pr list --help`, sin efectos). «Sin PR» = lista vacía; un error de `gh` aborta; más de un PR de la rama aborta sin crear otro.

## Commits `[auto]` bloqueados por el sistema de permisos (2026-11-18)
- El commit del paso 1 (`8da1301`) se hizo. Los de los pasos 2 y 3 fueron **denegados por el sistema de permisos** de la sesión (dos intentos con mensajes distintos); no se sorteó
  con otra herramienta. Estado: el paso 2 (9.6) está **preparado en el índice** (`git add` con rutas explícitas, suite completa en paralelo en verde: 1036 pruebas) y el paso 3
  (backlog de la Etapa 10a en `docs/etapa9-plan.md`, más esta nota) está sin preparar en el árbol de trabajo.
- Para cerrar: `git commit -m "[auto] etapa9 paso 2 (9.6): release_manager determinista con GhGuard"` y después
  `git add docs/etapa9-plan.md docs/pendientes-persona.md` + `git commit -m "[auto] etapa9 paso 3: backlog 10a (TUI)"`. No hay nada que reejecutar.

## Decisiones de diseño pendientes (Etapa 10a.2)
1. **RESUELTA (opción c, por huella de estado = Etapa 10a.3, `docs/etapa10a3-plan.md`).** Evidencia viva vs. snapshot de apertura. Un gate pendiente tiene snapshot desde que se abrió (lo escribe el scheduler). Al aprobar, `freeze` no hace nada si ya existe, así que se registra el snapshot de apertura, pero se PRESENTA la evidencia viva. Si cambió entre ambas, la aprobación se basa en algo distinto de lo registrado. Esto ya pasaba con la CLI (no lo introduce 10a.2). Opciones: (a) mantenerlo, para no divergir de la CLI; (b) presentar y registrar el snapshot de apertura, con aviso explícito si la evidencia viva difiere; (c) bloquear la aprobación si difieren y pedir reabrir el gate. Recomendación: (b). No implementado.
2. **Mutaciones «a–g».** No había una lista a–g escrita en el plan. Definí las siete de `scripts/mutants/tui_10a2.py` (congelar antes de decidir; sin paso de confirmación; congelar sin consola real; prefijo no validado en pantalla; RECHAZAR no exigido; el campo acepta el pegado; headless como consola real). Confirma si querías otra lista.
3. **Pegado en Windows.** Está por comprobar en la prueba manual (c). Si el pegado llega como teclas, el freno no sirve, y así lo dice `docs/modelo-amenaza.md` § 1.7.
4. **Instancia única.** La aprobación desde la TUI NO toma `InstanceLock`, como pediste. La protección es `decide_gate`: transacción con `busy_timeout` de 30 s (`db/tasks.py:123`, `BUSY_TIMEOUT_MS`).

## Prueba manual de 10a.2 (en tu consola real de Windows): RESULTADO PENDIENTE (no consta)
Todo ocurre en una base TEMPORAL (`ORQUESTADOR_HOME`). Nada toca la base real, ni GitHub, ni `config/`. **No ejecutes `run --real` en estas pruebas**: `run --stub-nodes` no toca repos; `run --real` sí.

### Preparación (PowerShell, en `<WORKSPACE>\orquestador`)
```powershell
$env:ORQUESTADOR_HOME = Join-Path $env:TEMP "orq-10a2-manual"
Remove-Item -Recurse -Force $env:ORQUESTADOR_HOME -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $env:ORQUESTADOR_HOME | Out-Null
Set-Content -Path "$env:TEMP\req-10a2.md" -Value "Requerimiento de prueba de 10a.2" -Encoding utf8
.venv\Scripts\python -m orquestador init-db
.venv\Scripts\python -m orquestador tasks create --repo metria --mode experiment --id M-A --title "Prueba A" --requirement-file "$env:TEMP\req-10a2.md"
.venv\Scripts\python -m orquestador tasks create --repo metria --mode experiment --id M-B --title "Prueba B" --requirement-file "$env:TEMP\req-10a2.md"
.venv\Scripts\python -m orquestador tasks create --repo metria --mode experiment --id M-C --title "Prueba C" --requirement-file "$env:TEMP\req-10a2.md"
.venv\Scripts\python -m orquestador run --stub-nodes --tasks M-A M-B M-C
.venv\Scripts\python -m orquestador tasks list
```
Esperado: M-A, M-B y M-C en `waiting_gate`. (Esta secuencia, con M-A, M-B y M-C, la comprobé en un home temporal el 2026-11-19.)

### (a) La TUI detecta la consola real
```powershell
.venv\Scripts\python -m orquestador tui
```
Esperado: en la pestaña Tareas, la línea de modo dice «Decisiones: HABILITADAS (consola real)». Sal con `q`.
Si la línea dice «SOLO LECTURA» en una consola real, dime qué terminal usas (Windows Terminal, consola clásica, VS Code). El caso sin consola lo cubren las pruebas automáticas (`tests.test_tui_decide`).

### (b) Aprobar M-A y rechazar M-B
1. Abre la TUI: `.venv\Scripts\python -m orquestador tui`
2. En Tareas, elige M-A con las flechas y pulsa Enter (abre el detalle).
3. Pulsa `a`. Aparece la pantalla de decisión.
4. Lee el hash en OTRA ventana, no en la TUI: `.venv\Scripts\python -m orquestador gate show M-A` (línea `plan_hash:`). Escribe a mano los 8 primeros caracteres en la TUI.
5. Enter → aparece la confirmación. Enter (botón Confirmar) registra la decisión. Esc antes de confirmar cancela sin registrar nada.
6. Comprueba: `.venv\Scripts\python -m orquestador gate show M-A` → debe decir `APROBADO por <tu usuario>` y mostrar el snapshot.
7. Rechazo: en Tareas, elige M-B, Enter, `r`, escribe `RECHAZAR` exacto, Enter, Enter (Confirmar). Comprueba con `gate show M-B` → `RECHAZADO`.
La TUI te dirá el siguiente paso (`orq run --real --tasks ...`). **No lo ejecutes**: en esta prueba no hace falta.

### (c) Pegar el hash
1. Copia el hash (o sus 8 primeros caracteres) desde otra ventana.
2. Con M-C en la pantalla de decisión (`a`), pega con Ctrl+V (Windows Terminal) o clic derecho (consola clásica).
3. Observa el campo:
   - VACÍO: el pegado se ignoró (el freno funciona en esa terminal).
   - Con caracteres: el pegado llegó como teclas. El freno no lo detecta; anótalo y dime qué terminal usas.
4. Pulsa Esc. Comprueba que `gate show M-C` NO muestra APROBADO ni RECHAZADO: nada se registró.

### Limpieza
```powershell
Remove-Item -Recurse -Force $env:ORQUESTADOR_HOME
$env:ORQUESTADOR_HOME = $null
```

## Migración v8 (Etapa 10a.3): HECHA (base real en v8, verificada en solo lectura el 2026-11-19; ver `docs/etapa10a-cierre.md`). Lo de abajo queda como referencia histórica
Estado de la base real al cierre: **v7**, sin gates pendientes de GATE-CIERRE y sin tareas en `waiting_gate`. Ningún gate activo se ve afectado.

**Antes:**
1. Haz el commit de 10a.3 (los comandos git están en el reporte).
2. Comprueba que no hay ningún `orq run` activo.
3. No corras ningún comando de `orq` ni el script histórico `scripts\etapa9_migrate_real_v7.py`. Los comandos de `orq` ya no migran una base v7 por su cuenta: fallan sin tocar nada, pero no funcionan hasta migrar.

**Ensayo opcional sobre una COPIA** (ya hecho sobre una copia de la base real el 2026-11-19: `RESULTADO: OK`):
```powershell
.venv\Scripts\python scripts\etapa10a3_migrate_v8.py --db <ruta_de_una_copia.sqlite>
```

**Migración real:**
```powershell
cd <WORKSPACE>\orquestador
.venv\Scripts\python scripts\etapa10a3_migrate_v8.py --real
```
Esperado: `ANTES : v7 ...`, después `DESPUES: v8 ...`, diez comprobaciones con `[OK]` y `RESULTADO: OK`. El script hace su propio respaldo en `data\backup\domain.v7.<fecha>.sqlite` antes de migrar.

**Si sale `FALLA`:** no sigas con nada más y dime la salida. Si necesitas volver atrás, la base v7 está en ese respaldo (cópialo sobre `data\domain.sqlite` con todo parado).

## Decisiones pendientes de 10a.3 (no bloquean la migración)
1. **Mostrar la huella en la evidencia** (`gate show` y la TUI). Hoy solo se calcula al abrir y al decidir, y el bloqueo nombra el componente. Mostrarla al presentar costaría ~2,3 s por presentación.
2. **Coste con el cerrojo tomado:** la comprobación del árbol se hace dentro de la transacción de la decisión (~2,3 s). Otros escritores esperan hasta 30 s. Si los worktrees crecen, habrá que revisarlo.
