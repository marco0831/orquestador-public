"""Servicio de retiro de worktrees (Etapa 9 / 9.2): `orq wt retire <ID> [--save-patch]`.

Garantías (cada una tiene prueba):
- solo tareas en done|failed|cancelled, sin runs en curso, con rama orq/* y un worktree bajo `worktrees_root` de repos.toml;
- worktree limpio: se retira con `RepoManager.remove_worktree` (junction primero, sin --force, `branch -d`);
- worktree sucio SIN --save-patch: se niega y lista los cambios (no toca nada);
- con --save-patch: guarda `git diff --binary HEAD` y los archivos sin seguimiento (tope 50 MB) en `logs/<tarea>/retire-<ts>.zip` con su sha256,
  VERIFICA en un sandbox que el patch se reaplica y reproduce el worktree, y solo entonces descarta (`restore` acotado + borrado de los
  archivos ya archivados) y retira;
- canario de `node_modules` del checkout principal antes y después: si cambia, se aborta y se avisa;
- los ARCHIVOS IGNORADOS (test-results, .angular/cache, node_modules...) NO entran en el patch: se declara en la salida y en `retire.jsonl`;
- nunca `--force`. `restore` y el sandbox solo se alcanzan por `GitGuard.retire_session()` (que solo pide este módulo).
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import shutil
import stat
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .db import tasks as T
from .errors import OrchestratorError
from .git.guard import _norm, _within, is_orq_branch
from .git.repo_manager import RepoManager, Worktree

MAX_UNTRACKED_BYTES = 50 * 1024 * 1024
TERMINAL = ("done", "failed", "cancelled")
BATCH = 50
LIST_LIMIT = 40


class RetireError(OrchestratorError):
    pass


@dataclass(frozen=True)
class Entry:
    x: str
    y: str
    path: str

    @property
    def code(self) -> str:
        return self.x + self.y


@dataclass
class RetirePlan:
    task_id: str
    repo_short: str
    branch: str
    path: Path
    head: str
    status_raw: bytes
    tracked: list[Entry] = field(default_factory=list)
    untracked: list[tuple[str, int]] = field(default_factory=list)       # (ruta, bytes)
    ignored: list[str] = field(default_factory=list)
    save_patch: bool = False

    @property
    def dirty(self) -> bool:
        return bool(self.tracked or self.untracked)


# ---- utilidades --------------------------------------------------------------------------
def parse_status(raw: bytes) -> list[Entry]:
    """`status --porcelain -z`. Estados no soportados (renombrado, copia, conflicto, cambio de tipo) lanzan RetireError listándolos."""
    toks = raw.split(b"\0")
    out: list[Entry] = []
    bad: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if not t:
            continue
        try:
            s = t.decode("utf-8")
        except UnicodeDecodeError:
            bad.append(f"nombre no UTF-8: {t!r}")
            continue
        x, y, path = s[0], s[1], s[3:]
        if x in "RC":
            i += 1                                           # el nombre original viene en el token siguiente
        code = x + y
        if x in "RCUT" or y in "RCUT" or code in ("DD", "AA") or any(c not in " MAD?!" for c in code) or (code == "??" and not path):
            bad.append(f"{code} {path}")
        else:
            out.append(Entry(x, y, path))
    if bad:
        raise RetireError("hay cambios en estados que el retiro no maneja (resuélvelos a mano y reintenta):\n  " + "\n  ".join(bad[:LIST_LIMIT]))
    return out


def canary(repo_path: Path) -> dict:
    """Huella barata del `node_modules` del checkout principal (el que enlaza la junction del worktree)."""
    nm = Path(repo_path) / "node_modules"
    pj = nm / "@angular" / "core" / "package.json"
    return {"entries": len(os.listdir(nm)) if nm.is_dir() else None, "junction": os.path.isjunction(nm),
            "angular_core_package_json_bytes": pj.stat().st_size if pj.exists() else None}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _norm_text(b: bytes) -> bytes:
    """Para comparar el reaplicado: con core.autocrlf=true Git reescribe los fines de línea de los archivos de texto; un binario se compara exacto."""
    return b if b"\0" in b else b.replace(b"\r\n", b"\n")


def _rmtree(p: Path) -> None:
    def onerr(func, path, exc):                              # los objetos de .git son de solo lectura en Windows
        os.chmod(path, stat.S_IWRITE)
        func(path)
    shutil.rmtree(p, onerror=onerr)


def _fmt_size(n: int) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n} B"


def _more(items: list[str]) -> list[str]:
    return items[:LIST_LIMIT] + ([f"... y {len(items) - LIST_LIMIT} más"] if len(items) > LIST_LIMIT else [])


class RetireService:
    def __init__(self, rm: RepoManager, conn, logs_dir: Path | str, *, max_untracked_bytes: int = MAX_UNTRACKED_BYTES) -> None:
        self.rm = rm
        self.conn = conn
        self.logs_dir = Path(logs_dir)
        self.max_untracked = max_untracked_bytes
        self.git = rm.guard.retire_session()

    # ---- 1. plan (SOLO LECTURA) ---------------------------------------------------------
    def plan(self, task_id: str, *, save_patch: bool = False) -> RetirePlan:
        meta = T.get_meta(self.conn, task_id)
        if meta is None:
            raise RetireError(f"no existe la tarea {task_id}")
        if meta.status not in TERMINAL:
            raise RetireError(f"la tarea {task_id} está en {meta.status}: solo se retiran tareas en {', '.join(TERMINAL)}")
        if self.conn.execute("SELECT COUNT(*) FROM runs WHERE task_id=? AND status='running'", (task_id,)).fetchone()[0]:
            raise RetireError(f"la tarea {task_id} tiene runs en curso")
        if not meta.worktree_path or not meta.branch:
            raise RetireError(f"la tarea {task_id} no tiene worktree registrado")
        if not is_orq_branch(meta.branch):
            raise RetireError(f"la rama {meta.branch!r} no es orq/*: no se retira")
        path = Path(meta.worktree_path)
        root = Path(self.rm.cfg.workspace.worktrees_root)                       # de repos.toml, no de microfronts\
        n = _norm(path)
        if not _within(n, _norm(root)) or n == _norm(root):
            raise RetireError(f"{path} no cuelga de worktrees_root ({root}): no se retira")
        if not path.is_dir():
            raise RetireError(f"el worktree {path} ya no existe")
        if os.path.islink(path) or os.path.isjunction(path):
            raise RetireError(f"{path} es un enlace: no se retira")
        self.rm.repo(meta.repo_short)                                           # repo autorizado
        g = self.rm.guard
        cur = g.out(["rev-parse", "--abbrev-ref", "HEAD"], path).strip()
        if cur != meta.branch:
            raise RetireError(f"el worktree está en {cur!r}, no en la rama de la tarea {meta.branch!r}")
        head = g.out(["rev-parse", "HEAD"], path).strip()
        raw = g.run_bytes(["status", "--porcelain", "-z", "--untracked-files=all"], path)
        if raw.returncode != 0:
            raise RetireError(f"git status falló: {raw.stderr.decode('utf-8', 'replace').strip()}")
        entries = parse_status(raw.stdout)
        ign = g.run_bytes(["status", "--porcelain", "-z", "--untracked-files=normal", "--ignored"], path)
        ignored = [t[3:].decode("utf-8", "replace") for t in ign.stdout.split(b"\0") if t.startswith(b"!!")] if ign.returncode == 0 else []
        p = RetirePlan(task_id, meta.repo_short, meta.branch, path, head, raw.stdout, ignored=ignored, save_patch=save_patch)
        p.tracked = [e for e in entries if e.code != "??"]
        for e in entries:
            if e.code == "??":
                f = path / e.path
                if os.path.islink(f) or os.path.isjunction(f) or not f.is_file():
                    raise RetireError(f"archivo sin seguimiento no soportado (enlace o no regular): {e.path}")
                p.untracked.append((e.path, f.stat().st_size))
        if p.dirty and not save_patch:
            lines = [f"  {e.code} {e.path}" for e in p.tracked] + [f"  ?? {u} ({_fmt_size(s)})" for u, s in p.untracked]
            raise RetireError(f"el worktree de {task_id} tiene {len(lines)} cambios sin confirmar; no se retira. Repite con --save-patch para "
                              "guardarlos (patch + archivos sin seguimiento) y descartarlos:\n" + "\n".join(_more(lines)))
        total = sum(s for _, s in p.untracked)
        if p.dirty and total > self.max_untracked:
            big = sorted(p.untracked, key=lambda t: -t[1])
            raise RetireError(f"los archivos sin seguimiento suman {_fmt_size(total)} (tope {_fmt_size(self.max_untracked)}); no se guardan ni se "
                              "descartan:\n" + "\n".join(_more([f"  {u}  {_fmt_size(s)}" for u, s in big])))
        return p

    # ---- 2. ejecución ----------------------------------------------------------------------
    def execute(self, p: RetirePlan) -> dict:
        g = self.rm.guard
        repo = self.rm.repo(p.repo_short)
        wt = Worktree(p.repo_short, p.path, p.branch, p.head)
        again = g.run_bytes(["status", "--porcelain", "-z", "--untracked-files=all"], p.path).stdout
        if again != p.status_raw or g.out(["rev-parse", "HEAD"], p.path).strip() != p.head:
            raise RetireError("el worktree cambió desde que se planeó el retiro: se aborta, vuelve a planear")
        log = {"ts": _now(), "user": getpass.getuser(), "task": p.task_id, "repo": p.repo_short, "branch": p.branch, "head": p.head,
               "worktree": str(p.path), "save_patch": p.save_patch,
               "dirty": [f"{e.code} {e.path}" for e in p.tracked] + [f"?? {u}" for u, _ in p.untracked],
               "ignored_excluded": {"declared": "los archivos IGNORADOS no entran en el patch",
                                    "count": len(p.ignored), "entries": p.ignored[:100]}}
        before = canary(repo.path)
        log["canary_before"] = before
        log["eol_normalized"] = []                                               # rutas verificadas normalizando CRLF/LF (ver _verify)
        try:
            log["junction_removed"] = self.rm.unlink_node_modules(wt)           # SIEMPRE antes de tocar nada más
            self._assert_canary(repo.path, before, "tras quitar la junction")
            if p.dirty:
                log["archive"] = self._save_and_verify(p)
                log["verified"] = True
                log["eol_normalized"] = log["archive"]["eol_normalized"]
                log["discarded"] = self._discard(p)
            res = self.rm.remove_worktree(wt)
            log.update(branch_deleted=res["branch_deleted"])
            self._assert_canary(repo.path, before, "tras retirar el worktree")
            log["canary_after"] = canary(repo.path)
            log["result"] = "ok"
            return log
        except BaseException as e:
            log["result"] = "error"
            log["error"] = f"{type(e).__name__}: {e}"
            log["canary_after"] = canary(repo.path)
            raise
        finally:
            self._journal(p.task_id, log)

    def retire(self, task_id: str, *, save_patch: bool = False) -> dict:
        return self.execute(self.plan(task_id, save_patch=save_patch))

    def save_patch_only(self, task_id: str) -> dict | None:
        """Guarda y VERIFICA el diff sucio como evidencia, SIN descartar ni retirar nada. None si el worktree está limpio.
        Exige tarea en estado terminal (llamar después de marcar `cancelled`)."""
        p = self.plan(task_id, save_patch=True)
        if not p.dirty:
            return None
        log = {"ts": _now(), "user": getpass.getuser(), "task": task_id, "repo": p.repo_short, "branch": p.branch, "head": p.head,
               "worktree": str(p.path), "save_patch": True, "patch_only": True,
               "dirty": [f"{e.code} {e.path}" for e in p.tracked] + [f"?? {u}" for u, _ in p.untracked]}
        try:
            log["archive"] = self._save_and_verify(p)
            log["verified"] = True
            log["result"] = "ok"
            return log["archive"]
        except BaseException as e:
            log["result"] = "error"
            log["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            self._journal(task_id, log)

    @staticmethod
    def _assert_canary(repo_path: Path, before: dict, when: str) -> None:
        after = canary(repo_path)
        if after != before:
            raise RetireError(f"¡EL CANARIO DE node_modules CAMBIÓ {when}! antes {before} / después {after}. Se aborta: revisa el checkout principal.")

    # ---- archivo + verificación ----------------------------------------------------------
    def _save_and_verify(self, p: RetirePlan) -> dict:
        g, git = self.rm.guard, self.git
        r = git.run_bytes(["diff", "--binary", "HEAD"], p.path)
        if r.returncode != 0:
            raise RetireError(f"git diff --binary falló: {r.stderr.decode('utf-8', 'replace').strip()}")
        patch = r.stdout
        untracked = []
        for rel, _ in p.untracked:
            data = (p.path / rel).read_bytes()
            untracked.append({"path": rel, "bytes": len(data), "sha256": _sha(data)})
        manifest = {"task": p.task_id, "branch": p.branch, "head": p.head, "created": _now(), "patch_bytes": len(patch), "patch_sha256": _sha(patch),
                    "tracked": [{"state": e.code, "path": e.path} for e in p.tracked], "untracked": untracked,
                    "ignored_not_included": p.ignored}
        d = self.logs_dir / p.task_id
        d.mkdir(parents=True, exist_ok=True)
        zpath = d / f"retire-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.zip"
        tmp = zpath.with_name(zpath.name + f".tmp-{os.getpid()}")
        try:
            with zipfile.ZipFile(tmp, "x", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("tracked.patch", patch)
                for u in untracked:
                    zf.writestr(f"untracked/{u['path']}", (p.path / u["path"]).read_bytes())
                zf.writestr("manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False))
            os.link(tmp, zpath)                                                   # nunca sobrescribe
        except FileExistsError:
            raise RetireError(f"ya existe {zpath}: reintenta en un segundo") from None
        finally:
            tmp.unlink(missing_ok=True)
        digest = _sha(zpath.read_bytes())
        Path(str(zpath) + ".sha256").write_text(f"{digest}  {zpath.name}\n", encoding="utf-8")
        eol = self._verify(p, zpath, patch, manifest)
        return {"eol_normalized": eol, "path": str(zpath), "sha256": digest, "bytes": zpath.stat().st_size, "patch_bytes": len(patch), "untracked_files": len(untracked)}

    def _verify(self, p: RetirePlan, zpath: Path, patch: bytes, manifest: dict) -> list[str]:
        """Antes de descartar nada: (1) el zip se lee y coincide con el manifiesto y con el worktree; (2) el patch se reaplica en un sandbox
        sobre la base de HEAD y reproduce los archivos del worktree."""
        with zipfile.ZipFile(zpath) as zf:
            if zf.testzip() is not None:
                raise RetireError("el archivo guardado no pasa testzip: no se descarta nada")
            if _sha(zf.read("tracked.patch")) != manifest["patch_sha256"]:
                raise RetireError("el patch guardado no coincide con su hash: no se descarta nada")
            for u in manifest["untracked"]:
                data = zf.read(f"untracked/{u['path']}")
                if _sha(data) != u["sha256"] or _sha((p.path / u["path"]).read_bytes()) != u["sha256"]:
                    raise RetireError(f"el archivo guardado {u['path']} no coincide con el del worktree: no se descarta nada")
        eol_normalized: list[str] = []
        sroot = self.rm.guard.p.sandbox_root
        if sroot is None:
            raise RetireError("no hay sandbox configurado: no se puede verificar el patch, no se descarta nada")
        sb = Path(sroot) / f"{p.task_id}-{uuid.uuid4().hex[:8]}"
        sb.mkdir(parents=True)
        try:
            r = self.git.run(["init", "-q"], sb)
            if r.returncode != 0:
                raise RetireError(f"sandbox: git init falló: {r.stderr.strip()}")
            for e in p.tracked:
                if e.x == "A":
                    continue                                                       # nuevo en el índice: no existe en HEAD
                b = self.git.run_bytes(["show", f"HEAD:{e.path}"], p.path)
                if b.returncode != 0:
                    raise RetireError(f"no se pudo leer la base HEAD:{e.path}: no se descarta nada")
                (sb / e.path).parent.mkdir(parents=True, exist_ok=True)
                (sb / e.path).write_bytes(b.stdout)
            pf = sb / "tracked.patch"
            pf.write_bytes(patch)
            if patch.strip():
                r = self.git.apply_in_sandbox(pf, sb)
                if r.returncode != 0:
                    raise RetireError(f"el patch NO se reaplica en el sandbox ({r.stderr.strip()}): no se descarta nada")
            for e in p.tracked:
                w, s = p.path / e.path, sb / e.path
                if w.exists() != s.exists():
                    raise RetireError(f"el reaplicado no reproduce {e.path} (existencia): no se descarta nada")
                if w.exists():
                    wb, sb_bytes = w.read_bytes(), s.read_bytes()
                    if wb != sb_bytes:                                            # no idéntico byte a byte: solo vale si es texto y difiere en CRLF/LF
                        if _norm_text(wb) != _norm_text(sb_bytes):
                            raise RetireError(f"el reaplicado no reproduce {e.path} (contenido): no se descarta nada")
                        eol_normalized.append(e.path)                            # se verificó NORMALIZANDO CRLF/LF: queda registrado
        finally:
            _rmtree(sb)
        return eol_normalized

    # ---- descartar ---------------------------------------------------------------------------
    def _discard(self, p: RetirePlan) -> dict:
        git = self.git
        restore = [e.path for e in p.tracked if e.x != "A"]
        added = [e.path for e in p.tracked if e.x == "A"]
        for i in range(0, len(restore), BATCH):
            r = git.run(["restore", "--source=HEAD", "--staged", "--worktree", "--", *restore[i:i + BATCH]], p.path)
            if r.returncode != 0:
                raise RetireError(f"git restore falló ({r.stderr.strip()}); el archivo guardado está intacto")
        for i in range(0, len(added), BATCH):
            r = git.run(["restore", "--staged", "--", *added[i:i + BATCH]], p.path)
            if r.returncode != 0:
                raise RetireError(f"git restore --staged falló ({r.stderr.strip()}); el archivo guardado está intacto")
        deleted = 0
        top = _norm(p.path)
        for rel in [u for u, _ in p.untracked] + added:
            f = p.path / rel
            if not os.path.lexists(f):
                continue
            if os.path.islink(f) or os.path.isjunction(f) or not _within(_norm(f), top):
                raise RetireError(f"no se borra {rel}: es un enlace o sale del worktree")
            os.unlink(f)
            deleted += 1
        left = self.rm.guard.run_bytes(["status", "--porcelain", "-z", "--untracked-files=all"], p.path).stdout
        if left.strip(b"\0"):
            raise RetireError("tras descartar quedaron cambios: " + left.decode("utf-8", "replace").replace("\0", " | "))
        return {"restored": len(restore) + len(added), "untracked_deleted": deleted}

    # ---- bitácora ----------------------------------------------------------------------------
    def _journal(self, task_id: str, log: dict) -> None:
        d = self.logs_dir / task_id
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "retire.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(log, ensure_ascii=False) + "\n")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
