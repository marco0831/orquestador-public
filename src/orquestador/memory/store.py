"""Almacén de memoria local `.orchestrator/` (por repo). Solo el orquestador escribe aquí.

Los agentes no leen ni escriben estos archivos (alcance ./** y ruta protegida): el orquestador selecciona lo
relevante y lo inyecta en el prompt como DATO NO CONFIABLE (ver retrieval.py).
"""
from __future__ import annotations

import json
import os
import re
import time
import tomllib
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..errors import OrchestratorError
from .sanitize import sanitize_line, sanitize_text, sensitive_env_values

MEM_DIR = ".orchestrator"
KINDS = ("task_summary", "convention", "note")
STATUSES = ("active", "proposed")
SOURCES = ("orchestrator", "agent")
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_ENTRY_CHARS = 4096
MAX_TITLE_CHARS = 120
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_FILES = 50


class MemoryStoreError(OrchestratorError):
    pass


@dataclass
class Entry:
    id: str
    kind: str
    title: str
    status: str
    source: str
    created_at: str
    task_id: str = ""
    agent: str = ""
    run_id: str = ""
    files: list[str] = field(default_factory=list)
    body: str = ""
    path: Path | None = None


def _toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def render(e: Entry) -> str:
    files = "[" + ", ".join(_toml_str(f) for f in e.files) + "]"
    head = (f"id = {_toml_str(e.id)}\nkind = {_toml_str(e.kind)}\ntitle = {_toml_str(e.title)}\n"
            f"status = {_toml_str(e.status)}\nsource = {_toml_str(e.source)}\n"
            f"created_at = {_toml_str(e.created_at)}\ntask_id = {_toml_str(e.task_id)}\n"
            f"agent = {_toml_str(e.agent)}\nrun_id = {_toml_str(e.run_id)}\nfiles = {files}\n")
    return f"+++\n{head}+++\n{e.body}\n"


def parse(text: str, path: Path | None = None) -> Entry:
    if not text.startswith("+++\n"):
        raise MemoryStoreError("entrada sin cabecera")
    end = text.find("\n+++\n", 4)
    if end < 0:
        raise MemoryStoreError("cabecera sin cierre")
    meta = tomllib.loads(text[4:end + 1])
    body = text[end + 5:].rstrip("\n")
    for k in ("id", "kind", "title", "status", "source", "created_at"):
        if k not in meta:
            raise MemoryStoreError(f"falta {k} en la cabecera")
    if meta["kind"] not in KINDS or meta["status"] not in STATUSES or meta["source"] not in SOURCES:
        raise MemoryStoreError("valores de cabecera no válidos")
    return Entry(id=meta["id"], kind=meta["kind"], title=meta["title"], status=meta["status"],
                 source=meta["source"], created_at=meta["created_at"], task_id=meta.get("task_id", ""),
                 agent=meta.get("agent", ""), run_id=meta.get("run_id", ""),
                 files=list(meta.get("files", [])), body=body, path=path)


def _is_link(p: Path) -> bool:
    return p.is_symlink() or os.path.isjunction(p)


def clean_rel_path(f: str) -> str:
    """Ruta relativa tipo posix para la lista de archivos del plan: sin '..', sin absolutas ni unidades."""
    f = f.replace("\\", "/").strip()
    while f.startswith("./"):
        f = f[2:]
    if not f or f.startswith("/") or re.match(r"^[A-Za-z]:", f) or any(p in ("..", "") for p in f.split("/")):
        raise MemoryStoreError(f"ruta de archivo no válida en la memoria: {f!r}")
    if len(f) > 260:
        raise MemoryStoreError("ruta demasiado larga")
    return f


