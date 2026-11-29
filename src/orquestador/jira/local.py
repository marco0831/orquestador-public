"""Valores locales de Jira fuera de Git: `[jira.*]` de `<checkout>/orq.local.toml` y variables `ORQ_JIRA_*`.

`config/jira.toml` (versionado) trae valores de EJEMPLO; el sitio, correo y cloud id reales van en `orq.local.toml`
(en `.gitignore`) o en variables de entorno. Prioridad: variable > orq.local.toml > config/jira.toml.
"""
from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path

from ..errors import ConfigError

LOCAL_FILE = "orq.local.toml"
# variable de entorno -> (sección, clave) de jira.toml
ENV_KEYS = {
    "ORQ_JIRA_HOST": ("site", "host"),
    "ORQ_JIRA_EMAIL": ("site", "email"),
    "ORQ_JIRA_CLOUD_ID": ("site", "cloud_id"),
}


def _merge(base: dict, extra: Mapping) -> dict:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _merge(out[k], v) if isinstance(v, Mapping) and isinstance(out.get(k), dict) else v
    return out


def local_jira(local_file: Path) -> dict:
    """Tabla `[jira]` de orq.local.toml ({} si no hay archivo o no trae la sección)."""
    if not Path(local_file).is_file():
        return {}
    try:
        with open(local_file, "rb") as f:
            section = tomllib.load(f).get("jira", {})
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"No se pudo leer {local_file}: {e}") from e
    if not isinstance(section, dict):
        raise ConfigError(f"{local_file}: [jira] debe ser una tabla")
    return section


def apply_local(raw: dict, local_file: Path | None, env: Mapping[str, str] | None = None) -> dict:
    """Superpone orq.local.toml y luego las variables `ORQ_JIRA_*` sobre el contenido de config/jira.toml."""
    env = os.environ if env is None else env
    data = _merge(raw, local_jira(local_file)) if local_file is not None else dict(raw)
    for var, (sec, key) in ENV_KEYS.items():
        val = (env.get(var) or "").strip()
        if val:
            data = _merge(data, {sec: {key: val}})
    return data
