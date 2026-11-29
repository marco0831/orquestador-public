"""Snapshot inmutable de la evidencia de cada gate (Etapa 9 / 9.1c).

Al abrirse un gate se guarda UNA vez el texto de su evidencia en `<logs>/<tarea>/gate-<id>-<GATE>.evidence.txt` (fuera del worktree, junto a
los logs de la tarea) y su SHA-256 en `gate_evidence` (v7; los triggers impiden UPDATE y DELETE). `gate show` de un gate ya decidido lee ese
archivo y recalcula el hash: FALTA si el archivo no está, ALTERADO si el hash no coincide, SIN_SNAPSHOT si el gate es anterior a la v7.

Escritura en dos pasos con recuperación: (1) archivo (se escribe aparte y se publica con `os.link`, que no sobrescribe: nunca se ve un
archivo a medias bajo su nombre); (2) fila. Si el proceso cae entre los dos, la siguiente llamada NO reescribe el archivo: recalcula el hash
del que ya existe e inserta la fila.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

OK, ALTERADO, FALTA, SIN_SNAPSHOT = "OK", "ALTERADO", "FALTA", "SIN_SNAPSHOT"
NO_SNAPSHOT_TEXT = "sin snapshot (gate anterior a v7)"


def snapshot_path(logs_dir: Path | str, task_id: str, gate_id: int, gate: str) -> Path:
    if not task_id or Path(task_id).name != task_id or task_id in (".", ".."):
        raise ValueError(f"id de tarea no válido para una ruta de logs: {task_id!r}")
    return Path(logs_dir) / task_id / f"gate-{int(gate_id)}-{gate}.evidence.txt"


def _register(conn: sqlite3.Connection, gate_id: int, path: Path, sha: str, size: int) -> None:
    """Paso 2: la fila. Aparte para poder simular una caída entre el archivo y la fila."""
    conn.execute("INSERT INTO gate_evidence (gate_id, path, sha256, bytes, created_at) VALUES (?, ?, ?, ?, ?)",
                 (gate_id, str(path), sha, size, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    conn.commit()


def write_snapshot(conn: sqlite3.Connection, logs_dir: Path | str, task_id: str, gate_id: int, gate: str, text: str) -> dict:
    """Escribe el snapshot si falta y registra su hash. Idempotente y de una sola escritura: si ya hay fila no toca nada; si hay archivo sin
    fila (caída entre ambos pasos) registra el hash del archivo EXISTENTE sin reescribirlo. Devuelve {path, sha256, bytes, action}."""
    row = conn.execute("SELECT path, sha256, bytes FROM gate_evidence WHERE gate_id=?", (gate_id,)).fetchone()
    if row:
        return {"path": Path(row[0]), "sha256": row[1], "bytes": row[2], "action": "exists"}
    path = snapshot_path(logs_dir, task_id, gate_id, gate)
    path.parent.mkdir(parents=True, exist_ok=True)
    action = "completed"
    if not path.exists():
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        with open(tmp, "xb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)                  # no sobrescribe: si otro proceso lo creó antes, gana el primero
            action = "created"
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    data = path.read_bytes()                    # lo que de verdad quedó en disco
    sha = hashlib.sha256(data).hexdigest()
    _register(conn, gate_id, path, sha, len(data))
    return {"path": path, "sha256": sha, "bytes": len(data), "action": action}


def migration_cutoff(conn: sqlite3.Connection) -> datetime | None:
    """Momento (UTC) de la migración a v7. La base no lo registra: se toma del respaldo `<base>.v6.<AAAAMMDDThhmmss>.sqlite` que
    `init_db` deja en `<dir>/backup/` justo antes de migrar (la hora del nombre es LOCAL). Si hay varios, el más reciente. None si no hay."""
    main = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not main:
        return None
    db = Path(main)
    stamps = []
    for f in (db.parent / "backup").glob(f"{db.stem}.v6.*.sqlite"):
        try:
            stamps.append(datetime.strptime(f.name[len(db.stem) + 4:len(db.stem) + 19], "%Y%m%dT%H%M%S"))
        except ValueError:
            continue
    return max(stamps).astimezone(timezone.utc) if stamps else None          # naive = hora local


def decided_before_v7(conn: sqlite3.Connection, decided_at: str | None) -> bool | None:
    """True: el gate se decidió antes de la migración (no tenía por qué tener snapshot). False: se decidió después y no lo tiene (el
    snapshot falló). None: no se puede saber (no hay respaldo v6 junto a la base)."""
    cut = migration_cutoff(conn)
    if cut is None or not decided_at:
        return None
    return datetime.strptime(decided_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) <= cut


def read_snapshot(conn: sqlite3.Connection, gate_id: int) -> dict:
    """{status: OK|ALTERADO|FALTA|SIN_SNAPSHOT, path, expected, actual, text}. `text` solo con OK (un archivo alterado no se muestra como válido)."""
    row = conn.execute("SELECT path, sha256 FROM gate_evidence WHERE gate_id=?", (gate_id,)).fetchone()
    if row is None:
        return {"status": SIN_SNAPSHOT, "path": None, "expected": None, "actual": None, "text": None}
    path, expected = Path(row[0]), row[1]
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {"status": FALTA, "path": path, "expected": expected, "actual": None, "text": None}
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        return {"status": ALTERADO, "path": path, "expected": expected, "actual": actual, "text": None}
    return {"status": OK, "path": path, "expected": expected, "actual": actual, "text": data.decode("utf-8")}
