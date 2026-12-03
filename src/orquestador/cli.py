"""Punto de entrada único: python -m orquestador {check,init-db,tasks list,gate ...}."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import os
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .config.repos import check_task_mode
from .db import tasks as T
from .db.domain import init_db, schema_version
from .errors import OrchestratorError
from .notify import Notifier
from .gate_flow import release_steps as _release_steps
from .gates_api import HASH_PREFIX_LEN, GateError, make_gate_snapshotter
from . import paths
from .persistence import open_checkpointer
from .startup import bootstrap, check_langsmith
from . import gate_fingerprint, gate_flow, linked, shortcuts
from .tty import stdin_is_real_console

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
console = Console()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="orquestador", epilog=shortcuts.HELP)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="valida entorno y configuración")
    sub.add_parser("init-db", help="crea/migra domain.sqlite")
    sub.add_parser("doctor", aliases=["init"], help="verifica Python, claude, Node>=24/npm, Docker y git; crea la base vacía si falta (no instala nada)")
    sub.add_parser("migrate-data", help="mueve data/ y logs/ a %%LOCALAPPDATA%%/orquestador")
    tasks = sub.add_parser("tasks", help="tareas: list | create")
    tsub = tasks.add_subparsers(dest="action", required=True)
    tsub.add_parser("list", help="lista las tareas y su estado")
    tam = tsub.add_parser("amend", help="cambia el requerimiento SIN cambiar el id (solo pending o esperando GATE-PLAN; ADR 0036)")
    tam.add_argument("id")
    tam.add_argument("--requirement-file", required=True)
    tcn = tsub.add_parser("cancel", help="cancela una tarea atascada: estado terminal 'cancelled', libera sus bloqueos de archivos y conserva rama/worktree/evidencia")
    tcn.add_argument("id")
    tcn.add_argument("--chat", action="store_true", help="MODO CHAT (ADR 0035): sin teclear el id; exige [gates] chat = true")
    tc = tsub.add_parser("create", help="crea una tarea (modo, tope de gasto y requerimiento)")
    tc.add_argument("--repo", required=True, help="repo autorizado: candidato | metria | staffpanel")
    tc.add_argument("--mode", required=True, choices=list(T.MODES),
                    help="analysis (solo análisis) | experiment (cambio mínimo sin publicar) | verify (experimento + unit y e2e ejecutados "
                          "por el orquestador, sin publicar) | full (DAG completo hasta GATE-RELEASE; con `run --real` publica en dev, sin PR)")
    tc.add_argument("--title", required=True)
    tc.add_argument("--requirement-file", required=True, help="archivo de texto con el requerimiento (máx. 40000 caracteres)")
    tc.add_argument("--max-usd", type=float, default=None, help="tope de ESTA tarea (opcional; por defecto el de scheduler.toml)")
    tc.add_argument("--id", default=None, help="id de la tarea (por defecto T-<fecha>-<hora>)")
    tc.add_argument("--allow-write", default=None, metavar="REPO",
                    help="Etapa 12: permite a ESTA tarea escribir en un repo de solo lectura (backend). Exige consola real y teclear el repo")
    tc.add_argument("--linked-to", default=None, metavar="ID",
                    help="Etapa 12 F5: tarea ligada; la tarea ID (no terminal) espera a ésta (GATE-CIERRE aprobado o done)")
    jira = sub.add_parser("jira", help="Jira (solo lectura): auth | inbox | take <CLAVE>")
    jsub = jira.add_subparsers(dest="action", required=True)
    ja = jsub.add_parser("auth", help="guarda el token cifrado (DPAPI) una vez; luego inbox/take no piden variable")
    ja.add_argument("--clear", action="store_true", help="borra el almacén local del token")
    ja.add_argument("--status", action="store_true", help="dice si hay token (variable o almacén), sin revelarlo")
    jsub.add_parser("inbox", help="tickets asignados en los estados de config/jira.toml")
    jt = jsub.add_parser("take", help="requerimiento desde un ticket; pide teclear la clave; NO lanza run")
    jt.add_argument("key", help="clave del ticket, p. ej. SCRUM-4612")
    jt.add_argument("--repo", required=True, help="repo autorizado: candidato | metria | staffpanel")
    jt.add_argument("--mode", required=True, choices=["verify", "full"])
    jt.add_argument("--comments", type=int, default=0, help="añade los N comentarios más recientes (saneados); por defecto ninguno")
    jt.add_argument("--chat", action="store_true", help="MODO CHAT (ADR 0035): sin teclear la clave; exige [gates] chat = true")
    repos = sub.add_parser("repos", help="estado de los repos autorizados (solo lectura)")
    repos.add_argument("action", choices=["status"])
    wt = sub.add_parser("worktree", help="worktrees de los repos autorizados (solo lectura)")
    wt.add_argument("action", choices=["list"])
    wtp = sub.add_parser("wt", help="worktrees de tareas terminadas: retire <ID> [--save-patch] (requiere TTY y teclear el id)")
    wsub = wtp.add_subparsers(dest="action", required=True)
    wr = wsub.add_parser("retire", help="retira el worktree y la rama de una tarea done|failed|cancelled (nunca --force)")
    wr.add_argument("task_id")
    wr.add_argument("--save-patch", action="store_true",
                    help="si hay cambios sin confirmar: guarda patch + archivos sin seguimiento (comprimidos, con sha256), verifica que se "
                         "reaplican y solo entonces descarta. Los archivos IGNORADOS no se guardan")
    mem = sub.add_parser("memory", help="memoria local .orchestrator/ de un repo")
    mem.add_argument("action", choices=["init", "list", "show", "approve"])
    mem.add_argument("repo")
    mem.add_argument("entry_id", nargs="?")
    adr = sub.add_parser("adr", help="ADR de un repo o del propio orquestador (repo = 'orquestador')")
    adr.add_argument("action", choices=["list", "show", "ok", "no"],
                     help="ok/no: acepta o rechaza un ADR 'proposed' (exige consola real y teclear su número)")
    adr.add_argument("repo")
    adr.add_argument("number", nargs="?", type=int)
    run = sub.add_parser("run", help="ejecuta el scheduler hasta quedar ocioso (adquiere la instancia única ANTES de todo)")
    run.add_argument("--stub-nodes", action="store_true",
                     help="ENSAYO con nodos STUB: no ejecuta ningún agente ni toca repos")
    run.add_argument("--real", action="store_true",
                     help="agentes REALES (gasta dinero). Exige --tasks y teclear el id de la tarea en una consola real")
    run.add_argument("--tasks", nargs="+", default=None, metavar="ID",
                     help="con --real: ids de las ÚNICAS tareas que se tocan; acepta C1,C2 y también C1 C2 (PowerShell separa C1,C2 en dos argumentos)")
    run.add_argument("--max-usd", type=float, default=None, help="con --real: tope opcional de ESTA ejecución (por defecto solo rigen los de la configuración)")
    run.add_argument("--chat", action="store_true", help="MODO CHAT (ADR 0035): sin teclear el id; exige [gates] chat = true")
    run.add_argument("--watch", action="store_true",
                     help="tras un gate o waiting_lock, espera la decisión/liberación y reanuda SIN otro run ni teclear de nuevo (Ctrl+C sale)")
    au = sub.add_parser("auto", help="PILOTO AUTOMÁTICO: toma tickets con la etiqueta de jira.toml [auto] y los ejecuta (confirmas UNA vez)")
    au.add_argument("--max-usd", type=float, required=True, help="tope de gasto de TODA la sesión")
    au.add_argument("--once", action="store_true", help="un solo ciclo (tomar + ejecutar) y salir")
    gr = sub.add_parser("graph", help="imprime el grafo LangGraph REAL en Mermaid (pégalo en mermaid.live); solo lectura")
    gr.add_argument("--out", default=None, help="guarda un .md con el diagrama en vez de imprimirlo")
    sub.add_parser("tui", help="vistas de SOLO LECTURA: tareas, evidencia congelada, costos del día y worktrees (no escribe)")
    gate = sub.add_parser("gate", help="decisiones humanas sobre gates (requiere TTY)")
    gate.add_argument("action", choices=["show", "approve", "reject"])
    gate.add_argument("task_id")
    gate.add_argument("--chat", metavar="HASH8", default=None,
                      help="MODO CHAT (ADR 0035): decide GATE-PLAN sin TTY con los 8 caracteres del plan_hash mostrado; exige [gates] chat = true")
    return p


def cmd_check() -> None:
    boot = bootstrap(CONFIG_DIR, os.environ)
    t = Table("agente", "alias", "effort")
    for name, ag in boot.models.agents.items():
        t.add_row(name, ag.alias, ag.effort)
    console.print(t)
    r = Table("repo", "short", "base_branch", "ruta")
    for repo in boot.repos.repos:
        r.add_row(repo.name, repo.short, repo.base_branch, str(repo.path))
    console.print(r)
    console.print(f"[green]OK[/green]: LangSmith apagado, claude {boot.claude_version}, "
                  "configuración válida.")


def cmd_doctor() -> int:
    from .doctor import doctor
    ok, checks = doctor(paths.domain_db())
    t = Table("comprobación", "estado", "detalle")
    for c in checks:
        t.add_row(c.name, "OK" if c.ok else ("FALTA" if c.required else "aviso"), c.detail)
    console.print(t)
    console.print(f"Carpeta de datos: {paths.home()}", markup=False)
    console.print("[green]Entorno listo[/green]" if ok else "[red]Faltan requisitos[/red] (no se instaló nada)")
    return 0 if ok else 1


def cmd_init_db() -> None:
    conn = init_db(paths.domain_db())
    console.print(f"domain.sqlite listo (schema v{schema_version(conn)}): {paths.domain_db()}")
    conn.close()


def cmd_migrate_data() -> None:
    from .migrate_data import migrate
    rep = migrate(ROOT, paths.home())
    if rep.nothing_to_do:
        console.print("Nada que migrar (no existen data/ ni logs/ en el repo).")
        return
    for d in rep.dbs:
        console.print(f"[green]{d.name}[/green]: integrity={d.integrity} tablas={d.tables} "
                      f"digest={d.digest} log_path reescritos={d.log_paths_rewritten}")
    console.print(f"logs: {rep.log_files} archivos, {rep.log_bytes} bytes. Origen conservado como: "
                  f"{', '.join(rep.renamed)}")
    console.print(f"Destino: {paths.home()}")


def _repo_manager(sandbox_root: Path | None = None):
    from .config.repos import load_repos
    from .git.repo_manager import RepoManager
    return RepoManager(load_repos(CONFIG_DIR / "repos.toml"), sandbox_root=sandbox_root)


@contextlib.contextmanager
def _repo_manager_session(kind: str):
    """`RepoManager` con un sandbox ÚNICO para ESTA operación (`sandbox.operation_sandbox`): se borra en un `finally`; dos operaciones simultáneas no comparten carpeta."""
    from .sandbox import operation_sandbox
    with operation_sandbox(kind) as sb:
        yield _repo_manager(sb)


def cmd_repos_status() -> None:
    rm = _repo_manager()
    t = Table("repo", "rama", "upstream", "cambios locales", "remotes", "prohibidos presentes")
    for r in rm.cfg.repos:
        st = rm.status(r.short)
        t.add_row(r.short, st["branch"], str(st["upstream"]), str(st["dirty"]),
                  ", ".join(x.name for x in st["remotes"]), ", ".join(st["forbidden_present"]) or "-")
    console.print(t)


def cmd_worktree_list() -> None:
    rm = _repo_manager()
    for r in rm.cfg.repos:
        console.print(f"[bold]{r.short}[/bold]")
        for line in rm.worktree_list(r.short):
            console.print(f"  {line}")


def cmd_wt_retire(task_id: str, save_patch: bool) -> None:
    from .wt_retire import RetireService, _fmt_size
    if not stdin_is_real_console():                       # antes de abrir ningún archivo
        raise GateError("Retirar un worktree exige una terminal interactiva (TTY)")
    conn = init_db(paths.domain_db())
    stack = contextlib.ExitStack()
    try:
        svc = RetireService(stack.enter_context(_repo_manager_session("retire")), conn, paths.logs_dir())
        p = svc.plan(task_id, save_patch=save_patch)       # solo lectura: aquí se niega si hay algo sucio sin --save-patch
        out = lambda s="": console.print(s, markup=False, highlight=False)
        out(f"Retiro de {task_id}: repo {p.repo_short} | rama {p.branch} | worktree {p.path} | HEAD {p.head[:12]}")
        if p.dirty:
            out(f"CAMBIOS que se guardarán y DESCARTARÁN ({len(p.tracked)} con seguimiento, {len(p.untracked)} sin seguimiento, "
                f"{_fmt_size(sum(s for _, s in p.untracked))}):")
            for e in p.tracked:
                out(f"  {e.code} {e.path}")
            for u, s in p.untracked:
                out(f"  ?? {u} ({_fmt_size(s)})")
        else:
            out("Worktree limpio: no hay nada que guardar.")
        out(f"IGNORADOS (NO entran en el patch ni se guardan; {len(p.ignored)}): " + (", ".join(p.ignored[:15]) or "ninguno"))
        typed = input(f"Teclea el id de la tarea ({task_id}) para confirmar: ").strip()
        if typed != task_id:
            raise GateError("el id tecleado no coincide; no se retira nada")
        res = svc.execute(p)
        out("Retirado: junction " + ("quitada" if res["junction_removed"] else "no había") + f", rama {'borrada' if res['branch_deleted'] else 'CONSERVADA (tiene commits sin integrar o git no la borró)'}.")
        if "archive" in res:
            a = res["archive"]
            out(f"Guardado: {a['path']} ({a['bytes']} bytes, sha256 {a['sha256']}); verificado en sandbox; descartado: {res['discarded']}")
            eol = a["eol_normalized"]
            out("Verificación con CRLF/LF normalizado en " + (f"{len(eol)} archivo(s) de texto: {', '.join(eol)}" if eol else "ningún archivo (todo idéntico byte a byte)") + ". Los binarios se comparan exactos.")
        out(f"Canario de node_modules idéntico antes y después: {res['canary_before'] == res['canary_after']} ({res['canary_after']}).")
        out(f"Bitácora: {paths.logs_dir() / task_id / 'retire.jsonl'} (declara que los ignorados no se guardaron).")
    finally:
        stack.close()                                          # borra el sandbox de ESTA operación
        conn.close()


def cmd_memory(action: str, short: str, entry_id: str | None) -> None:
    from .memory.store import MemoryStore, MemoryStoreError
    rm = _repo_manager()
    store = MemoryStore(rm.repo(short).path)
    if action == "init":
        added = rm.ensure_excluded(short)
        store.init()
        console.print(f"{short}: .orchestrator\\ lista; .git/info/exclude "
                      f"{'actualizado' if added else 'ya contenía .orchestrator/'}.")
    elif action == "list":
        t = Table("id", "tipo", "estado", "fuente", "título")
        for e in store.list_entries():
            t.add_row(e.id, e.kind, e.status, e.source, e.title)
        console.print(t)
    else:
        if not entry_id:
            raise MemoryStoreError("falta el id de la entrada")
        e = store.get(entry_id)
        console.print(f"[bold]{e.id}[/bold] tipo={e.kind} estado={e.status} fuente={e.source} "
                      f"tarea={e.task_id or '-'} agente={e.agent or '-'}\n{e.title}\n\n{e.body}")
        if action == "approve":
            if not stdin_is_real_console():
                raise GateError("Aprobar memoria exige una terminal interactiva (TTY)")
            if input("Teclea el id completo de la entrada para aprobarla: ").strip() != e.id:
                raise MemoryStoreError("id incorrecto; no se aprueba")
            store.approve(entry_id)
            console.print(f"[green]Aprobada[/green] por {getpass.getuser()}.")


def cmd_adr(action: str, short: str, number: int | None) -> None:
    from .memory.adr import AdrError, AdrStore
    directory = ROOT / "docs" / "adr" if short == "orquestador" else \
        _repo_manager().repo(short).path / ".orchestrator" / "adr"
    store = AdrStore(directory)
    if action == "list":
        t = Table("n.º", "estado", "fecha", "título")
        for a in store.list():
            t.add_row(f"{a.number:04d}", a.status, a.date, a.title)
        console.print(t)
        for problem in store.verify():
            console.print(f"[red]INTEGRIDAD[/red]: {problem}")
    else:
        if number is None:
            raise AdrError("falta el número del ADR")
        a = store.get(number)
        console.print(f"ADR {a.number:04d} {a.title} ({a.status}, {a.date})\n"
                      f"evidencia: {', '.join(a.evidence) or '-'}\n\n{a.body}", markup=False)
        if action in ("ok", "no"):
            if not stdin_is_real_console():
                raise AdrError("aceptar o rechazar un ADR exige una terminal interactiva (TTY)")
            if input(f"Teclea {a.number:04d} para {'ACEPTAR' if action == 'ok' else 'RECHAZAR'}: ").strip() != f"{a.number:04d}":
                raise AdrError("número incorrecto; no se cambia nada")
            a = store.accept(number) if action == "ok" else store.reject(number)
            console.print(f"[green]ADR {a.number:04d} → {a.status}[/green] por {getpass.getuser()}.")


def cmd_run(stub_nodes: bool, real: bool = False, tasks: "str | list[str] | None" = None, max_usd: float | None = None,
            watch: bool = False, chat: bool = False) -> None:
    """Orden obligatorio: (1) validar las banderas (sin efectos), (2) adquirir la INSTANCIA ÚNICA, (3) solo entonces cargar y verificar
    la configuración, abrir/migrar la base, crear checkpoints y construir el scheduler; con `--real`, validar las tareas y exigir
    que la persona teclee el id ANTES de lanzar ningún agente. Con `--watch`, tras cada gate el mismo proceso espera la decisión y
    reanuda (sin nuevo tecleo). Con otra instancia viva, falla sin haber tocado nada."""
    from .instance import InstanceLock
    if stub_nodes == real:
        raise OrchestratorError("indica exactamente una opción: --stub-nodes (ensayo sin agentes) o --real (agentes reales)")
    ids: list[str] = []
    if real and not tasks:
        raise OrchestratorError("--real exige --tasks <ids>")
    if real and max_usd is not None and max_usd <= 0:
        raise OrchestratorError("--max-usd debe ser > 0")
    if not real and max_usd is not None:
        raise OrchestratorError("--max-usd solo se usa con --real")
    if tasks is not None:
        raw = [tasks] if isinstance(tasks, str) else tasks
        ids = [x.strip() for part in raw for x in part.split(",") if x.strip()]
        if not ids or len(set(ids)) != len(ids):
            raise OrchestratorError("--tasks debe listar ids no vacíos y sin repetir")
    if stub_nodes and not ids and paths.is_default_home():
        # Sin `--tasks` el scheduler toma TODAS las tareas `running` de la base como «recuperables» y las pasa por el grafo stub (abre gates y
        # snapshots reales). Contra la base de producción eso es una operación masiva, no un ensayo.
        raise OrchestratorError(f"`run --stub-nodes` sin --tasks recorrería TODAS las tareas de la base REAL ({paths.domain_db()}). "
                                "Para un ensayo usa una base temporal (ORQUESTADOR_HOME=<carpeta temporal>) o limita con --tasks <ids>.")
    lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()      # PRIMERO: antes de cualquier otra cosa
    try:
        boot = bootstrap(CONFIG_DIR, os.environ)
        asyncio.run(_run_scheduler(boot, lock, stub_nodes, ids, max_usd, watch=watch, chat=chat))
    finally:
        lock.release()


def _validate_real_tasks(conn, ids: list[str], repos=None) -> list[T.TaskMeta]:
    """Cada tarea debe existir, tener un requerimiento intacto, un modo que su repo admita (repos.toml) y un modo cuyos agentes sean
    TODOS reales (registro)."""
    from .graph.registry import missing_agents
    from .requirements import load_requirement
    metas: list[T.TaskMeta] = []
    for tid in ids:
        m = T.get_meta(conn, tid)
        if m is None:
            raise OrchestratorError(f"no existe la tarea {tid}")
        if (m.status in T.TERMINAL_BAD and not linked.is_waiting(conn, tid)) or m.status in ("done",):   # F5: blocked en espera sí
            raise OrchestratorError(f"la tarea {tid} está en estado '{m.status}': no se puede ejecutar")
        repo_cfg = next((r for r in repos.repos if r.short == m.repo_short), None) if repos is not None else None
        if repos is not None:
            why = (check_task_mode(repo_cfg, m.mode, T.write_grant(conn, tid)) if repo_cfg is not None
                   else f"el repo {m.repo_short} no está en repos.toml")
            if why:
                raise OrchestratorError(f"la tarea {tid}: {why}")
        miss = missing_agents(m.mode, e2e=repo_cfg.e2e if repo_cfg is not None else True)     # sin E2E en el repo, verify no necesita e2e_tester
        if miss:
            raise OrchestratorError(f"la tarea {tid} (modo {m.mode}) necesita agentes que aún NO son reales: {', '.join(sorted(miss))}")
        load_requirement(tid, m.requirement_sha256)                              # verifica el hash: falla si cambió
        metas.append(m)
    return metas


def _require_chat_mode(boot) -> None:
    """ADR 0035: `--chat` solo vale con `[gates] chat = true` en scheduler.toml; apagado, todo exige consola real como siempre."""
    if getattr(getattr(boot.scheduler, "gates", None), "chat", False) is not True:
        raise GateError("--chat está deshabilitado: pon `chat = true` en [gates] de config/scheduler.toml")


def _confirm_real_run(conn, boot, metas: list[T.TaskMeta]) -> None:
    """Resumen y confirmación: la persona debe teclear el id de la tarea (o los ids, separados por coma) en una consola real (nada ni nadie lo teclea por ella)."""
    from .graph.registry import MODE_AGENTS
    t = Table("tarea", "repo", "modo", "estado")
    for m in metas:
        t.add_row(m.id, m.repo_short, m.mode, m.status)
    console.print(t)
    stacks = _repo_stacks(boot.repos)
    for m in metas:                                   # los agentes van en líneas propias: una tabla estrecha los partiría
        names = set(MODE_AGENTS[m.mode])
        st, rc = stacks.get(m.repo_short), next((r for r in boot.repos.repos if r.short == m.repo_short), None)
        if st is not None:                            # F6: mostrar los agentes del stack que de verdad correrán
            names = {st.implementer if a == "frontend_implementer" else st.unit_tester if a == "unit_tester" else a for a in names}
        if rc is not None and not rc.e2e:
            names.discard("e2e_tester")
        ags = ", ".join(f"{a} ({boot.models.agents[a].alias}/{boot.models.agents[a].effort})" for a in sorted(names))
        console.print(f"  {m.id}: {ags}", markup=False, highlight=False)
    console.print("[bold]AGENTES REALES:[/bold] se lanzarán agentes de verdad (el SpendGuard solo frena ciclos descontrolados).")
    if not stdin_is_real_console():
        raise GateError("Ejecutar agentes reales exige una terminal interactiva (TTY)")
    expected = ",".join(m.id for m in metas)
    typed = input(f"Teclea el id de la tarea ({expected}) para confirmar: ").strip()
    if typed != expected:
        raise GateError("el id tecleado no coincide; no se ejecuta nada")


def _build_real_runtime(conn, boot, rm, max_usd: float | None, spend_since: str | None = None):
    from .agents.build import BuildRunner, E2eRunner, UnitRunner
    from .agents.executor import AgentExecutor
    from .agents.nodes import AgentRuntime
    from .agents.workspace import WorkspaceService
    from .graph.specs import AgentSpecFactory
    from .graph.wiring import MemoryWiring
    from .ports import PortAllocator
    from .runner.runner import ClaudeRunner
    from .spend import SpendGuard
    guard = SpendGuard(conn, boot.scheduler.spend, notifier=Notifier())      # Notifier: aviso diario de gasto (ADR 0039)
    if max_usd is not None:
        guard.begin_run(max_usd, started=spend_since)                            # tope de ESTA ejecución (o de la sesión de `auto`)
    runner = ClaudeRunner(conn, paths.logs_dir(), boot.claude_path, guard=guard, rate_limit=boot.runner.rate_limit)   # creado DESPUÉS del candado y de la confirmación
    memory = MemoryWiring(conn, lambda short: rm.repo(short).path, rm.guard)
    executor = AgentExecutor(runner, AgentSpecFactory(boot.permissions, boot.models, memory), boot.limits,
                             CONFIG_DIR / "prompts", conn)
    timeout = boot.limits.policy.build_timeout_s
    stacks = _repo_stacks(boot.repos)                       # Etapa 12 F3b: comandos y agentes según el stack del repo
    repo_of = lambda tid: conn.execute("SELECT repo_short FROM tasks WHERE id=?", (tid,)).fetchone()[0]   # noqa: E731
    # proto.1: cada repo usa los comandos de SU stack; los angular-npm quedan fuera del mapa y siguen con `npm <npm_args>` como hasta ahora.
    stack_of = {r.short: r.stack for r in boot.repos.repos}
    own = {short: st for short, st in stacks.items() if stack_of.get(short) != "angular-npm"}
    build_cmds = {short: (st.build, "") for short, st in own.items()}
    unit_cmds = {short: (st.unit, st.junit_dir) for short, st in own.items()}
    stack_env = {short: dict(st.env) for short, st in own.items()}
    prepare_cmds = {short: st.prepare for short, st in own.items() if st.prepare}
    return AgentRuntime(executor, WorkspaceService(rm, conn),
                        BuildRunner(paths.logs_dir(), timeout, per_repo=build_cmds, repo_of=repo_of, env_per_repo=stack_env,
                                    prepare_per_repo=prepare_cmds),
                        rm.guard, conn, list(boot.permissions.cfg.policy.protected_write_paths), boot.limits,
                        unit=UnitRunner(paths.logs_dir(), timeout, per_repo=unit_cmds, repo_of=repo_of, env_per_repo=stack_env,
                                        prepare_per_repo=prepare_cmds),
                        e2e=E2eRunner(paths.logs_dir(), timeout),
                        ports=PortAllocator(boot.scheduler.ports.base, boot.scheduler.ports.count),
                        ux_apply=boot.scheduler.gates.ux_apply,
                        protected_read=list(boot.permissions.cfg.policy.protected_read_paths), stacks=stacks,
                        repo_kinds={r.short: r.kind for r in boot.repos.repos})


def _repo_stacks(repos) -> dict:
    """{repo_short: Stack} de config/stacks.toml (Etapa 12)."""
    from .config.stacks import load_stacks
    st = load_stacks(CONFIG_DIR / "stacks.toml").stacks
    return {r.short: st[r.stack] for r in repos.repos}


async def _run_scheduler(boot, lock, stub_nodes: bool, ids: list[str] | None = None, max_usd: float | None = None,
                         watch: bool = False, session=None, chat: bool = False) -> dict[str, str]:
    """`session` (autopilot.AutoSession): la persona ya confirmó la sesión de `orq auto` en consola real; no se pide teclear por tarea
    y el tope de gasto cuenta desde el inicio de la sesión."""
    from .git.repo_manager import RepoManager
    from .graph.nodes import Behavior
    from .graph.production import build_production, make_initial_state
    if stub_nodes:
        console.print("[yellow]NODOS STUB[/yellow]: no se ejecuta ningún agente ni se toca ningún repo; "
                      "las tareas \"avanzan\" sin trabajo real.")
    if watch:
        console.print("[cyan]WATCH[/cyan]: en waiting_gate / waiting_lock este proceso espera y reanuda solo "
                      "(decide con `gate` o `tui` en otra consola; Ctrl+C para salir).")
    from .release_flow import ReleaseFlow
    from .sandbox import operation_sandbox
    conn = init_db(paths.domain_db())
    stack = contextlib.ExitStack()
    try:
        rm = RepoManager(boot.repos, sandbox_root=stack.enter_context(operation_sandbox("run")))      # sandbox ÚNICO de esta operación (árbol hipotético del release_hash)
        runtime = only = initial = None
        if stub_nodes and ids:
            missing = [i for i in ids if T.get_meta(conn, i) is None]
            if missing:
                raise OrchestratorError("no existe(n) la(s) tarea(s): " + ", ".join(missing))
            only = set(ids)
        if not stub_nodes:
            metas = _validate_real_tasks(conn, ids or [], boot.repos)
            if session is None and chat:
                _require_chat_mode(boot)                     # ADR 0035: el "ok" ya se dio en el chat (skill /orq)
                console.print("[bold]MODO CHAT:[/bold] agentes reales para " + ", ".join(m.id for m in metas))
            elif session is None:
                _confirm_real_run(conn, boot, metas)
            elif not session.covers(ids or []):
                raise GateError("la sesión de `auto` solo ejecuta las tareas que ella misma tomó")
            # sin sesión, la llamada es la de siempre (las pruebas sustituyen _build_real_runtime con esa firma)
            runtime = (_build_real_runtime(conn, boot, rm, max_usd, spend_since=session.started_utc) if session is not None
                       else _build_real_runtime(conn, boot, rm, max_usd))
            only, initial = set(ids or []), make_initial_state(conn, boot.repos)
        async with open_checkpointer(paths.checkpoints_db()) as saver:
            from .auto_cierre import try_auto_cierre
            from .auto_retire import try_retire_clean
            from .evidence import make_evidence_builder
            from .wt_retire import RetireService
            flow = ReleaseFlow(conn, rm, None if stub_nodes else _release_steps(conn, rm))   # con `run --real`, la publicación es real (9.6)
            fp = None if stub_nodes else gate_fingerprint.fingerprint_fn(conn, rm)
            # el snapshot de GATE-RELEASE lleva el borrador, su release_hash y QUÉ hará la aprobación (sin el hash, el release aborta)
            snapshotter = make_gate_snapshotter(conn, paths.logs_dir(),
                                                make_evidence_builder(conn, rm.guard, flow.draft_for_gate, publishes=flow.steps is not None),
                                                fingerprint=fp)
            auto_cierre = None
            gp = None if stub_nodes or fp is None else getattr(boot.scheduler, "gates", None)   # stub o sin configuración: sin gates automáticos
            if gp is not None and (gp.cierre == "when_green" or gp.plan == "when_low_risk" or gp.chat):
                from .auto_cierre import try_auto_plan, try_auto_release

                async def auto_cierre(task_id: str) -> bool:        # cada función comprueba SU gate pendiente y su evidencia
                    if gp.plan == "when_low_risk" and await try_auto_plan(saver, conn, task_id, release_draft=flow.draft_for_gate):
                        return True
                    if gp.chat and flow.steps is not None and await try_auto_release(saver, conn, task_id, release_draft=flow.draft_for_gate):
                        return True
                    if gp.cierre == "when_green":
                        return await try_auto_cierre(saver, conn, task_id, fingerprint=fp, release_draft=flow.draft_for_gate)
                    return False
            on_done = None
            if not stub_nodes and boot.scheduler.retire.auto_clean_on_done:
                retire_svc = RetireService(rm, conn, paths.logs_dir())

                def on_done(tid, _svc=retire_svc, _conn=conn):
                    from .auto_retire import try_commit_experiment
                    sha = try_commit_experiment(_svc, _conn, tid)
                    detail = try_retire_clean(_svc, tid)
                    return "; ".join(x for x in [(f"commit experiment {sha}" if sha else None), detail] if x) or None
            _, sched, _ = build_production(conn, Behavior(), saver, boot.scheduler, rm, boot.permissions, lock, runtime,
                                           only=only, initial_state=initial, gate_snapshotter=snapshotter,
                                           notifier=None if stub_nodes else Notifier(), watch=watch,
                                           auto_cierre=auto_cierre, on_done=on_done,
                                           on_event=lambda m: console.print(f"[dim]{m}[/dim]"))
            states = await sched.run_until_idle()
        shown = {k: v for k, v in states.items() if only is None or k in only}
        t = Table("id", "estado", "detalle")
        for tid, st in shown.items():
            t.add_row(tid, st, sched.errors.get(tid) or sched.details.get(tid, ""))
        console.print(t if shown else "Sin tareas.")
        if not stub_nodes and not watch and session is None:
            console.print("Siguiente paso: `gate show <tarea>` / `tui`; luego `run --real --watch --tasks ...` "
                          "(o otro `run --real` puntual).")
        return shown
    finally:
        stack.close()                                          # borra el sandbox de ESTA operación
        conn.close()


def cmd_auto(max_usd: float, once: bool) -> None:
    """ADR 0033. Instancia única -> configuración -> confirmación de SESIÓN en consola real (teclear AUTO) -> ciclos: tomar tickets etiquetados
    y ejecutar SOLO las tareas que tomó esta sesión, con un tope de gasto de sesión. Ctrl+C sale entre ciclos o dentro de uno."""
    import time
    from .autopilot import AutoSession, intake, runnable
    from .instance import InstanceLock
    from .jira import take as jtake
    from .jira.client import JiraClient
    from .jira.config import load_jira
    if max_usd <= 0:
        raise OrchestratorError("--max-usd debe ser > 0")
    if not stdin_is_real_console():
        raise GateError("`auto` exige una terminal interactiva (TTY) para confirmar la sesión")
    lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()
    try:
        boot = bootstrap(CONFIG_DIR, os.environ)                                # incluye integridad de config/*.toml contra Git
        jcfg = load_jira(CONFIG_DIR / "jira.toml")
        a, g = jcfg.auto, boot.scheduler.gates
        console.print(f"PILOTO AUTOMÁTICO\n  toma: tickets asignados a {jcfg.site.email} con la etiqueta '{a.label}'\n"
                      f"  repo por etiqueta: {a.repo_labels}\n  modo: {a.mode} ('{a.full_label}' pide full)\n"
                      f"  GATE-PLAN: {g.plan} | GATE-CIERRE: {g.cierre} | GATE-RELEASE: SIEMPRE tú\n"
                      f"  tope de la sesión: {max_usd:.2f} USD | cada {a.interval_min} min | máx. {a.max_new_per_cycle} tickets por ciclo",
                      markup=False)
        if input("Teclea AUTO para iniciar la sesión: ").strip() != "AUTO":
            raise GateError("no se tecleó AUTO; no se inicia nada")
        session = AutoSession(max_usd=max_usd, confirmed=True)
        client = JiraClient(jcfg, os.environ, home=paths.home())
        secrets = list(dict.fromkeys(jtake.env_secrets(os.environ) + [client.token]))
        repo_modes = {r.short: list(r.modes) for r in boot.repos.repos}
        while True:
            conn = init_db(paths.domain_db())
            try:
                prep = lambda **kw: jtake.prepare(client, jcfg, comments_n=0, repos_path=CONFIG_DIR / "repos.toml", conn=conn,
                                                  draft_dir=jtake.default_draft_dir(paths.logs_dir()), secrets=secrets, **kw)
                created, skipped = intake(client, jcfg, conn, session, repo_modes=repo_modes, prepare=prep,
                                          commit=jtake.commit_auto, secrets=secrets)
                ids = runnable(conn, session)
            finally:
                conn.close()
            for p in skipped:
                console.print(f"  omitido {p.key}: {p.skip}", markup=False)
            console.print(f"ciclo: {len(created)} tomados ({', '.join(created) or '-'}), {len(ids)} por ejecutar", markup=False)
            if ids:
                asyncio.run(_run_scheduler(boot, lock, False, ids, max_usd, session=session))
            if once:
                return
            time.sleep(a.interval_min * 60)
    except KeyboardInterrupt:
        console.print("Sesión de `auto` terminada por la persona.")
    finally:
        lock.release()


def cmd_tasks_create(args) -> None:
    """Crea una tarea. La configuración debe estar comprometida (integridad); el requerimiento se copia fuera de los repos, se sanea
    y se ata a la tarea por su SHA-256. El tope de gasto es opcional (por defecto, el de la configuración)."""
    from datetime import datetime
    from .config.integrity import read_only_guard, verify_config_integrity
    from .config.repos import load_repos
    from .config.scheduler import load_scheduler
    from .requirements import RequirementError, _path as requirement_path, store_requirement
    verify_config_integrity(CONFIG_DIR, read_only_guard())
    repos = load_repos(CONFIG_DIR / "repos.toml")
    load_scheduler(CONFIG_DIR / "scheduler.toml")            # valida la configuración; sin tope por tarea (ADR 0039)
    if args.repo not in {r.short for r in repos.repos}:
        raise OrchestratorError(f"repo no autorizado: {args.repo} (usa {', '.join(r.short for r in repos.repos)})")
    repo_cfg = next(r for r in repos.repos if r.short == args.repo)
    allow = getattr(args, "allow_write", None)
    if allow is not None:
        if allow != args.repo or repo_cfg.access != "read":
            raise OrchestratorError(f"--allow-write {allow}: solo vale para el repo de la tarea y si es de solo lectura "
                                    f"({args.repo} es '{repo_cfg.access}')")
        if not stdin_is_real_console():
            raise GateError("--allow-write exige una terminal interactiva (TTY): nadie lo concede por ti")
        typed = input(f"PERMISO DE ESCRITURA en {allow} (backend de solo lectura) para esta tarea. Teclea el repo ({allow}) para "
                      "confirmar: ").strip()
        if typed != allow:
            raise GateError("el repo tecleado no coincide; no se crea la tarea")
    why = check_task_mode(repo_cfg, args.mode, allow)
    if why:
        raise OrchestratorError(why)
    if args.max_usd is not None and args.max_usd <= 0:
        raise OrchestratorError("--max-usd debe ser > 0")
    try:
        text = Path(args.requirement_file).read_bytes().decode("utf-8")      # bytes crudos: store_requirement normaliza los saltos
    except (OSError, UnicodeDecodeError) as e:
        raise RequirementError(f"no se pudo leer {args.requirement_file}: {e}") from e
    task_id = args.id or datetime.now().strftime("T-%Y%m%d-%H%M%S")
    origin = getattr(args, "linked_to", None)
    note = ""
    if origin is not None:                                   # F5: se valida ANTES de guardar nada
        c0 = init_db(paths.domain_db())
        try:
            linked.check_origin(c0, origin)
        finally:
            c0.close()
    sha = store_requirement(task_id, text)
    conn = init_db(paths.domain_db())
    try:
        T.create_task(conn, task_id, args.repo, args.title, mode=args.mode, max_usd=args.max_usd, requirement_sha256=sha)
        if allow is not None:
            T.grant_write(conn, task_id, allow, getpass.getuser())
        if origin is not None:
            note = linked.link(conn, origin, task_id)
    except Exception as e:  # noqa: BLE001 - no dejar un requerimiento huérfano si la tarea no se creó
        requirement_path(task_id, None).unlink(missing_ok=True)
        raise OrchestratorError(f"no se pudo crear la tarea {task_id}: {e}") from e
    finally:
        conn.close()
    console.print(f"[green]Tarea creada[/green]: {task_id} | repo {args.repo} | modo {args.mode} | tope "
                  f"{f'{args.max_usd:.2f} USD' if args.max_usd is not None else 'el de la configuración'} | requerimiento {sha[:12]}…")
    if note:
        console.print(f"[cyan]Tarea ligada[/cyan]: {note}", markup=True, highlight=False)


async def _tasks_amend(task_id: str, req_file: str) -> None:
    from .amend import amend_task
    from .instance import InstanceLock
    from .requirements import RequirementError
    try:
        text = Path(req_file).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise RequirementError(f"no se pudo leer {req_file}: {e}") from e
    lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()   # no se edita con un run activo
    conn = init_db(paths.domain_db())
    try:
        async with open_checkpointer(paths.checkpoints_db()) as saver:
            sha = await amend_task(conn, saver, task_id, text, getpass.getuser())
    finally:
        conn.close()
        lock.release()
    console.print(f"[green]Tarea editada[/green]: {task_id} vuelve a pending | requerimiento {sha[:12]}… (el anterior se conserva)")


def cmd_tasks_cancel(task_id: str, chat: bool) -> None:
    from .cancel import cancel_task
    from .instance import InstanceLock
    if chat:
        _require_chat_mode(bootstrap(CONFIG_DIR, os.environ))   # ADR 0035: el "ok" ya se dio en el chat
    elif not stdin_is_real_console():
        raise GateError("Cancelar una tarea exige una terminal interactiva (TTY)")
    lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()   # no se cancela con un run activo
    conn = init_db(paths.domain_db())
    try:
        if not chat:
            typed = input(f"Teclea el id de la tarea ({task_id}) para confirmar: ").strip()
            if typed != task_id:
                raise GateError("el id tecleado no coincide; no se cancela nada")
        with _repo_manager_session("cancel") as rm:
            res = cancel_task(conn, task_id, rm=rm, logs_dir=paths.logs_dir())
    finally:
        conn.close()
        lock.release()
    console.print(f"[green]Tarea cancelada[/green]: {task_id} | bloqueos liberados: {res['freed_locks']}", markup=True, highlight=False)
    console.print(f"Se conservan: rama {res['branch'] or '-'} | worktree {res['worktree'] or '-'} | evidencia", markup=False, highlight=False)
    if res.get("patch"):
        console.print(f"Diff guardado como evidencia: {res['patch']}", markup=False, highlight=False)
    if res.get("patch_error"):
        console.print(f"No se pudo guardar el diff ({res['patch_error']}); el worktree se conserva intacto", markup=False, highlight=False)


def cmd_tasks_list() -> None:
    conn = init_db(paths.domain_db())
    try:
        t = Table("id", "repo", "modo", "prioridad", "estado", "título")
        st = T.statuses(conn)
        for r in T.list_tasks(conn):
            m = T.get_meta(conn, r.id)
            t.add_row(r.id, r.repo_short, m.mode if m else "-", str(r.priority), linked.wait_label(conn, r.id, r.status, st), r.title)
        console.print(t)
    finally:
        conn.close()


def cmd_jira(action: str, key: str | None, repo: str | None, mode: str | None, comments: int = 0,
             *, clear: bool = False, status: bool = False, chat: bool = False) -> None:
    """Jira, solo lectura (9b). `auth` guarda el token (DPAPI); `inbox`/`take` lo resuelven solos. `take` no lanza `run`."""
    from rich.text import Text
    from .config.integrity import read_only_guard, verify_config_integrity
    from .jira import auth as jauth
    from .jira import secrets as jsecrets
    from .jira import take as jtake
    from .jira.client import JiraClient
    from .jira.config import load_jira
    from .jira.inbox import run_inbox
    from .notify import Notifier
    verify_config_integrity(CONFIG_DIR, read_only_guard())
    cfg = load_jira(CONFIG_DIR / "jira.toml")
    if action == "auth":
        if status:
            console.print(jsecrets.status(cfg.site.token_env, os.environ, paths.home()), markup=False)
            return
        if clear:
            gone = jsecrets.clear(paths.home())
            console.print("Almacén de Jira borrado." if gone else "No había almacén de Jira.")
            return
        if not jsecrets.store_supported():                                     # macOS/Linux: sin DPAPI
            raise OrchestratorError(jsecrets.missing_store_message(cfg.site.token_env))
        if not stdin_is_real_console():
            raise OrchestratorError("jira auth exige una terminal interactiva (TTY)")
        console.print("Pega el API token de Atlassian (no se muestra). Una sola vez; queda cifrado con DPAPI.", markup=False)
        token = getpass.getpass("Token: ").strip()
        # Verifica /myself antes de guardar: si el token es malo, no se escribe nada.
        path = jauth.verify_and_store(cfg, os.environ, token, paths.home())
        console.print(f"[green]OK[/green]: token verificado y guardado en {path} (cuenta {cfg.site.email}). "
                      "Ya puedes usar `jira inbox` / `jira take` sin variable de entorno.")
        return
    client = JiraClient(cfg, os.environ, home=paths.home())
    secrets = list(dict.fromkeys(jtake.env_secrets(os.environ) + [client.token]))
    if action == "inbox":
        notifier = Notifier()
        try:
            rows, new = run_inbox(client, cfg, paths.logs_dir() / "jira" / "seen.json", secrets, notifier)
        finally:
            notifier.flush()
        table = Table("clave", "título", "estado", "prioridad")
        for r in rows:
            table.add_row(Text(r.key), Text(r.title), Text(r.status), Text(r.priority))
        console.print(table)
        console.print(f"{new} nuevos desde la última consulta ({len(rows)} asignados)", markup=False)
        if not rows:
            console.print("Identidad verificada, 0 resultados. Si esperabas tickets, revisa el alcance de lectura de issues "
                          "del token.", markup=False)
        return
    conn = init_db(paths.domain_db())
    try:
        draft = jtake.prepare(client, cfg, key=key, repo=repo, mode=mode, comments_n=comments, repos_path=CONFIG_DIR / "repos.toml",
                              conn=conn, draft_dir=jtake.default_draft_dir(paths.logs_dir()), secrets=secrets)
        console.print(draft.text, markup=False, highlight=False)               # el texto de Jira no es markup de rich
        console.print(f"Borrador: {draft.path}", markup=False)
        if chat:                                                               # ADR 0035: el "ok" ya se dio en el chat
            _require_chat_mode(bootstrap(CONFIG_DIR, os.environ))
            sha = jtake.commit(conn, draft, tty_ok=True, confirm=lambda _prompt: draft.key)
        else:
            sha = jtake.commit(conn, draft, tty_ok=stdin_is_real_console(), confirm=input)
    finally:
        conn.close()
    console.print(f"[green]Tarea creada[/green]: {draft.key} | repo {draft.repo} | modo {draft.mode} | requerimiento {sha[:12]}… "
                  "(no se lanzó run)")


def cmd_tui() -> None:
    """`orq tui`: vistas de SOLO LECTURA (10a.1). La base se abre con `mode=ro`: no se crea, no se migra y ninguna vista escribe.
    Decidir gates (10a.2) solo si hay consola real: la app evalúa `console_ok` al arrancar y al decidir (`tui/decide.py`)."""
    from .tui.app import OrchestratorTui
    from .tui.decide import DecideContext
    from .tui.readonly import open_readonly
    conn = open_readonly(paths.domain_db())
    try:
        with _repo_manager_session("tui") as rm:
            ctx = DecideContext(paths.domain_db(), paths.checkpoints_db(), paths.logs_dir(), rm,
                                console_ok=lambda: False, user=getpass.getuser())     # la app sustituye console_ok por la suya
            OrchestratorTui(conn, paths.logs_dir(), rm, decide_ctx=ctx).run()
    finally:
        conn.close()


async def _gate(action: str, task_id: str, chat: str | None = None) -> None:
    if chat is not None:                                   # ADR 0035: solo con [gates] chat = true y solo GATE-PLAN (lo impone decide)
        if action == "show":
            raise GateError("--chat solo aplica a approve|reject")
        _require_chat_mode(bootstrap(CONFIG_DIR, os.environ))
    elif action != "show" and not stdin_is_real_console():  # antes de abrir ningún archivo
        raise GateError("Las decisiones de gate exigen una terminal interactiva (TTY)")
    conn = init_db(paths.domain_db())
    stack = contextlib.ExitStack()
    try:
        rm = stack.enter_context(_repo_manager_session("gate"))
        flow, evidence = gate_flow.context(conn, rm)           # 9.5/9.7: borrador, release_hash y qué hace aprobar (el cableado de `run --real`)
        async with open_checkpointer(paths.checkpoints_db()) as saver:
            pres = await gate_flow.present(saver, conn, task_id, flow, evidence)
            out = lambda s="": console.print(s, markup=False, highlight=False)       # el texto de los agentes no es markup de rich
            out(pres.text)
            if pres.decided:                   # gate ya decidido (p. ej. tarea `done`): decisión + snapshot inmutable
                if action != "show":
                    raise GateError(f"La tarea {task_id} no tiene un gate pendiente")
                return
            if action == "show":
                return
            # la evidencia que la persona está viendo se congela ANTES de decidir (no-op si ya se congeló al abrir el gate)
            gate_flow.freeze(conn, paths.logs_dir(), pres)
            typed = None
            if chat is not None:
                typed = chat.strip() if action == "approve" else None
            elif action == "approve":
                which = "release_hash" if pres.info["gate"] == "GATE-RELEASE" else "plan_hash"
                typed = input(f"Teclea los primeros {HASH_PREFIX_LEN} caracteres del {which}: ").strip()
            elif chat is None and input("Escribe RECHAZAR para confirmar: ").strip() != "RECHAZAR":
                raise GateError("Rechazo no confirmado")
            from .auto_cierre import CHAT_PREFIX
            who = CHAT_PREFIX + getpass.getuser() if chat is not None else getpass.getuser()
            await gate_flow.decide_gate(saver, conn, task_id, action, typed=typed, release_draft=flow.draft_for_gate,
                                        tty_ok=stdin_is_real_console(), user=who,
                                        fingerprint=gate_fingerprint.fingerprint_fn(conn, rm), chat=chat is not None)
            console.print(f"[green]Registrado[/green]: {action} por {who}.")
            out(gate_flow.outcome(action, task_id))
    finally:
        stack.close()                                          # borra el sandbox de ESTA operación
        conn.close()


def _force_utf8_when_redirected() -> None:
    """Con la salida redirigida (a un archivo o por tubería: `| Set-Clipboard`) Windows usa cp1252 y los caracteres fuera de él
    (→, ✓, comillas tipográficas) truenan con UnicodeEncodeError. Si NO es una consola, se fuerza UTF-8 en stdout y stderr."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):      # flujo sin reconfigure (p. ej. un StringIO de pruebas): no se toca
            pass


