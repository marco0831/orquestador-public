import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.memory.adr import AdrStore  # noqa: E402

store = AdrStore(ROOT / "docs" / "adr")
if store.next_number() != 16:
    raise SystemExit(f"se esperaba el ADR 0016 como siguiente, no {store.next_number():04d}")

D = "2026-11-16"
E = "docs/etapa7-verificaciones.md"
ADRS = [
    ("Bitácora de nodos con escritura y durabilidad `sync`: un agente no se reejecuta tras una caída", D,
     [f"{E} — punto-1-bitacora-de-nodos-con-escritura-criterio-13", "docs/adr/0012-un-nodo-con-escritura-nunca-se-reejecuta-tras-una.md"],
     "El ADR 0012 detiene un nodo con escritura cuando hay un run `interrupted`, pero no cubre un agente que TERMINÓ y cuyo resultado no llegó al checkpoint de LangGraph. Una caída real lo demostró: con la durabilidad por defecto (`async`) el checkpoint desde el que arranca el nodo no llegaba a disco; al reanudar, LangGraph regeneraba ids nuevos y el implementer se reejecutaba.",
     "Cada nodo con escritura registra `node_start` (antes de lanzar) y `node_end` (al terminar) en `node_journal`, con el checkpoint de LangGraph y el hash del estado del worktree (cada archivo modificado, borrado o nuevo: ruta y sha256). Si LangGraph vuelve a ejecutar el nodo desde un checkpoint del que ya había arrancado, el nodo no se lanza: va a HUMAN-INTERVENTION e informa si el worktree difiere del registrado. El scheduler invoca siempre con `durability=\"sync\"` y los nodos con escritura se niegan a arrancar si su checkpoint de arranque no está en disco. Si no se puede determinar el checkpoint, falla cerrado.",
     "Cada paso del grafo escribe su checkpoint de forma síncrona (más lento, pero seguro). La bitácora no distingue una edición manual del worktree de una del agente: solo informa que difiere. Requiere esquema v4 en la base."),
    ("`run` adquiere la instancia única antes de abrir la base o construir nada", D,
     [f"{E} — punto-2-instancia-unica-en-run-antes-de-cualquier-run-real", "docs/adr/0012-un-nodo-con-escritura-nunca-se-reejecuta-tras-una.md"],
     "La recuperación tras una caída (matar al `claude` huérfano, marcar `interrupted`) solo es correcta si no hay otra instancia viva. Un candado adquirido después de abrir o migrar la base ya habría tocado el estado compartido.",
     "`python -m orquestador run` rechaza sin efectos si no hay nodos reales ni `--stub-nodes`, adquiere el candado del sistema operativo (`data/orchestrator.lock`) y solo entonces verifica la configuración, abre y migra la base, crea los checkpoints y construye el scheduler; lo libera al terminar. Con otra instancia viva falla sin haber tocado nada. `Recovery` se niega a construirse sin el candado adquirido. Mientras no haya nodos reales, `run` solo acepta `--stub-nodes` (`REAL_NODES_ENABLED`).",
     "Los comandos de solo lectura y los de decisión de gate no toman el candado. `--stub-nodes` es solo para ensayos."),
    ("Todos los `config/*.toml` se verifican contra Git antes de cargar ninguna configuración", D,
     [f"{E} — punto-3-integridad-contra-git-de-todos-los-configtoml", "docs/adr/0006-permisos-con-alcance-de-ruta-bash-con-patrones-exa.md"],
     "El ADR 0006 solo verificaba `permissions.toml`. Pero `scheduler.toml` (topes de gasto, concurrencia, espera de bloqueos), `models.toml` (modelos y efforts), `repos.toml` (repos escribibles) y `runner.toml` (versión validada) gobiernan igual la seguridad, y se leían antes de verificar nada.",
     "El arranque exige que cada `config/*.toml` esté rastreado y sin cambios respecto a HEAD (modificado, preparado sin commit, borrado, nuevo, ignorado o repo sin commits), se verifica ANTES de interpretar ninguna configuración con un `GitGuard` de solo lectura que no depende de `repos.toml`, e informa todos los problemas a la vez. `Bootstrap` entrega además `scheduler.toml` ya verificado.",
     "Detecta cambios que no pasaron por un commit visible, no a quien tenga acceso al repositorio y comprometa la alteración."),
]
for title, date, evidence, contexto, decision, consecuencias in ADRS:
    body = f"## Contexto\n{contexto}\n\n## Decisión\n{decision}\n\n## Consecuencias\n{consecuencias}"
    a = store.create(title, body, status="accepted", evidence=evidence, date=date)
    print(f"ADR {a.number:04d} {a.title}")
print("integridad:", store.verify() or "sin problemas")
