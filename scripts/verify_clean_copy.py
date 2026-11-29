"""Ejecuta la suite en una COPIA COMPROMETIDA del árbol de trabajo (git init + commit en un directorio temporal).

Por qué: `run`, `tasks create` y `check` verifican que `config/` esté comprometida en Git (integridad). Con cambios de configuración
todavía sin commit de la persona (p. ej. un perfil de permisos recién modificado), esas pruebas se omiten en el árbol real. Esta copia
las ejecuta de verdad SIN tocar el repositorio real ni crear commits en él. Uso: python scripts/verify_clean_copy.py [args de unittest]  (sin args: suite completa en paralelo;
`--runner ...` pasa argumentos a scripts/run_tests.py)
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORE = shutil.ignore_patterns(".venv", ".git", "__pycache__", "*.pyc", "data", "logs", "data.migrated", "logs.migrated",
                                ".orchestrator", "dist", "*.egg-info")


def rmtree_force(p: Path) -> None:
    """Borra la copia aunque `.git/objects` sea de solo lectura (Windows): con `ignore_errors=True` fallaba EN SILENCIO y la carpeta quedaba en
    %TEMP% tras cada corrida. Si aun así algo no se pudo borrar, lo dice (no lo traga)."""
    def onexc(func, path, exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError as e:
            print(f"AVISO: no se pudo borrar {path}: {e}", file=sys.stderr)
    shutil.rmtree(p, onexc=onexc)


tmp = Path(tempfile.mkdtemp(prefix="orq-clean-"))
dest = tmp / "orq"
try:
    shutil.copytree(ROOT, dest, ignore=IGNORE)
    ident = ["-c", "user.name=verify", "-c", "user.email=verify@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "copia comprometida para verificar"]):
        subprocess.run(["git", *ident, *args], cwd=dest, check=True, capture_output=True)
    env = {**os.environ, "PYTHONPATH": str(dest / "src")}                  # la copia manda sobre la instalación editable
    env.pop("ORQUESTADOR_HOME", None)
    extra = sys.argv[1:]
    if not extra:                         # suite COMPLETA en paralelo (scripts/run_tests.py): mismas pruebas, ~N veces más rápido
        cmd = [sys.executable, "scripts/run_tests.py"]
    elif extra[0] == "--runner":          # argumentos para scripts/run_tests.py (p. ej. --serial, -j 4, --update-weights)
        cmd = [sys.executable, "scripts/run_tests.py", *extra[1:]]
    else:                                 # argumentos de unittest, como siempre
        cmd = [sys.executable, "-m", "unittest", *extra]
    r = subprocess.run(cmd, cwd=dest, env=env)
    sys.exit(r.returncode)
finally:
    rmtree_force(tmp)
