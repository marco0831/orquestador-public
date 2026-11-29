# Orquestador multiagente local

Etapa 2: estructura, configuración y persistencia.

## Arranque en Windows, macOS o Linux
Requisitos: Python 3.13, git, CLI `claude`, Node >= 24 con npm (frontends) y Docker (opcional: backends/e2e). El orquestador NO instala nada.

1. Clona este repo y, al lado o donde quieras, los repos del workspace con la misma estructura que `config/repos.toml`.
2. Por defecto la raíz del workspace es la carpeta padre de este checkout (`root = ".."`). Si tus repos están en otro lado: variable `ORQ_WORKSPACE`, o copia
   `orq.local.example.toml` a `orq.local.toml` (raíz del checkout, en `.gitignore`). Va FUERA de `config/` porque `config/*.toml`
   se verifica contra Git (`config/integrity.py`); las rutas que cuelgan de la raíz declarada se trasladan y las relativas cuelgan de ella.
3. Entorno virtual y dependencias del lockfile:
   - Windows: `py -3.13 -m venv .venv` y luego `.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.lock` y `... -m pip install -e . --no-deps`
   - macOS/Linux: `python3.13 -m venv .venv` y luego `.venv/bin/python -m pip install --only-binary=:all: -r requirements.lock` y `... -m pip install -e . --no-deps`
4. `python -m orquestador doctor` (alias `init`): verifica herramientas y crea la base vacía en el esquema actual si no existe.

Carpeta de datos (base, logs, tmp): Windows `%LOCALAPPDATA%\orquestador`, macOS `~/Library/Application Support/orquestador`,
Linux `$XDG_DATA_HOME/orquestador` o `~/.local/share/orquestador`; `ORQUESTADOR_HOME` la reemplaza. `node_modules` de los worktrees:
junction en Windows, symlink en macOS/Linux. Limitación: `jira auth` cifra con DPAPI (solo Windows); en macOS/Linux usa `JIRA_API_TOKEN`.

## Primer uso (de punta a punta)
1. **Clonar** en la raíz de tu workspace, junto a los repos que va a operar:
   ```
   <WORKSPACE>/
     orquestador/          <- este repo
     microfronts/<repo>/   <- repos con su .git (los de config/repos.toml)
   ```
2. **venv y dependencias** (paso 3 de la sección anterior). No instala nada por su cuenta.
3. **`python -m orquestador doctor`**: revisa Python >= 3.13, git, `claude`, Node >= 24/npm, Docker (opcional) y que importen
   langgraph, langgraph-checkpoint-sqlite, pydantic, rich, textual y PyYAML (si faltan, dice cómo instalarlas); crea la base vacía.
4. **`orq.local.toml`** (opcional; en `.gitignore`): copia `orq.local.example.toml`. `[workspace] root` solo si tus repos NO están
   en la carpeta padre del checkout (equivale a `ORQ_WORKSPACE`). `[jira.site]` con tu `host`, `email` y `cloud_id` reales
   (`config/jira.toml` solo trae ejemplos; también valen `ORQ_JIRA_HOST`, `ORQ_JIRA_EMAIL`, `ORQ_JIRA_CLOUD_ID`).
   Token de Jira: Windows `orq jira auth` (DPAPI) o `JIRA_API_TOKEN`; macOS/Linux solo `JIRA_API_TOKEN`.
5. **`config/repos.toml`**: `root = ".."` (carpeta padre del checkout) y cada `path` RELATIVO a esa raíz, con `/`
   (p. ej. `path = 'microfronts/mi-repo'`). Ajusta la lista a tus repos (`short`, `base_branch`, `modes`, `slug`). `config/*.toml`
   se verifica contra Git: confirma (commit) tus cambios antes de `run`.
6. **Primera tarea en modo analysis** (solo lee, no escribe en el repo):
   ```
   python -m orquestador tasks create --repo <short> --mode analysis --title "Primer análisis" --requirement-file req.md
   python -m orquestador run --real --watch --tasks <id>
   python -m orquestador gate show <id>
   ```

**Skill de Claude Code `/orq`** (opcional): copia `.claude/skills/orq/SKILL.md` de este repo a `<WORKSPACE>/.claude/skills/orq/SKILL.md` (o a
`~/.claude/skills/orq/` para todos tus proyectos); Claude Code la detecta al abrir una sesión en esa carpeta.

## Pendiente antes de publicar
- Elegir y añadir un `LICENSE`.
- El historial de Git conserva datos internos de versiones anteriores (rutas, cuentas, nombres de organización). Publica con
  historial nuevo (p. ej. un repo nuevo a partir de un único commit del árbol actual), no empujando este historial.

## Instalación
```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.lock
# Instalación editable del propio paquete, sin dependencias nuevas:
.venv\Scripts\python -m pip install -e . --no-deps
```
`pip install -e .` descarga `setuptools==84.2.1` solo en un entorno de build aislado y temporal; no queda en el venv.
`requirements.lock` lista únicamente paquetes de terceros (50), no el paquete editable.

