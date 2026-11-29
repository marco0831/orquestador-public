"""Ubicación de datos y logs, fuera del árbol de `involve`.

Por defecto, según el SO: Windows `%LOCALAPPDATA%\\orquestador` (sin cambios), macOS `~/Library/Application Support/orquestador`,
Linux `$XDG_DATA_HOME/orquestador` o `~/.local/share/orquestador`. `ORQUESTADOR_HOME` lo reemplaza; esa variable
nunca llega al entorno de los agentes (el runner usa lista blanca).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .errors import ConfigError


def default_home(env: dict[str, str] | None = None, platform: str | None = None) -> Path | None:
    """Carpeta de datos por defecto del SO, o None si no se puede determinar."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        local = env.get("LOCALAPPDATA")
        return Path(local) / "orquestador" if local else None
    user_home = env.get("HOME")
    if platform == "darwin":
        return Path(user_home) / "Library" / "Application Support" / "orquestador" if user_home else None
    xdg = env.get("XDG_DATA_HOME")
    if xdg and xdg.startswith("/"):                     # la especificación XDG ignora rutas relativas
        return Path(xdg) / "orquestador"
    return Path(user_home) / ".local" / "share" / "orquestador" if user_home else None


def home(env: dict[str, str] | None = None, platform: str | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("ORQUESTADOR_HOME"):
        return Path(env["ORQUESTADOR_HOME"])
    h = default_home(env, platform)
    if h is None:
        raise ConfigError("No se pudo determinar la carpeta de datos (%LOCALAPPDATA%, HOME o XDG_DATA_HOME) ni ORQUESTADOR_HOME")
    return h


def is_default_home(env: dict[str, str] | None = None, platform: str | None = None) -> bool:
    """¿El home efectivo es el de producción (carpeta por defecto del SO), es decir, la base REAL? Con `ORQUESTADOR_HOME` apuntando a
    otra carpeta (pruebas, ensayos) es False."""
    env = os.environ if env is None else env
    d = default_home(env, platform)
    if d is None:
        return False
    try:
        return home(env, platform).resolve() == d.resolve()
    except OSError:
        return False


def data_dir(h: Path | None = None) -> Path:
    return (h or home()) / "data"


def domain_db(h: Path | None = None) -> Path:
    return data_dir(h) / "domain.sqlite"


def checkpoints_db(h: Path | None = None) -> Path:
    return data_dir(h) / "checkpoints.sqlite"


def logs_dir(h: Path | None = None) -> Path:
    return (h or home()) / "logs"


def tmp_dir(h: Path | None = None) -> Path:
    """Archivos de contexto temporales (--append-system-prompt-file): nunca en %TEMP%. El runner usa `<logs_dir>\\..\\tmp`."""
    return (h or home()) / "tmp"


def requirements_dir(h: Path | None = None) -> Path:
    """Requerimientos de las tareas: fuera de los repos y de los worktrees (los agentes no los alcanzan)."""
    return data_dir(h) / "requirements"
