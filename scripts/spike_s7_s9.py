"""Verificación de S9 (AsyncSqliteSaver) y S7 (reejecución del nodo interrumpido). Sin costo."""
import asyncio
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path
from typing import TypedDict

import aiosqlite
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

calls: Counter = Counter()


class S(TypedDict):
    log: list


async def pre(s):
    calls["pre"] += 1
    return {"log": ["pre"]}


async def gate(s):
    calls["gate"] += 1          # efecto antes de interrupt(): se repetirá al reanudar
    decision = interrupt({"pregunta": "¿aprobar?"})
    return {"log": [f"gate:{decision}"]}


async def post(s):
    calls["post"] += 1
    return {"log": ["post"]}


def build(cp):
    g = StateGraph(S)
    for n, f in (("pre", pre), ("gate", gate), ("post", post)):
        g.add_node(n, f)
    g.add_edge(START, "pre")
    g.add_edge("pre", "gate")
    g.add_edge("gate", "post")
    g.add_edge("post", END)
    return g.compile(checkpointer=cp)


async def main():
    tmp = Path(tempfile.mkdtemp())
    # --- S9a: SqliteSaver síncrono con grafo asíncrono
    sync_cp = SqliteSaver(sqlite3.connect(tmp / "sync.sqlite", check_same_thread=False))
    try:
        await build(sync_cp).ainvoke({"log": []}, {"configurable": {"thread_id": "a"}})
        print("S9a: SqliteSaver síncrono con ainvoke: FUNCIONÓ (inesperado)")
    except Exception as e:  # noqa: BLE001
        print(f"S9a: SqliteSaver síncrono con ainvoke FALLA: {type(e).__name__}: {str(e)[:120]}")
    # --- S9b: AsyncSqliteSaver
    conn = await aiosqlite.connect(tmp / "async.sqlite")
    cp = AsyncSqliteSaver(conn)
    await cp.setup()
    app = build(cp)
    cfg = {"configurable": {"thread_id": "t"}}
    r1 = await app.ainvoke({"log": []}, cfg)
    print("S9b: AsyncSqliteSaver ok; primera pasada ->", {k: v for k, v in r1.items() if k != "log"},
          "interrupt:", r1.get("__interrupt__"))
    # --- S7: reanudar
    r2 = await app.ainvoke(Command(resume="aprobado"), cfg)
    print("S7: log final:", r2["log"])
    print("S7: ejecuciones por nodo:", dict(calls))
    print("S7: pre=1 (no se repite), gate=2 (reejecutado desde el inicio), post=1 ->",
          "CONFIRMADO" if (calls["pre"], calls["gate"], calls["post"]) == (1, 2, 1) else "NO CONFIRMADO")
    # --- persistencia: nueva conexión lee el checkpoint
    await conn.close()
    conn2 = await aiosqlite.connect(tmp / "async.sqlite")
    app2 = build(AsyncSqliteSaver(conn2))
    st = await app2.aget_state(cfg)
    print("S9c: estado recuperado con conexión nueva:", st.values["log"], "next:", st.next)
    await conn2.close()


asyncio.run(main())