## Uso
```powershell
.venv\Scripts\python -m orquestador check      # valida entorno y configuración
.venv\Scripts\python -m orquestador init-db    # crea/migra data\domain.sqlite (schema v2)
.venv\Scripts\python -m orquestador migrate-data  # mueve data\ y logs\ a %LOCALAPPDATA%\orquestador (conserva *.migrated)
.venv\Scripts\python -m orquestador repos status  # rama, upstream, cambios y remotes de los repos autorizados (solo lectura)
.venv\Scripts\python -m orquestador worktree list # worktrees por repo (solo lectura)
.venv\Scripts\python -m orquestador memory init <repo>        # exclusión en .git\info\exclude + carpeta .orchestrator\ (candidato|metria|staffpanel)
.venv\Scripts\python -m orquestador memory list|show <repo> [id]  # memoria local (solo orquestador escribe)
.venv\Scripts\python -m orquestador memory approve <repo> <id>    # promueve una convención propuesta (exige consola real)
.venv\Scripts\python -m orquestador adr list|show orquestador|<repo> [n]  # ADR (docs\adr\ o .orchestrator\adr\)
.venv\Scripts\python -m orquestador tasks create --repo metria --mode analysis|experiment|verify|full --title T --requirement-file req.md [--max-usd 1.00]   # modo; el tope por tarea es opcional (por defecto, scheduler.toml)
.venv\Scripts\python -m orquestador run --real --tasks A1 [--max-usd 1.00]   # AGENTES REALES: solo esas tareas; teclear el id de la tarea en consola real; varias: `--tasks C1,C2` o `--tasks C1 C2` (en PowerShell llega como dos argumentos y también vale)
.venv\Scripts\python -m orquestador run --real --watch --tasks A1   # igual, pero espera cada gate y reanuda solo tras approve/reject (otra consola: `tui` o `gate`); Ctrl+C sale
.venv\Scripts\python -m orquestador run --stub-nodes   # ENSAYO con nodos stub (no ejecuta agentes ni toca repos); adquiere la instancia única primero
.venv\Scripts\python -m orquestador tasks list # tareas y estados
.venv\Scripts\python -m orquestador gate show <tarea>     # plan completo y plan_hash
.venv\Scripts\python -m orquestador gate approve <tarea>  # exige consola real y teclear 8 chars del hash
.venv\Scripts\python -m orquestador gate reject <tarea>   # exige consola real
.venv\Scripts\python -m orquestador tui                   # Tareas (estado coloreado), Backlog (`docs/backlog.toml`), Costos, Worktrees; tecla 2 = Backlog
.venv\Scripts\python -m orquestador jira auth             # UNA vez: guarda API token cifrado (DPAPI); luego inbox/take sin variable
.venv\Scripts\python -m orquestador jira inbox            # tickets asignados (token de auth o JIRA_API_TOKEN)
.venv\Scripts\python -m orquestador jira take CLAVE --repo staffpanel --mode verify
```
**Atajos** (`orq` = `%USERPROFILE%\.local\bin\orq.cmd`, desde cualquier carpeta; mismos gates y confirmaciones; un id solo numérico se completa como `SCRUM-<n>`):
```powershell
orq go 4374            # run --real --watch --tasks SCRUM-4374
orq take 4374 staff    # jira take SCRUM-4374 --repo staffpanel --mode verify (3er arg opcional: full)
orq inbox | orq ls | orq wl          # jira inbox | tasks list | worktree list
orq show|ok|no 4374    # gate show|approve|reject SCRUM-4374
```
**Piloto automático** (ADR 0033): `orq auto --max-usd 5` (o `--once` para un solo ciclo). Confirmas UNA vez tecleando `AUTO`; cada `[auto] interval_min` toma de Jira los tickets asignados a ti con la etiqueta `orq` + una de `orq-staff|orq-metria|orq-candidato` (`orq-full` pide modo full) y los ejecuta. GATE-PLAN se aprueba solo con riesgo bajo (`[gates] plan = "when_low_risk"`); GATE-RELEASE siempre es tuyo. El tope `--max-usd` es de toda la sesión.

Las decisiones de gate solo se registran; el scheduler reanuda la tarea. Documentación de la Etapa 4: `docs/etapa4-verificaciones.md`.

**Etapa 7, Fase A** (`docs/etapa7-verificaciones.md`): `init-db` migra una base v2 a v3 con respaldo previo verificado en `%LOCALAPPDATA%\orquestador\data\backup\`; recuperación tras caídas, `FileLockManager` (`[locks]` en `config/scheduler.toml`), verificación de `node_modules` y `RepoManager.readiness`. El grafo de producción se construye solo con `graph/production.py` (`build_production`).

**Etapa 8, preparación (8.2a)** (`docs/etapa8-verificaciones.md`): modo `verify` (experimento + `npm test` y `npm run test:e2e` reejecutados por el orquestador + `final_validator` en Python, cierra en GATE-CIERRE sin publicar), puerto por tarea `[ports]` (4400-4499, en memoria), perfil de `e2e_tester` (`Bash(npm run test:e2e)`, `e2e/**`, deshabilitado hasta 8.1b) y migración v6 de la base. `unit_tester`, `e2e_tester` y `final_validator` aún no son `REAL_AGENTS`: `run --real` rechaza `verify`.

**Etapa 7, Fase B (punto 4)**: modos de tarea (`analysis`, `experiment`, `full`), `GATE-CIERRE`, agentes reales con contratos pydantic y registro `REAL_AGENTS` (`docs/etapa7-verificaciones.md` § Fase B punto 4; tareas de prueba en `docs/etapa7-tareas-de-prueba.md`).

**Etapa 7, Fase B (puntos 1 a 3)**: bitácora de nodos con escritura (`journal.py`, esquema v4, durabilidad `sync`), comando `run` con instancia única adquirida antes de todo, e integridad contra Git de **todos** los `config/*.toml` (antes solo `permissions.toml`).

## Pruebas
`python scripts/verify_clean_copy.py` ejecuta la suite en una copia COMPROMETIDA del árbol (con `config/` sin comprometer, las pruebas de CLI que llegan hasta `bootstrap` se omiten).

```powershell
.venv\Scripts\python -m unittest discover -s tests -t . -v
```

## Notas
- LangSmith debe estar apagado: si hay variables `LANGSMITH_*`/`LANGCHAIN_*` de tracing definidas, el arranque aborta.
- Versiones y dependencias transitivas: `docs/s8-versiones.md`.
