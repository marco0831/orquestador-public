"""Texto de Jira = DATO NO CONFIABLE. Pasa por: ADF/markdown → texto plano → neutralizar menciones → sanitize_text (secretos,
etiquetas que imitan mensajes del sistema, control). Nunca se concatena como instrucción.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from ..memory.sanitize import sanitize_text

MENTION_TEXT = "[mención]"
MAX_DEPTH = 40
CUSTOM_MENTION = re.compile(r"<custom\b[^>]*data-type=[\"']mention[\"'][^>]*>.*?</custom>", re.S | re.I)
ACCOUNT_MENTION = re.compile(r"\[~accountid:[^\]]*\]", re.I)
ANY_CUSTOM = re.compile(r"</?custom\b[^>]*>", re.I)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def adf_to_text(node, depth: int = 0) -> str:
    """Convierte un nodo ADF (dict/list) o un texto (markdown/plano) a texto plano con viñetas y casillas."""
    if depth > MAX_DEPTH:
        return ""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return _join_blocks(node, depth)
    if not isinstance(node, dict):
        return ""
    t = node.get("type")
    attrs = node.get("attrs") or {}
    content = node.get("content") or []
    if t == "text":
        return str(node.get("text", ""))
    if t == "mention":
        return MENTION_TEXT
    if t == "hardBreak":
        return "\n"
    if t == "inlineCard":
        return str(attrs.get("url", ""))
    if t == "emoji":
        return str(attrs.get("text", ""))
    if t == "status":
        return f"[{attrs.get('text', '')}]"
    if t == "rule":
        return "---"
    if t == "heading":
        return "#" * int(attrs.get("level", 1) or 1) + " " + _inline(content, depth)
    if t == "paragraph":
        return _inline(content, depth)
    if t == "codeBlock":
        return "```\n" + _inline(content, depth) + "\n```"
    if t in ("bulletList", "orderedList", "taskList"):
        return "\n".join(_item(i, n, t, depth) for i, n in enumerate(content, 1))
    if t == "tableRow":
        return " | ".join(adf_to_text(c, depth + 1).replace("\n", " ") for c in content)
    if t in ("table", "decisionList"):
        return _join_blocks(content, depth)
    if "text" in node and not content:
        return str(node["text"])
    return _join_blocks(content, depth)


def _inline(nodes: Iterable, depth: int) -> str:
    return "".join(adf_to_text(n, depth + 1) for n in nodes)


def _join_blocks(nodes: Iterable, depth: int) -> str:
    parts = [adf_to_text(n, depth + 1) for n in nodes]
    return "\n".join(p for p in parts if p)


def _item(index: int, node: dict, list_type: str, depth: int) -> str:
    if list_type == "orderedList":
        prefix = f"{index}. "
    elif list_type == "taskList" or (isinstance(node, dict) and node.get("type") == "taskItem"):
        done = str((node.get("attrs") or {}).get("state", "")).upper() == "DONE"
        prefix = "- [x] " if done else "- [ ] "
    else:
        prefix = "- "
    body = adf_to_text(node.get("content") or [], depth + 1) if isinstance(node, dict) else adf_to_text(node, depth + 1)
    return prefix + body.replace("\n", "\n  ")


def neutralize_mentions(text: str) -> str:
    """Menciones de Jira (MCP `<custom data-type=\"mention\">`, `[~accountid:…]`) y `@` fuera. Etiquetas `custom` sueltas, neutralizadas."""
    text = CUSTOM_MENTION.sub(MENTION_TEXT, text)
    text = ACCOUNT_MENTION.sub(MENTION_TEXT, text)
    text = ANY_CUSTOM.sub(lambda m: m.group(0).replace("<", "‹").replace(">", "›"), text)
    return text.replace("@", "＠")


def clean_text(raw, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Texto de Jira listo para un requerimiento: sin menciones, sin secretos, sin etiquetas que imiten mensajes del sistema."""
    text = neutralize_mentions(adf_to_text(raw))
    out, _ = sanitize_text(text, 10 ** 6, secrets)
    return out.strip()


def clean_line(raw, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Una sola línea (títulos, nombres de autor, estados)."""
    return " ".join(clean_text(raw, secrets).split())


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower().strip()


def extract_section(text: str, title: str) -> list[str] | None:
    """Líneas bajo el encabezado markdown `title` (sin acentos ni mayúsculas), hasta el siguiente encabezado de igual o mayor
    nivel. None si no existe el encabezado o queda vacío. Solo encabezados `#`; las negritas no cuentan."""
    target = _norm(title)
    collected: list[str] | None = None
    level = 0
    for line in text.split("\n"):
        m = HEADING.match(line)
        if m:
            if collected is not None and len(m.group(1)) <= level:
                break
            if collected is None and _norm(m.group(2)) == target:
                collected, level = [], len(m.group(1))
                continue
        if collected is not None:
            collected.append(line.rstrip())
    if collected is None:
        return None
    while collected and not collected[0].strip():
        collected.pop(0)
    while collected and not collected[-1].strip():
        collected.pop()
    return collected or None
