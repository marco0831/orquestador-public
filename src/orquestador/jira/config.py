"""Carga de config/jira.toml. Solo host *.atlassian.net: el token nunca se envía a otro dominio."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..errors import ConfigError

HOST = re.compile(r"[a-z0-9-]+\.atlassian\.net")
CLOUD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{2,63}")


class SiteSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    host: str
    cloud_id: str
    api_base: Literal["site", "gateway"]
    email: str
    token_env: str
    timeout_s: float = Field(default=20.0, gt=0, le=120)

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not HOST.fullmatch(v):
            raise ValueError("host debe ser <sitio>.atlassian.net (sin esquema ni ruta)")
        return v

    @field_validator("cloud_id")
    @classmethod
    def _cloud(cls, v: str) -> str:
        if not CLOUD_ID.fullmatch(v):
            raise ValueError("cloud_id debe ser un UUID")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if not EMAIL.fullmatch(v):
            raise ValueError("email no válido")
        return v

    @field_validator("token_env")
    @classmethod
    def _env(cls, v: str) -> str:
        if not ENV_NAME.fullmatch(v):
            raise ValueError("token_env debe ser un nombre de variable de entorno en mayúsculas")
        return v


class InboxSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    jql: str = Field(min_length=10, max_length=2000)
    max_results: int = Field(default=50, ge=1, le=100)
    max_pages: int = Field(default=5, ge=1, le=20)


class TakeSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_comments: int = Field(default=20, ge=0, le=50)


class AutoSection(BaseModel):
    """`orq auto` (ADR 0033): solo toma tickets asignados con la etiqueta `label`; el repo sale de UNA etiqueta de `repo_labels`."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(default="orq", pattern=r"^[A-Za-z0-9_.-]{2,40}$")
    repo_labels: dict[str, str] = Field(default_factory=lambda: {
        "orq-staff": "staffpanel", "orq-metria": "metria", "orq-candidato": "candidato"})
    mode: Literal["verify", "full"] = "verify"
    full_label: str = Field(default="orq-full", pattern=r"^[A-Za-z0-9_.-]{2,40}$")   # pide modo full (si el repo lo admite)
    interval_min: int = Field(default=10, ge=1, le=240)
    max_new_per_cycle: int = Field(default=2, ge=1, le=10)

    @field_validator("repo_labels")
    @classmethod
    def _labels(cls, v: dict[str, str]) -> dict[str, str]:
        if not v or any(not re.fullmatch(r"[A-Za-z0-9_.-]{2,40}", k) for k in v):
            raise ValueError("repo_labels: etiquetas de 2-40 caracteres [A-Za-z0-9_.-]")
        return v


class JiraConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    site: SiteSection
    inbox: InboxSection
    take: TakeSection
    auto: AutoSection = AutoSection()


def api_root(site: SiteSection) -> str:
    """Raíz de la API REST v3 según `api_base` (ver docs/etapa9b-fase0.md; la forma gateway está pendiente de verificar)."""
    if site.api_base == "gateway":
        return f"https://api.atlassian.com/ex/jira/{site.cloud_id}/rest/api/3"
    return f"https://{site.host}/rest/api/3"


def load_jira(path: Path, env=None, local_file: Path | None = None) -> JiraConfig:
    """config/jira.toml + `[jira]` de `<checkout>/orq.local.toml` + variables `ORQ_JIRA_*` (ver jira/local.py)."""
    from .local import LOCAL_FILE, apply_local
    if local_file is None:
        local_file = Path(path).resolve().parent.parent / LOCAL_FILE
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        return JiraConfig.model_validate(apply_local(raw, local_file, env))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as e:
        raise ConfigError(f"config/jira.toml no válido: {e}") from e
