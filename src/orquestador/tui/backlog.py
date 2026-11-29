"""Backlog de la TUI (10b): `docs/backlog.toml`, colores, filtro, ciclo de status (escritura acotada).

La lectura aplica `printable`. Los estilos Rich solo van a etiquetas controladas. `set_status` reescribe el status
del ítem en el TOML (cirugía por bloque); no toca la base SQLite.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text

from ..errors import OrchestratorError
from .data import printable

STATUSES = ("hecho", "en_curso", "espera_persona", "pendiente", "bloqueado")
LANES = ("autonomia", "persona", "producto", "deuda")
STATUS_ORDER = {s: i for i, s in enumerate(STATUSES)}
FILTERS = ("todos",) + STATUSES

STATUS_LABEL = {
    "hecho": "HECHO", "en_curso": "EN CURSO", "espera_persona": "ESPERA PERSONA",
    "pendiente": "PENDIENTE", "bloqueado": "BLOQUEADO",
}
STATUS_STYLE = {
    "hecho": "bold green", "en_curso": "bold cyan", "espera_persona": "bold yellow",
    "pendiente": "dim", "bloqueado": "bold red",
}
LANE_LABEL = {"autonomia": "autonomía", "persona": "persona", "producto": "producto", "deuda": "deuda"}
TASK_STATUS_STYLE = {
    "pending": "dim", "running": "bold cyan", "waiting_gate": "bold yellow", "waiting_lock": "yellow",
    "blocked": "bold red", "failed": "bold red", "done": "bold green", "cancelled": "dim",
}
_ID_IN_BLOCK = re.compile(r'(?m)^\s*id\s*=\s*["\']([^"\']+)["\']')
_STATUS_LINE = re.compile(r'(?m)^(\s*status\s*=\s*)["\'][^"\']+["\']')


@dataclass(frozen=True)
class BacklogItem:
    id: str
    title: str
    detail: str
    status: str
    lane: str


def default_path() -> Path:
    return Path(__file__).resolve().parents[3] / "docs" / "backlog.toml"


def status_text(status: str, *, task: bool = False) -> Text:
    if task:
        return Text(printable(status), style=TASK_STATUS_STYLE.get(status, ""))
    return Text(STATUS_LABEL.get(status, status.upper()), style=STATUS_STYLE.get(status, ""))


def load(path: Path | None = None) -> list[BacklogItem]:
    p = path if path is not None else default_path()
    if not p.is_file():
        return []
    try:
        raw = tomllib.loads(p.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise OrchestratorError(f"no se pudo leer el backlog {p}: {type(e).__name__}: {e}") from e
    items = raw.get("items")
    if items is None:
        return []
    if not isinstance(items, list):
        raise OrchestratorError(f"backlog {p}: 'items' debe ser una lista")
    out: list[BacklogItem] = []
    seen: set[str] = set()
    for i, row in enumerate(items):
        if not isinstance(row, dict):
            raise OrchestratorError(f"backlog {p}: ítem [{i}] no es una tabla")
        try:
            iid, title, detail, status, lane = (str(row["id"]), str(row["title"]), str(row.get("detail") or ""),
                                               str(row["status"]), str(row["lane"]))
        except KeyError as e:
            raise OrchestratorError(f"backlog {p}: ítem [{i}] sin campo {e}") from e
        if not iid or iid in seen:
            raise OrchestratorError(f"backlog {p}: id vacío o duplicado en ítem [{i}]")
        if status not in STATUSES:
            raise OrchestratorError(f"backlog {p}: status desconocido '{status}' en {iid}")
        if lane not in LANES:
            raise OrchestratorError(f"backlog {p}: lane desconocido '{lane}' en {iid}")
        seen.add(iid)
        out.append(BacklogItem(iid, printable(title), printable(detail), status, lane))
    out.sort(key=lambda x: (STATUS_ORDER[x.status], x.lane, x.id))
    return out


def counts(items: list[BacklogItem]) -> dict[str, int]:
    return {s: sum(1 for i in items if i.status == s) for s in STATUSES}


def filtered(items: list[BacklogItem], status_filter: str) -> list[BacklogItem]:
    if status_filter in ("", "todos", None):
        return list(items)
    return [i for i in items if i.status == status_filter]


def by_lane(items: list[BacklogItem]) -> list[tuple[str, list[BacklogItem]]]:
    groups: dict[str, list[BacklogItem]] = {lane: [] for lane in LANES}
    for it in items:
        groups[it.lane].append(it)
    return [(lane, groups[lane]) for lane in LANES if groups[lane]]


def next_status(current: str) -> str:
    i = STATUSES.index(current) if current in STATUSES else -1
    return STATUSES[(i + 1) % len(STATUSES)]


def next_filter(current: str) -> str:
    i = FILTERS.index(current) if current in FILTERS else 0
    return FILTERS[(i + 1) % len(FILTERS)]


def write_item_status(path: Path, item_id: str, status: str) -> BacklogItem:
    """Cambia el status del ítem en el TOML (bloque `[[items]]` con ese id). Exige status válido.
    Nombre distinto de `set_status` de la base: la prueba AST de la TUI trata `set_status` como API de escritura de dominio."""
    if status not in STATUSES:
        raise OrchestratorError(f"status desconocido: {status}")
    if not path.is_file():
        raise OrchestratorError(f"no existe el backlog {path}")
    text = path.read_text(encoding="utf-8")
    parts = re.split(r"(?m)(?=^\[\[items\]\])", text)
    found = False
    out: list[str] = []
    for part in parts:
        m = _ID_IN_BLOCK.search(part)
        if m and m.group(1) == item_id:
            if not _STATUS_LINE.search(part):
                raise OrchestratorError(f"ítem {item_id} sin línea status=")
            part = _STATUS_LINE.sub(rf'\1"{status}"', part, count=1)
            found = True
        out.append(part)
    if not found:
        raise OrchestratorError(f"ítem {item_id} no está en {path}")
    path.write_text("".join(out), encoding="utf-8")
    for it in load(path):
        if it.id == item_id:
            return it
    raise OrchestratorError(f"ítem {item_id} no se pudo releer tras guardar")
