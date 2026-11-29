+++
number = 4
title = "`--strict-mcp-config` activo por defecto"
status = "accepted"
date = "2026-11-14"
supersedes = []
evidence = ["docs/etapa4-verificaciones.md — 3-medicion-de-contexto-por-combinacion-de-herramientas", "docs/s1-s6-experimentos.md — S12"]
body_sha256 = "f18c2df0ebf48a4e2cb695cad790a466f8d2e64e7c231d5e8d94934bd9014bda"
+++
## Contexto
Con un segundo turno, los conectores MCP del usuario añadían 40-90 mil tokens al contexto (la medición de un turno de la Etapa 3 no podía verlo).

## Decisión
El runner pasa `--strict-mcp-config` sin `--mcp-config`: los agentes no tienen MCP. Reduce el contexto del turno 2 de 48-95k a ~7k tokens y el costo por corrida ~8 veces.

## Consecuencias
Cualquier acceso a Jira por MCP (Etapa 9) debe habilitarse explícitamente por agente.
