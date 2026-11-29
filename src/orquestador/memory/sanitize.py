"""Saneamiento de todo texto que va a persistirse en la memoria o a reinyectarse en un prompt.

El contenido que produce un agente es DATO NO CONFIABLE. Aquí se eliminan secretos, caracteres de control y
etiquetas que imiten mensajes de sistema, y se acotan longitudes.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
TAG_NAMES = ("system-reminder", "system", "assistant", "user", "human", "pasted_content", "instructions",
             "tool_use", "tool_result", "function_calls", "invoke", "thinking", "command-name",
             "local-command-stdout", r"antml:[a-z_:]+")
SYSTEM_TAG = re.compile(r"</?\s*(?:%s)\b[^>]*>" % "|".join(TAG_NAMES), re.I)
SPECIAL_TOKEN = re.compile(r"<\|[^>\n]*\|>")
PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
URL_CREDS = re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")
JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
TOKEN_PREFIXES = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,})\b")
BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")
KEY_VALUE = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|credential|authorization)"
    r"[A-Za-z0-9_.-]*)\s*[:=]\s*(\"[^\"\n]{4,}\"|'[^'\n]{4,}'|[^\s\"',;]{4,})")
SENSITIVE_ENV = re.compile(r"(?i)(token|secret|password|passwd|credential|auth|api[_-]?key|apikey|_key$)")
REDACTED = "[REDACTED]"


@dataclass
class SanitizeReport:
    redactions: int = 0
    truncated: bool = False
    tags_neutralized: int = 0
    controls_removed: int = 0


def sensitive_env_values(env: dict[str, str] | None = None, min_len: int = 8) -> list[str]:
    """Valores de variables de entorno con nombre sensible (se redactan por coincidencia exacta)."""
    env = os.environ if env is None else env
    vals = {v for k, v in env.items() if SENSITIVE_ENV.search(k) and len(v) >= min_len}
    return sorted(vals, key=len, reverse=True)


def _neutralize(m: re.Match) -> str:
    return m.group(0).replace("<", "‹").replace(">", "›")


def scrub_secrets(text: str, extra_values: list[str] | tuple[str, ...] = ()) -> tuple[str, int]:
    n = 0

    def sub(pattern, repl, s):
        nonlocal n
        s, k = pattern.subn(repl, s)
        n += k
        return s

    text = sub(PEM, REDACTED, text)
    text = sub(URL_CREDS, REDACTED, text)
    text = sub(JWT, REDACTED, text)
    text = sub(TOKEN_PREFIXES, REDACTED, text)
    text = sub(BEARER, "Bearer " + REDACTED, text)
    text = sub(KEY_VALUE, lambda m: f"{m.group(1)}={REDACTED}", text)
    for v in sorted({x for x in extra_values if x and len(x) >= 6}, key=len, reverse=True):
        if v in text:
            n += text.count(v)
            text = text.replace(v, REDACTED)
    return text, n


def cap(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    keep = max(0, max_chars - 40)
    return text[:keep].rstrip() + "\n[... recortado por tamaño ...]", True


def sanitize_line(text: str, max_chars: int, extra_values: list[str] | tuple[str, ...] = ()) -> str:
    """Como sanitize_text pero el resultado es UNA sola línea (títulos, nombres)."""
    out, _ = sanitize_text(str(text).replace("\n", " "), max_chars, extra_values)
    return " ".join(out.split())


def sanitize_text(text: str, max_chars: int, extra_values: list[str] | tuple[str, ...] = ()) -> tuple[str, SanitizeReport]:
    rep = SanitizeReport()
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    text = ANSI.sub("", text)
    clean = CONTROL.sub("", text)
    rep.controls_removed = len(text) - len(clean)
    text = clean
    text, k1 = SYSTEM_TAG.subn(_neutralize, text)
    text, k2 = SPECIAL_TOKEN.subn(_neutralize, text)
    rep.tags_neutralized = k1 + k2
    text = re.sub(r"(?m)^(\+\+\+)", r"++ +", text)       # no puede imitar el delimitador de cabecera
    text, rep.redactions = scrub_secrets(text, extra_values)
    text, rep.truncated = cap(text, max_chars)
    return text, rep
