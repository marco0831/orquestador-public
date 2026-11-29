"""Etapa 9 / 9.2: prueba REAL de `wt retire` con un worktree desechable de un repo real (por defecto staffpanel) y una base TEMPORAL.

Crea el worktree con `RepoManager.create_worktree(do_fetch=False)` (sin red), lo ensucia (tracked con CRLF, sin seguimiento texto y binario,
ignorados), comprueba que `retire` sin --save-patch se niega, y luego lo retira con --save-patch. Muestra el canario de node_modules del
checkout principal, `git worktree list`, ramas orq/*, `status` del checkout principal y la bitácora. NO toca la base real (usa --home), no
usa la red, no publica nada. Uso: python scripts/etapa9_retire_real.py --home <directorio temporal vacío> [--repo staffpanel]
"""
import argparse
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador import paths  # noqa: E402
from orquestador.config.repos import load_repos  # noqa: E402
from orquestador.db import tasks as T  # noqa: E402
from orquestador.db.domain import init_db  # noqa: E402
from orquestador.git.repo_manager import RepoManager  # noqa: E402
from orquestador.wt_retire import RetireError, RetireService, canary  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--home", required=True)
ap.add_argument("--repo", default="staffpanel")
a = ap.parse_args()
home = Path(a.home).resolve()
if home == paths.home().resolve() or paths.home().resolve() in home.parents:
    sys.exit("--home no puede ser el home real del orquestador")
home.mkdir(parents=True, exist_ok=True)

cfg = load_repos(ROOT / "config" / "repos.toml")
rm = RepoManager(cfg, sandbox_root=home / "tmp" / "retire")
repo = rm.repo(a.repo)
wroot = Path(cfg.workspace.worktrees_root)
g = rm.guard
conn = init_db(home / "data" / "domain.sqlite")
logs = home / "logs"


def snap(tag):
    s = dict(canary=canary(repo.path), main_status=g.out(["status", "--porcelain"], repo.path),
             main_branch=g.out(["branch", "--show-current"], repo.path).strip(),
             orq_branches=[b for b in g.out(["branch", "--list"], repo.path).split() if b.startswith("orq/")],
             worktrees=g.out(["worktree", "list"], repo.path).splitlines(),
             wt_dir=sorted(os.listdir(wroot)) if wroot.exists() else None)
    print(f"[{tag}] canario={s['canary']} | checkout principal: rama={s['main_branch']!r} status={s['main_status']!r}")
    print(f"[{tag}] _wt={s['wt_dir']} | ramas orq/*={s['orq_branches']} | worktrees={len(s['worktrees'])}")
    return s


print(f"repo: {repo.short} ({repo.path}) | worktrees_root: {wroot} | home temporal: {home}")
before = snap("ANTES")
wt = rm.create_worktree(a.repo, "RT1", "retire-test", "desechable", do_fetch=False)
rm.link_node_modules(wt)
print(f"worktree desechable: {wt.path} rama {wt.branch} HEAD {wt.base_sha[:12]}")
T.create_task(conn, "RT1", a.repo, "retire real")
T.set_worktree(conn, "RT1", str(wt.path), wt.branch)
T.set_status(conn, "RT1", "done")

tracked = next(p for p in g.out(["ls-files"], wt.path).splitlines() if p.endswith((".md", ".json")) and "/" not in p and p != "package-lock.json")
with open(wt.path / tracked, "ab") as f:
    f.write(b"\r\nlinea de prueba de retiro\r\n")
(wt.path / "retire-prueba.txt").write_bytes(b"sin seguimiento\r\nlinea 2\r\n")
(wt.path / "retire-prueba.bin").write_bytes(bytes(range(256)) * 4)
(wt.path / "test-results").mkdir(exist_ok=True)
(wt.path / "test-results" / "r.json").write_text("{}")
(wt.path / ".angular" / "cache").mkdir(parents=True, exist_ok=True)
(wt.path / ".angular" / "cache" / "c.bin").write_bytes(b"cache")
print("estado del worktree ensuciado:\n" + g.out(["status", "--porcelain", "--untracked-files=all", "--ignored"], wt.path))
tracked_after_dirty = (wt.path / tracked).read_bytes()

svc = RetireService(rm, conn, logs)
try:
    svc.retire("RT1")
    sys.exit("FALLA: retire sin --save-patch no se negó")
except RetireError as e:
    print("SIN --save-patch -> se niega:\n" + str(e))
assert wt.path.exists() and os.path.isjunction(wt.path / "node_modules"), "la negativa tocó el worktree"

res = svc.retire("RT1", save_patch=True)
print("RESULTADO:", json.dumps({k: res[k] for k in ("result", "junction_removed", "branch_deleted", "verified", "discarded", "archive")}, indent=1))
z = Path(res["archive"]["path"])
with zipfile.ZipFile(z) as zf:
    print("zip:", zf.namelist())
    man = json.loads(zf.read("manifest.json"))
    patch = zf.read("tracked.patch")
print("sha256 del zip:", hashlib.sha256(z.read_bytes()).hexdigest(), "| sidecar:", Path(str(z) + ".sha256").read_text().split()[0])
print("ignorados declarados (no incluidos):", man["ignored_not_included"])
print("patch:", len(patch), "bytes; contiene el archivo tracked:", tracked.encode() in patch)
after = snap("DESPUES")
log = [json.loads(x) for x in (logs / "RT1" / "retire.jsonl").read_text(encoding="utf-8").splitlines()][-1]
print("retire.jsonl:", {k: log[k] for k in ("result", "save_patch", "verified", "canary_before", "canary_after")}, "| ignorados:", log["ignored_excluded"]["declared"])
sandbox = home / "tmp" / "retire"
checks = {
    "worktree retirado": not wt.path.exists(),
    "_wt como antes": after["wt_dir"] == before["wt_dir"] or (before["wt_dir"] is None and after["wt_dir"] == []),
    "sin ramas orq/* nuevas": after["orq_branches"] == before["orq_branches"],
    "worktrees como antes": after["worktrees"] == before["worktrees"],
    "canario idéntico": after["canary"] == before["canary"] == res["canary_before"] == res["canary_after"],
    "checkout principal intacto (rama y status)": (after["main_branch"], after["main_status"]) == (before["main_branch"], before["main_status"]),
    "destino de la junction intacto": (repo.path / "node_modules").is_dir() and before["canary"]["entries"] == after["canary"]["entries"],
    "sandbox vacío": not sandbox.exists() or os.listdir(sandbox) == [],
    "retire.jsonl declara los ignorados": "IGNORADOS" in log["ignored_excluded"]["declared"] and log["ignored_excluded"]["count"] >= 2,
    "zip con sha256 registrado": res["archive"]["sha256"] == hashlib.sha256(z.read_bytes()).hexdigest(),
}
for k, v in checks.items():
    print(f"  [{'OK' if v else 'FALLA'}] {k}")
conn.close()
print("RESULTADO:", "OK" if all(checks.values()) else "FALLA")
sys.exit(0 if all(checks.values()) else 1)
