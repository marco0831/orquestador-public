"""Migración sin pérdida de data\\ y logs\\ a la nueva ubicación (backup de SQLite + verificación)."""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .errors import OrchestratorError


class MigrationError(OrchestratorError):
    pass


@dataclass
class DbReport:
    name: str
    integrity: str
    tables: dict[str, int]
    digest: str
    log_paths_rewritten: int = 0


@dataclass
class MigrationReport:
    nothing_to_do: bool = False
    dbs: list[DbReport] = field(default_factory=list)
    log_files: int = 0
    log_bytes: int = 0
    renamed: list[str] = field(default_factory=list)


def table_counts_and_digest(conn: sqlite3.Connection) -> tuple[dict[str, int], str]:
    """Conteo por tabla y digest SHA-256 del esquema y de todas las filas (orden estable)."""
    h = hashlib.sha256()
    counts: dict[str, int] = {}
    for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name").fetchall():
        h.update(f"{name}|{sql}".encode())
        n = 0
        try:
            cur = conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')
        except sqlite3.OperationalError:  # WITHOUT ROWID
            cur = conn.execute(f'SELECT * FROM "{name}" ORDER BY 1')
        for row in cur:
            h.update(repr(row).encode("utf-8", "replace"))
            n += 1
        counts[name] = n
    return counts, h.hexdigest()


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup_db(src: Path, dst: Path) -> DbReport:
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
        d.commit()
        c1, dg1 = table_counts_and_digest(s)
        c2, dg2 = table_counts_and_digest(d)
        integ = d.execute("PRAGMA integrity_check").fetchone()[0]
        if integ != "ok":
            raise MigrationError(f"{dst.name}: integrity_check = {integ}")
        if c1 != c2 or dg1 != dg2:
            raise MigrationError(f"{dst.name}: conteos o digest distintos tras el backup")
        return DbReport(dst.name, integ, c2, dg2)
    finally:
        s.close()
        d.close()


def _copy_logs(src: Path, dst: Path) -> tuple[int, int]:
    shutil.copytree(src, dst)
    n = size = 0
    for p in src.rglob("*"):
        if p.is_file():
            q = dst / p.relative_to(src)
            if not q.is_file() or p.stat().st_size != q.stat().st_size or _sha256_file(p) != _sha256_file(q):
                raise MigrationError(f"copia de log distinta: {p}")
            n += 1
            size += p.stat().st_size
    return n, size


def migrate(src_root: Path, dest_home: Path) -> MigrationReport:
    """Mueve src_root/data y src_root/logs a dest_home. NO borra: el origen queda como *.migrated.

    Orden seguro: (1) se renombra el origen (si un proceso tiene archivos abiertos, falla sin cambiar
    nada); (2) se copia y verifica desde el nombre nuevo; (3) si algo falla, se limpia el destino y se
    restaura el nombre original.
    """
    src_data, src_logs = src_root / "data", src_root / "logs"
    dst_data, dst_logs = dest_home / "data", dest_home / "logs"
    report = MigrationReport()
    if not src_data.exists() and not src_logs.exists():
        report.nothing_to_do = True
        return report
    for d in (dst_data, dst_logs):
        if d.exists() and any(d.iterdir()):
            raise MigrationError(f"El destino ya tiene contenido: {d}")
    renames: list[tuple[Path, Path]] = []
    for d in (src_data, src_logs):
        if d.exists():
            target = d.with_name(d.name + ".migrated")
            if target.exists():
                raise MigrationError(f"Ya existe {target}; no se renombra el origen")
            renames.append((d, target))
    done: list[tuple[Path, Path]] = []
    try:
        for d, target in renames:
            try:
                os.rename(d, target)
            except OSError as e:
                raise MigrationError(f"No se pudo renombrar {d} (¿hay un proceso con archivos "
                                     f"abiertos?): {e}") from e
            done.append((d, target))
        mig_data, mig_logs = src_data.with_name("data.migrated"), src_logs.with_name("logs.migrated")
        dst_data.mkdir(parents=True, exist_ok=True)
        if mig_data.exists():
            for db in sorted(mig_data.glob("*.sqlite")):
                report.dbs.append(_backup_db(db, dst_data / db.name))
        if mig_logs.exists():
            if dst_logs.exists():
                dst_logs.rmdir()
            report.log_files, report.log_bytes = _copy_logs(mig_logs, dst_logs)
        dom = dst_data / "domain.sqlite"
        if dom.exists():  # las rutas de logs guardadas apuntaban al origen
            conn = sqlite3.connect(dom)
            try:
                old, new = str(src_logs), str(dst_logs)
                cur = conn.execute("UPDATE runs SET log_path = ? || substr(log_path, ?) "
                                   "WHERE log_path LIKE ? || '%'", (new, len(old) + 1, old))
                conn.commit()
                for r in report.dbs:
                    if r.name == "domain.sqlite":
                        r.log_paths_rewritten = cur.rowcount
                missing = [p for (p,) in conn.execute("SELECT log_path FROM runs WHERE log_path IS NOT NULL")
                           if not Path(p).exists()]
                if missing:
                    raise MigrationError(f"{len(missing)} log_path no existen tras reescribir")
            finally:
                conn.close()
    except Exception:
        shutil.rmtree(dst_data, ignore_errors=True)
        shutil.rmtree(dst_logs, ignore_errors=True)
        for d, target in reversed(done):
            os.rename(target, d)
        raise
    report.renamed = [str(t) for _, t in done]
    return report
