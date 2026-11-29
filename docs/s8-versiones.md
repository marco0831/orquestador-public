# S8: versiones de dependencias (Etapa 2)

Fecha de verificación: 2026-11-14. Python 3.13.12 en Windows 11.
Regla: si la última versión tiene menos de 14 días de publicada, se usa la anterior estable.
Fuente de fechas: JSON de PyPI (primera subida de archivos del release).

| Paquete | Última | Liberada | Elegida | Liberada (elegida) |
|---|---|---|---|---|
| langgraph | 1.2.22 | 2026-11-14 | **1.2.19** | 2026-10-30 |
| langgraph-checkpoint-sqlite | 3.1.3 | 2026-10-30 | **3.1.3** | 2026-10-30 |
| pydantic | 2.14.3 | 2026-11-05 | **2.14.2** | 2026-10-29 |
| rich | 15.0.0 | 2026-04-12 | **15.0.0** | 2026-04-12 |

Descartadas de langgraph: 1.2.22 (0 d), 1.2.21 (2026-11-12) y 1.2.20 (2026-11-05), todas con menos de 14 días.

## Evidencia
- `pip install --dry-run --only-binary=:all:` resolvió sin conflictos en 3.13 (wheels `cp313` win_amd64).
- Instalación real: 45 paquetes (ver `requirements.lock`).
- `pip check`: "No broken requirements found."
- `pip show langchain-anthropic`: "Package(s) not found" (no instalado).
- Todas declaran `requires_python >=3.10` (rich `>=3.9`).

## Dependencias transitivas relevantes
- **langchain-core 1.8.0 y langsmith 0.14.17** entran como transitivas **obligatorias** de langgraph.
  **langsmith queda inerte** por el chequeo de arranque, que aborta si hay variables de LangSmith/LangChain definidas
  (`LANGSMITH_TRACING`, `LANGCHAIN_TRACING_V2`, `LANGSMITH_API_KEY`, `LANGCHAIN_API_KEY`, `LANGSMITH_ENDPOINT`).
- **PyYAML 6.0.3 es transitivo** (vía langchain-core) y **el orquestador no lo importa**.
- Tampoco se usa ningún cliente LLM de LangChain: los nodos llamarán a `claude -p` como subprocess.

## Resolución de S8
Resuelto: langgraph y langgraph-checkpoint-sqlite son compatibles con Python 3.13.
Prueba de humo: `scripts/smoke_s8.py`. Salida:
```
python 3.13.12 | langgraph 1.2.19 | langgraph-checkpoint-sqlite 3.1.3
invoke: {'n': 2}
estado desde checkpoint: {'n': 2}
ok
```

### Cómo se instancia `SqliteSaver` y por qué falló como context manager
- En langgraph-checkpoint-sqlite 3.1.3, `SqliteSaver` **no** implementa `__enter__`/`__exit__`.
  El primer intento (`with SqliteSaver(conn) as cp:`) falló con
  `TypeError: 'SqliteSaver' object does not support the context manager protocol`.
  Era un error del script, no de la librería.
- Instanciación correcta: `SqliteSaver(sqlite3.connect(path, check_same_thread=False))`.
  El orquestador es dueño de la conexión y la cierra explícitamente.
- Las versiones anteriores de la API (`SqliteSaver.from_conn_string`) usaban context manager; no se asume
  que 3.1.3 conserve ese comportamiento sin verificarlo.

## Supuestos nuevos
| ID | Supuesto | Etapa |
|---|---|---|
| S9 | El grafo asíncrono requiere `AsyncSqliteSaver` (aiosqlite) | 4 |

`aiosqlite 0.22.1` ya está instalado como transitiva de langgraph-checkpoint-sqlite.

## Conteo de paquetes
`requirements.lock` tiene **45** paquetes de terceros. La instalación real instaló 45 y `pip list` (sin `pip` ni
el paquete editable `orquestador`) también muestra 45. El "46" que figuraba en un mensaje anterior era un error
de conteo mío. Ningún paquete se añadió con `pip install -e . --no-deps`; setuptools solo se usa en el build aislado.
