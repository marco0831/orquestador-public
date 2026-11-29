"""Checkpoints de LangGraph con AsyncSqliteSaver (S9). El orquestador es dueño de la conexión."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

# Tipos propios que se deserializan desde los checkpoints (lista blanca explícita).
ALLOWED_MSGPACK = [("orquestador.graph.state", "NodeResult")]


@asynccontextmanager
async def open_checkpointer(path: Path | str) -> AsyncIterator[AsyncSqliteSaver]:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(path)
    try:
        saver = AsyncSqliteSaver(
            conn, serde=JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK))
        await saver.setup()
        yield saver
    finally:
        await conn.close()


async def read_state_values(saver: AsyncSqliteSaver, task_id: str) -> dict | None:
    """Valores de canal del último checkpoint del hilo `task_id` (sin necesitar el grafo)."""
    tup = await saver.aget_tuple({"configurable": {"thread_id": task_id}})
    return None if tup is None else tup.checkpoint.get("channel_values", {})
