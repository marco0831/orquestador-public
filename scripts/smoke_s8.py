"""Prueba de humo S8: StateGraph + SqliteSaver (síncrono) en memoria."""
import importlib.metadata as m
import sqlite3
import sys
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph


class S(TypedDict):
    n: int


print(
    "python", sys.version.split()[0],
    "| langgraph", m.version("langgraph"),
    "| langgraph-checkpoint-sqlite", m.version("langgraph-checkpoint-sqlite"),
)
g = StateGraph(S)
g.add_node("a", lambda s: {"n": s["n"] + 1})
g.add_edge(START, "a")
g.add_edge("a", END)

# En 3.1.3 SqliteSaver NO es context manager: se instancia con una conexión sqlite3.
cp = SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False))
app = g.compile(checkpointer=cp)
cfg = {"configurable": {"thread_id": "t"}}
print("invoke:", app.invoke({"n": 1}, cfg))
print("estado desde checkpoint:", app.get_state(cfg).values)
print("ok")
