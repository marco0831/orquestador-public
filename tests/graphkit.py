"""Soporte de pruebas del grafo/scheduler (sin `claude`, sin costo)."""
from __future__ import annotations

import hashlib
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from orquestador.config.scheduler import load_scheduler
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.gates_api import decide, show_gate
from orquestador.graph.build import build_graph
from orquestador.graph.nodes import Behavior, ExecLog
from orquestador.graph.wiring import Wiring
from orquestador.persistence import open_checkpointer
from orquestador.release_check import make_release_verifier
from orquestador.scheduler import Scheduler

CONFIG = Path(__file__).resolve().parents[1] / "config"


@asynccontextmanager
async def kit(behavior: Behavior | None = None, *, limit: int | None = None,
              max_retries: int | None = None, workdir: Path | None = None,
              cross_check: bool = False, parts=None, sched_kw=None, wiring_factory=None):
    """`parts(conn) -> dict` aporta piezas del Wiring (locks, write_verifier, ...); `sched_kw(conn) -> dict` kwargs del Scheduler."""
    tmp = None if workdir else tempfile.TemporaryDirectory()
    d = workdir or Path(tmp.name)
    cfg = load_scheduler(CONFIG / "scheduler.toml")
    updates = {}
    if limit is not None:
        updates["max_concurrent_tasks"] = limit
    if max_retries is not None:
        updates["max_retries"] = max_retries
    if updates:
        cfg = cfg.model_copy(update={"scheduler": cfg.scheduler.model_copy(update=updates)})
    log = ExecLog(d / "exec.jsonl")
    b = behavior or Behavior()
    b.log = log
    conn = init_db(d / "d.sqlite")
    try:
        async with open_checkpointer(d / "ck.sqlite") as saver:
            kw = dict(parts(conn)) if parts else {}
            if cross_check:
                kw["release_verifier"] = make_release_verifier(conn)
            wiring = wiring_factory(conn) if wiring_factory else Wiring.for_tests(**kw)
            app = build_graph(b, cfg.scheduler.max_retries, saver, wiring)
            yield SimpleNamespace(conn=conn, saver=saver, app=app, log=log, cfg=cfg, dir=d, wiring=wiring,
                                  sched=Scheduler(conn, app, cfg, **(sched_kw(conn) if sched_kw else {})),
                                  behavior=b)
    finally:
        conn.close()
        if tmp:
            tmp.cleanup()


def stub_release_draft(task_id, vals):
    """Calculador del release_hash de los kits SIN repo (grafo stub): un hash derivado del plan, solo para poder aprobar GATE-RELEASE en pruebas."""
    return SimpleNamespace(release_hash=hashlib.sha256(("stub-release:" + vals["plan_hash"]).encode()).hexdigest())


async def approve_pending(k, decision: str = "approved", only: set[str] | None = None) -> list[str]:
    """Simula la decisión humana (tty_ok=True) para todas las tareas en waiting_gate. En GATE-RELEASE teclea el release_hash: el calculador real de
    `real_kit` (k.release_tools) o, en los kits sin repo, `stub_release_draft`."""
    done = []
    for t in T.list_tasks(k.conn, "waiting_gate"):
        g = T.latest_gate(k.conn, t.id)
        if g and g[3] == "pending" and (only is None or t.id in only):
            tools = getattr(k, "release_tools", None)
            draft = tools[1] if tools else stub_release_draft
            info = await show_gate(k.saver, k.conn, t.id, tools[0] if tools else None, draft)
            prefix = (info["release_hash"] if info["gate"] == "GATE-RELEASE" and "release_hash" in info else info["plan_hash"])[:8]
            await decide(k.saver, k.conn, t.id, decision, tty_ok=True, user="tester", typed_prefix=prefix, release_draft=draft,
                         allow_no_fingerprint=True)       # ayudante heredado: sin huella (la ruta real de src/ siempre la pasa)
            done.append(t.id)
    return done


async def run_to_completion(k, max_rounds: int = 10) -> dict[str, str]:
    """Alterna scheduler y aprobaciones humanas hasta que no haya nada pendiente de gate."""
    st = await k.sched.run_until_idle()
    for _ in range(max_rounds):
        if not await approve_pending(k):
            break
        st = await k.sched.run_until_idle()
    return st
