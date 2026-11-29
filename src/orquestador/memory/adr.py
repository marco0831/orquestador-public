"""ADR (Architecture Decision Records): numeración continua, estados, inmutabilidad del cuerpo.

Un ADR nunca se sobrescribe: se crea con modo exclusivo; el cuerpo lleva un SHA-256 en la cabecera y solo
`status`/`superseded_by` pueden cambiar. Reemplazar una decisión = un ADR nuevo que declara `supersedes`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..errors import OrchestratorError
from .sanitize import sanitize_line, sanitize_text

STATUSES = ("proposed", "accepted", "superseded", "rejected")
MAX_BODY_CHARS = 24_000
NAME = re.compile(r"^(\d{4})-([a-z0-9-]+)\.md$")


class AdrError(OrchestratorError):
    pass


@dataclass
class Adr:
    number: int
    title: str
    status: str
    date: str
    body: str
    supersedes: list[int] = field(default_factory=list)
    superseded_by: int | None = None
    evidence: list[str] = field(default_factory=list)
    body_sha256: str = ""
    path: Path | None = None


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _slug(title: str) -> str:
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:50].strip("-")
    return s or "decision"


def _sha(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def render(a: Adr) -> str:
    head = (f"number = {a.number}\ntitle = {_q(a.title)}\nstatus = {_q(a.status)}\ndate = {_q(a.date)}\n"
            f"supersedes = [{', '.join(str(n) for n in a.supersedes)}]\n"
            + (f"superseded_by = {a.superseded_by}\n" if a.superseded_by else "")
            + f"evidence = [{', '.join(_q(e) for e in a.evidence)}]\nbody_sha256 = {_q(a.body_sha256)}\n")
    return f"+++\n{head}+++\n{a.body}\n"


def parse(text: str, path: Path | None = None) -> Adr:
    if not text.startswith("+++\n"):
        raise AdrError("ADR sin cabecera")
    end = text.find("\n+++\n", 4)
    if end < 0:
        raise AdrError("ADR con cabecera sin cierre")
    m = tomllib.loads(text[4:end + 1])
    body = text[end + 5:].rstrip("\n")
    try:
        return Adr(number=int(m["number"]), title=m["title"], status=m["status"], date=m["date"], body=body,
                   supersedes=[int(x) for x in m.get("supersedes", [])],
                   superseded_by=int(m["superseded_by"]) if m.get("superseded_by") else None,
                   evidence=list(m.get("evidence", [])), body_sha256=m["body_sha256"], path=path)
    except KeyError as e:
        raise AdrError(f"falta {e} en la cabecera del ADR") from e


class AdrStore:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)

    def list(self) -> list[Adr]:
        if not self.dir.is_dir():
            return []
        out = []
        for p in sorted(self.dir.glob("*.md")):
            if NAME.match(p.name):
                out.append(parse(p.read_text(encoding="utf-8"), p))
        return sorted(out, key=lambda a: a.number)

    def get(self, number: int) -> Adr:
        for a in self.list():
            if a.number == number:
                return a
        raise AdrError(f"no existe el ADR {number:04d}")

    def next_number(self) -> int:
        nums = [a.number for a in self.list()]
        if nums != list(range(1, len(nums) + 1)):
            raise AdrError(f"numeración no continua: {nums}")
        return len(nums) + 1

    def create(self, title: str, body: str, *, status: str = "proposed", evidence: list[str] | None = None,
               supersedes: list[int] | None = None, date: str | None = None) -> Adr:
        if status not in ("proposed", "accepted"):
            raise AdrError("un ADR nuevo nace 'proposed' o 'accepted'")
        supersedes = list(supersedes or [])
        for n in supersedes:
            if self.get(n).status != "accepted":
                raise AdrError(f"solo se reemplaza un ADR aceptado (ADR {n:04d})")
        number = self.next_number()
        title = sanitize_line(title, 120)
        body, _ = sanitize_text(body, MAX_BODY_CHARS)
        body = body.rstrip("\n")       # parse() no conserva el salto final: el hash debe calcularse sobre lo que se volverá a leer
        a = Adr(number=number, title=title, status=status,
                date=date or datetime.now(timezone.utc).strftime("%Y-%m-%d"), body=body, supersedes=supersedes,
                evidence=list(evidence or []), body_sha256=_sha(body))
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{number:04d}-{_slug(title)}.md"
        with open(path, "x", encoding="utf-8", newline="\n") as f:     # exclusivo: nunca sobrescribe
            f.write(render(a))
        a.path = path
        for n in supersedes:
            self._rewrite_header(n, status="superseded", superseded_by=number)
        return a

    def accept(self, number: int) -> Adr:
        a = self.get(number)
        if a.status != "proposed":
            raise AdrError("solo se aceptan ADR 'proposed'")
        return self._rewrite_header(number, status="accepted")

    def reject(self, number: int) -> Adr:
        a = self.get(number)
        if a.status != "proposed":
            raise AdrError("solo se rechazan ADR 'proposed'")
        return self._rewrite_header(number, status="rejected")

    def _rewrite_header(self, number: int, **changes) -> Adr:
        if set(changes) - {"status", "superseded_by"}:
            raise AdrError("solo status y superseded_by pueden cambiar")
        a = self.get(number)
        if _sha(a.body) != a.body_sha256:
            raise AdrError(f"el cuerpo del ADR {number:04d} fue alterado")
        for k, v in changes.items():
            setattr(a, k, v)
        tmp = a.path.with_name(f".{a.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(render(a))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, a.path)
        finally:
            tmp.unlink(missing_ok=True)
        return a

    def verify(self) -> list[str]:
        """Problemas de integridad: cuerpo alterado, numeración no continua, reemplazos incoherentes."""
        problems = []
        adrs = self.list()
        nums = [a.number for a in adrs]
        if nums != list(range(1, len(nums) + 1)):
            problems.append(f"numeración no continua: {nums}")
        by_n = {a.number: a for a in adrs}
        for a in adrs:
            if _sha(a.body) != a.body_sha256:
                problems.append(f"ADR {a.number:04d}: cuerpo alterado")
            for n in a.supersedes:
                old = by_n.get(n)
                if old is None or old.status != "superseded" or old.superseded_by != a.number:
                    problems.append(f"ADR {a.number:04d} reemplaza a {n:04d} pero este no lo refleja")
            if a.status == "superseded" and a.superseded_by not in by_n:
                problems.append(f"ADR {a.number:04d} 'superseded' sin reemplazo válido")
        return problems