class MemoryStore:
    def __init__(self, repo_path: Path, *, max_entry_chars: int = MAX_ENTRY_CHARS,
                 max_total_bytes: int = MAX_TOTAL_BYTES, env: dict[str, str] | None = None) -> None:
        self.repo = Path(repo_path)
        self.root = self.repo / MEM_DIR
        self.max_entry_chars = max_entry_chars
        self.max_total_bytes = max_total_bytes
        self._secrets = sensitive_env_values(env)

    # ---- rutas ---------------------------------------------------------------------------
    def _check_root(self) -> None:
        if _is_link(self.root):
            raise MemoryStoreError(f"{self.root} es un enlace; se rechaza")
        if not self.root.is_dir():
            raise MemoryStoreError(f"{self.root} no existe (¿falta `memory init`?)")

    def _safe(self, *parts: str) -> Path:
        self._check_root()
        cur = self.root
        for part in parts:
            if not SAFE_NAME.match(part) or part.endswith((".", " ")) or part.lower().split(".")[0] in RESERVED:
                raise MemoryStoreError(f"nombre no permitido: {part!r}")
            cur = cur / part
            if os.path.lexists(cur) and _is_link(cur):
                raise MemoryStoreError(f"{cur} es un enlace; se rechaza")
        real, root = os.path.normcase(os.path.realpath(cur)), os.path.normcase(os.path.realpath(self.root))
        if not real.startswith(root + os.sep):
            raise MemoryStoreError("la ruta sale de .orchestrator\\")
        return cur

    def init(self) -> None:
        """Crea .orchestrator\\{memory,adr}. La exclusión de Git la gestiona RepoManager.ensure_excluded."""
        if os.path.lexists(self.root) and _is_link(self.root):
            raise MemoryStoreError(f"{self.root} es un enlace; se rechaza")
        for sub in ("memory", "adr"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    # ---- bloqueo y escritura atómica -----------------------------------------------------
    @contextmanager
    def _lock(self, timeout: float = 5.0):
        self._check_root()
        lock = self.root / ".lock"
        deadline = time.monotonic() + timeout
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 60:      # bloqueo huérfano
                        lock.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise MemoryStoreError("no se obtuvo el bloqueo de la memoria") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    # ---- API -----------------------------------------------------------------------------
    def write_entry(self, kind: str, title: str, body: str, *, task_id: str = "", agent: str = "",
                    run_id: str = "", files: list[str] | None = None, source: str = "orchestrator",
                    status: str = "active") -> Entry:
        if kind not in KINDS or source not in SOURCES or status not in STATUSES:
            raise MemoryStoreError("kind, source o status no válidos")
        if kind == "convention" and source == "agent":
            status = "proposed"                       # una convención de un agente nunca nace activa
        for label, v in (("task_id", task_id), ("agent", agent), ("run_id", run_id)):
            if v and not SAFE_NAME.match(v):
                raise MemoryStoreError(f"{label} no válido: {v!r}")
        files = [clean_rel_path(f) for f in (files or [])][:MAX_FILES]
        title = sanitize_line(title, MAX_TITLE_CHARS, self._secrets)
        body, _ = sanitize_text(body, self.max_entry_chars, self._secrets)
        eid = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        e = Entry(id=eid, kind=kind, title=title, status=status, source=source,
                  created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), task_id=task_id,
                  agent=agent, run_id=run_id, files=files, body=body)
        with self._lock():
            path = self._safe("memory", f"{eid}.md")
            if path.exists():
                raise MemoryStoreError("la entrada ya existe")
            self._atomic_write(path, render(e))
            e.path = path
            self._enforce_total()
        return e

    def write_task_summary(self, task_id: str, *, summary: str, files_changed: list[str],
                           results: dict[str, str], decisions: list[str], pitfalls: list[str],
                           agent: str = "", run_id: str = "") -> Entry:
        """Resumen estructurado: cada campo es un dato acotado, no texto libre sin validar."""
        def items(xs: list[str], n: int) -> str:
            return "\n".join(f"- {sanitize_text(x, 300, self._secrets)[0]}" for x in list(xs)[:n]) or "- (ninguno)"
        body = (f"Resumen: {sanitize_text(summary, 600, self._secrets)[0]}\n\n"
                f"Archivos cambiados:\n{items(files_changed, 20)}\n\n"
                "Resultados:\n" + "\n".join(f"- {sanitize_text(k, 40, self._secrets)[0]}: "
                                            f"{sanitize_text(v, 80, self._secrets)[0]}"
                                            for k, v in list(results.items())[:10]) +
                f"\n\nDecisiones:\n{items(decisions, 10)}\n\nTrampas encontradas:\n{items(pitfalls, 10)}")
        return self.write_entry("task_summary", f"Tarea {task_id}", body, task_id=task_id, agent=agent,
                                run_id=run_id, files=files_changed)

    def propose_convention(self, title: str, text: str, *, task_id: str = "", agent: str = "",
                           run_id: str = "", files: list[str] | None = None) -> Entry:
        return self.write_entry("convention", title, text, task_id=task_id, agent=agent, run_id=run_id,
                                files=files, source="agent")

    def list_entries(self, kind: str | None = None, status: str | None = None) -> list[Entry]:
        d = self.root / "memory"
        if not d.is_dir():
            return []
        out = []
        for p in sorted(d.glob("*.md")):
            try:
                e = parse(p.read_text(encoding="utf-8"), p)
            except (OSError, MemoryStoreError, tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue                                   # entrada corrupta: se ignora, no se inyecta
            if (kind is None or e.kind == kind) and (status is None or e.status == status):
                out.append(e)
        return out

    def get(self, entry_id: str) -> Entry:
        path = self._safe("memory", f"{entry_id}.md")
        if not path.exists():
            raise MemoryStoreError(f"no existe la entrada {entry_id}")
        return parse(path.read_text(encoding="utf-8"), path)

    def approve(self, entry_id: str) -> Entry:
        """proposed -> active. El llamador (CLI) exige consola real."""
        with self._lock():
            e = self.get(entry_id)
            if e.status != "proposed":
                raise MemoryStoreError("solo se aprueban entradas 'proposed'")
            e.status = "active"
            self._atomic_write(e.path, render(e))
        return e

    def total_bytes(self) -> int:
        d = self.root / "memory"
        return sum(p.stat().st_size for p in d.glob("*.md")) if d.is_dir() else 0

    def _enforce_total(self) -> None:
        if self.total_bytes() <= self.max_total_bytes:
            return
        for e in sorted(self.list_entries("task_summary"), key=lambda x: x.created_at):
            e.path.unlink(missing_ok=True)                 # solo se purgan resúmenes antiguos
            if self.total_bytes() <= self.max_total_bytes:
                return
        raise MemoryStoreError("la memoria excede el tope aun sin resúmenes que purgar")
