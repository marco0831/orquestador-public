import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
import tomllib as _tomllib
from pathlib import Path as _Path

_os.environ["ORQ_GH_LOGIN"] = "orq-test-bot"   # login ficticio para la suite (gh_guard lo lee al importar)


def _rmtree(path) -> None:
    """Borra aunque Git haya dejado objetos de solo lectura (Windows)."""
    import stat

    def onexc(func, p, _exc):
        try:
            _os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    _shutil.rmtree(path, onexc=onexc)


def _synthetic_workspace() -> None:
    """En una máquina sin los repos de config/repos.toml (CI, un clon nuevo), crea un workspace sintético con un repo Git
    mínimo por repo (un commit y `origin/dev`) y apunta ORQ_WORKSPACE ahí: las pruebas validan la config sin tocar repos reales."""
    checkout = _Path(__file__).resolve().parents[1]
    with open(checkout / "config" / "repos.toml", "rb") as f:
        data = _tomllib.load(f)
    if data["workspace"]["root"] != "..":
        return
    root = _Path(_os.environ.get("ORQ_WORKSPACE") or checkout.parent)
    paths = [r["path"] for r in data["repos"]]
    if all((root / p / ".git").exists() for p in paths):
        return
    fake = _Path(_tempfile.mkdtemp(prefix="orq-ws-"))
    _atexit.register(_rmtree, fake)
    import subprocess as _sp
    for p in paths:
        (fake / p).mkdir(parents=True)
        repo = str(fake / p)
        for argv in (["init", "-q", "-b", "dev"],
                     ["-c", "user.name=orq-test", "-c", "user.email=orq-test@example.com", "commit", "-q", "--allow-empty", "-m", "base"],
                     ["update-ref", "refs/remotes/origin/dev", "HEAD"]):       # `origin/dev` existe como en un clon real
            _sp.run(["git", "-C", repo, *argv], check=True, capture_output=True)
    _os.environ["ORQ_WORKSPACE"] = str(fake)


def _claude_stub() -> None:
    """Sin `claude` instalado (CI), un ejecutable mínimo que solo responde `--version` con la versión validada de runner.toml:
    las pruebas que resuelven el ejecutable no dependen de la máquina. Los agentes de prueba usan fake_claude, nunca este stub."""
    if _shutil.which("claude"):
        return
    checkout = _Path(__file__).resolve().parents[1]
    with open(checkout / "config" / "runner.toml", "rb") as f:
        version = _tomllib.load(f)["runner"]["validated_version"]
    d = _Path(_tempfile.mkdtemp(prefix="orq-claude-"))
    _atexit.register(_shutil.rmtree, d, ignore_errors=True)
    if _os.name == "nt":
        (d / "claude.cmd").write_text(f"@echo {version} (Claude Code)\r\n", encoding="ascii")
    else:
        stub = d / "claude"
        stub.write_text(f"#!/bin/sh\necho '{version} (Claude Code)'\n", encoding="ascii")
        stub.chmod(0o755)
    _os.environ["PATH"] = str(d) + _os.pathsep + _os.environ.get("PATH", "")


_synthetic_workspace()
_claude_stub()
