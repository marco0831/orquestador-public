"""Token de Jira fuera del repo: variable de entorno O almacén local cifrado (DPAPI en Windows).

Prioridad al resolver: 1) `env[token_env]`  2) archivo en `%LOCALAPPDATA%/orquestador/secrets/` cifrado con
DPAPI del usuario. El token NUNCA va a `config/` ni al árbol git. Una sola vez: `python -m orquestador jira auth`.
"""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from .. import paths as P
from .errors import JiraAuthError

Protect = Callable[[bytes], bytes]
Unprotect = Callable[[bytes], bytes]
TOKEN_FILE = "jira_api_token.dpapi"


def secrets_dir(home: Path | None = None) -> Path:
    return (home or P.home()) / "secrets"


def token_path(home: Path | None = None) -> Path:
    return secrets_dir(home) / TOKEN_FILE


def _dpapi_protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise JiraAuthError("guardar el token en el almacén local solo está soportado en Windows")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in = DATA_BLOB(len(data), ctypes.create_string_buffer(data, len(data)))
    blob_out = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), "orquestador.jira", None, None, None, 0, ctypes.byref(blob_out)):
        raise JiraAuthError("DPAPI no pudo cifrar el token")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise JiraAuthError("leer el token del almacén local solo está soportado en Windows")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in = DATA_BLOB(len(data), ctypes.create_string_buffer(data, len(data)))
    blob_out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise JiraAuthError("DPAPI no pudo descifrar el token (¿otro usuario o archivo corrupto?)")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def store(token: str, home: Path | None = None, *, protect: Protect | None = None) -> Path:
    """Guarda el token cifrado. `protect` inyectable en pruebas (por defecto DPAPI)."""
    raw = (token or "").strip()
    if not raw:
        raise JiraAuthError("el token no puede estar vacío")
    path = token_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = (protect or _dpapi_protect)(raw.encode("utf-8"))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(blob)
    try:
        _restrict_to_user(tmp)
    except JiraAuthError:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    return path


def _restrict_to_user(path: Path) -> None:
    """Deja el archivo solo para el usuario actual: quita la ACL heredada. En Windows `chmod` no lo consigue."""
    if sys.platform != "win32":
        os.chmod(path, 0o600)
        return
    proc = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:F"],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise JiraAuthError("no se pudo restringir el permiso del almacén de Jira (icacls); no se guardó el token")


def clear(home: Path | None = None) -> bool:
    """Borra el almacén. True si había archivo."""
    path = token_path(home)
    if not path.is_file():
        return False
    path.unlink()
    return True


def load(home: Path | None = None, *, unprotect: Unprotect | None = None) -> str | None:
    """Token del almacén o None si no hay archivo."""
    path = token_path(home)
    if not path.is_file():
        return None
    try:
        plain = (unprotect or _dpapi_unprotect)(path.read_bytes())
    except JiraAuthError:
        raise
    except OSError as e:
        raise JiraAuthError(f"no se pudo leer el almacén de Jira: {e}") from e
    try:
        token = plain.decode("utf-8").strip()
    except UnicodeDecodeError as e:
        raise JiraAuthError("el almacén de Jira está corrupto (no es texto válido); ejecuta `jira auth --clear` y vuelve a autenticar") from e
    return token or None


def store_supported(platform: str | None = None) -> bool:
    """El almacén cifrado (DPAPI) solo existe en Windows; en macOS/Linux el token llega por variable de entorno."""
    return (platform or sys.platform) == "win32"


def missing_store_message(token_env: str) -> str:
    return (f"`jira auth` guarda el token con DPAPI y solo está disponible en Windows. En macOS/Linux define la variable "
            f"{token_env} con tu API token de Atlassian (p. ej. `export {token_env}=...` en tu perfil de shell).")


def resolve(token_env: str, env: Mapping[str, str], home: Path | None = None,
            *, unprotect: Unprotect | None = None, platform: str | None = None) -> str:
    """Env gana; si falta, almacén local (solo Windows, o con `unprotect` inyectado). Sin ninguno → JiraAuthError con pista."""
    token = (env.get(token_env) or "").strip()
    if token:
        return token
    if unprotect is None and not store_supported(platform):
        raise JiraAuthError(f"falta el token de Jira: define {token_env}. {missing_store_message(token_env)}")
    stored = load(home, unprotect=unprotect)
    if stored:
        return stored
    raise JiraAuthError(
        f"falta el token de Jira: define {token_env} o ejecuta una vez "
        f"`orq jira auth` (se guarda cifrado en {token_path(home)})"
    )


def status(token_env: str, env: Mapping[str, str], home: Path | None = None) -> str:
    """Texto corto para `jira auth --status` (sin revelar el token)."""
    if (env.get(token_env) or "").strip():
        return f"origen: variable {token_env}"
    if token_path(home).is_file():
        return f"origen: almacén local ({token_path(home)})"
    return "sin token (ni variable ni almacén)"