def _repo_shorts() -> list[str]:
    from .config.repos import load_repos
    return [r.short for r in load_repos(CONFIG_DIR / "repos.toml").repos]


def main(argv: list[str] | None = None) -> int:
    _force_utf8_when_redirected()
    try:
        argv = shortcuts.expand(sys.argv[1:] if argv is None else argv, _repo_shorts)
    except OrchestratorError as e:
        console.print(f"[red]ERROR[/red]: {e}")
        return 2
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "check":
            cmd_check()
            return 0
        if args.cmd in ("doctor", "init"):
            return cmd_doctor()
        check_langsmith(os.environ)
        if args.cmd == "init-db":
            cmd_init_db()
        elif args.cmd == "migrate-data":
            cmd_migrate_data()
        elif args.cmd == "graph":
            from .graph.build import mermaid
            text = mermaid()
            if args.out:
                Path(args.out).write_text(f"```mermaid\n{text}```\n", encoding="utf-8")
                console.print(f"Grafo guardado en {args.out}")
            else:
                print(text)
        elif args.cmd == "memory":
            cmd_memory(args.action, args.repo, args.entry_id)
        elif args.cmd == "adr":
            cmd_adr(args.action, args.repo, args.number)
        elif args.cmd == "repos":
            cmd_repos_status()
        elif args.cmd == "worktree":
            cmd_worktree_list()
        elif args.cmd == "wt":
            cmd_wt_retire(args.task_id, args.save_patch)
        elif args.cmd == "run":
            cmd_run(args.stub_nodes, args.real, args.tasks, args.max_usd, watch=args.watch, chat=args.chat)
        elif args.cmd == "tasks":
            if args.action == "amend":
                asyncio.run(_tasks_amend(args.id, args.requirement_file))
            elif args.action == "cancel":
                cmd_tasks_cancel(args.id, getattr(args, "chat", False))
            else:
                cmd_tasks_create(args) if args.action == "create" else cmd_tasks_list()
        elif args.cmd == "auto":
            cmd_auto(args.max_usd, args.once)
        elif args.cmd == "tui":
            cmd_tui()
        elif args.cmd == "gate":
            asyncio.run(_gate(args.action, args.task_id, chat=args.chat))
        elif args.cmd == "jira":
            cmd_jira(args.action, getattr(args, "key", None), getattr(args, "repo", None), getattr(args, "mode", None),
                     getattr(args, "comments", 0), clear=getattr(args, "clear", False), status=getattr(args, "status", False),
                     chat=getattr(args, "chat", False))
    except OrchestratorError as e:
        console.print(f"[red]ERROR[/red]: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
