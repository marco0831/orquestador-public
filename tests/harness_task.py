"""Proceso de prueba para matar a mitad de una tarea y reanudar.
Uso: python tests/harness_task.py <workdir> <first|second|w1|w2|e1|e2>
  first/second: nodo de SOLO LECTURA (reviewer) en vuelo.
  w1/w2: nodo CON escritura (implementer) en vuelo, con un proceso hijo real que hace de `claude` huérfano
         (guarda de runs interrumpidos + bitácora de nodos).
  e1/e2: el implementer TERMINA (node_end en la bitácora) y el proceso muere ANTES de que LangGraph guarde el checkpoint
         del nodo (os._exit); e2 reanuda solo con la bitácora (sin la guarda de runs) y debe NO reejecutar."""
import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from orquestador.config.scheduler import load_scheduler
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.gates_api import decide, show_gate
from orquestador.graph.build import build_graph
from orquestador.graph.nodes import Behavior, ExecLog
from orquestador.graph.wiring import Wiring, make_interruption_guard
from orquestador.instance import InstanceLock
from orquestador.journal import NodeJournal
from orquestador.persistence import open_checkpointer
from orquestador.recovery import Recovery
from orquestador.runner import process
from orquestador.scheduler import Scheduler

workdir, mode = Path(sys.argv[1]), sys.argv[2]
CONFIG = Path(__file__).resolve().parents[1] / "config"
WT = workdir / "wt"           # "worktree" de las pruebas e1/e2/w1/w2: un directorio de archivos


def dir_probe(task_id):
    """Sonda de estado de prueba: hash del contenido de los archivos de `wt/` (en producción: diff + archivos nuevos)."""
    h = hashlib.sha256()
    for f in sorted(WT.rglob("*")):
        if f.is_file():
            h.update(f"{f.relative_to(WT)}\0{hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode())
    return "HEAD0", h.hexdigest()


async def main():
    cfg = load_scheduler(CONFIG / "scheduler.toml")
    conn = init_db(workdir / "d.sqlite")
    WT.mkdir(exist_ok=True)
    sched_kw = {}
    if mode in ("first", "second"):
        b = Behavior(log=ExecLog(workdir / "exec.jsonl"),
                     delays={"reviewer": 120.0 if mode == "first" else 0.0})
        wiring = Wiring.for_tests()
    elif mode in ("w1", "w2"):
        first = mode == "w1"

        def start_hook(task_id, node):
            if node == "implementer" and first:
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])   # el `claude` en vuelo
                conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, pid, "
                             "pid_started) VALUES ('run-w', ?, 'frontend_implementer', 'haiku', 'low', 'running', "
                             "'2026-01-01T00:00:00Z', ?, ?)", (task_id, child.pid, process.start_time(child.pid)))
                conn.commit()
                (workdir / "child.pid").write_text(str(child.pid))

        def implementer_hook(task_id):
            conn.execute("UPDATE runs SET status='ok', finished_at='2026-01-01T00:00:09Z' "
                         "WHERE agent_name='frontend_implementer' AND status='running'")
            conn.commit()

        b = Behavior(log=ExecLog(workdir / "exec.jsonl"), start_hook=start_hook, implementer_hook=implementer_hook,
                     delays={"implementer": 120.0 if first else 0.0})
        wiring = Wiring.for_tests(interruption_guard=make_interruption_guard(conn),
                                  node_journal=NodeJournal(conn, dir_probe))
    else:   # e1 / e2
        first = mode == "e1"

        def implementer_hook(task_id):
            if first:
                (WT / "a.txt").write_text("v1", encoding="utf-8")          # el agente "escribe" en el worktree

        def after_end_hook(task_id, node):
            if first and node == "implementer":
                os._exit(86)           # muere DESPUÉS de node_end y ANTES de que LangGraph guarde el checkpoint del nodo

        b = Behavior(log=ExecLog(workdir / "exec.jsonl"), implementer_hook=implementer_hook,
                     after_end_hook=after_end_hook)
        wiring = Wiring.for_tests(node_journal=NodeJournal(conn, dir_probe))      # SOLO la bitácora
    async with open_checkpointer(workdir / "ck.sqlite") as saver:
        app = build_graph(b, cfg.scheduler.max_retries, saver, wiring)
        if mode == "w1":
            InstanceLock(workdir / "instance.lock").acquire()             # se mantiene hasta que el proceso muere
        if mode in ("w2", "e2"):
            lock = InstanceLock(workdir / "instance.lock").acquire()      # la instancia anterior murió: el SO liberó el candado
            sched_kw["recovery"] = Recovery(conn, writes_of=lambda a: a == "frontend_implementer", instance_lock=lock)
        sched = Scheduler(conn, app, cfg, **sched_kw)
        if mode in ("first", "w1", "e1"):
            T.create_task(conn, "T1", "metria", "tarea a matar")
            await sched.run_until_idle()                       # llega a GATE-PLAN
            info = await show_gate(saver, conn, "T1")
            await decide(saver, conn, "T1", "approved", tty_ok=True, user="harness",
                         typed_prefix=info["plan_hash"][:8], allow_no_fingerprint=True)
        st = await sched.run_until_idle()                      # first/w1: se cuelga; e1: muere en el nodo
        print("ESTADO FINAL", st, flush=True)
        if mode in ("w2", "e2"):
            snap = await app.aget_state({"configurable": {"thread_id": "T1"}})
            print("HALT:", snap.values.get("halt", ""), flush=True)


asyncio.run(main())
