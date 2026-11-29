+++
number = 1
title = "LangGraph orquesta y los nodos llaman a `claude -p` como subprocess"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/s8-versiones.md", "docs/etapa4-verificaciones.md — S9-y-S7"]
body_sha256 = "968e52b3f4221c8fc12113a93735ceea7b2a88f100ab31314b6d8da9f5dfef90"
+++
## Contexto
El orquestador debe automatizar el ciclo de desarrollo con persistencia, ramas paralelas, ciclos de corrección e interrupciones humanas, sobre una cuenta Team con OAuth (sin API key).

## Decisión
LangGraph (`StateGraph` con estado Pydantic, `thread_id` = ID de la tarea, `interrupt()` para los gates) gestiona el flujo. Cada nodo ejecuta `claude -p` como subprocess; nunca se usa `ChatAnthropic` ni otro cliente LLM de LangChain. LangSmith está apagado y el arranque aborta si hay variables de tracing.

## Consecuencias
`langchain-core` y `langsmith` entran como dependencias transitivas obligatorias (inertes por el chequeo de arranque). El control de duración, costo y permisos es del orquestador, no del cliente LLM.
