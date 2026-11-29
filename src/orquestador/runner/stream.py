"""Parseo de la salida `stream-json` de `claude -p`."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

# Estados de `rate_limit_event.rate_limit_info.status` que NO son un rechazo (se observó "allowed" en la Etapa 1).
ALLOWED_RATE_STATUSES = frozenset({"allowed", "allowed_warning"})
# [supuesto] Texto de un rechazo real: no hay una muestra capturada; por eso se aceptan varias señales (evento, código HTTP, texto, stderr).
RATE_LIMIT_TEXT = re.compile(r"(usage|rate)[ _-]?limit|limit reached|too many requests|overloaded|\b(429|529)\b", re.I)


@dataclass
class ModelCost:
    model_id: str
    cost_usd: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None


@dataclass(frozen=True)
class RateLimitSignal:
    """Señal de rechazo por límite de tasa/uso/sobrecarga. `source`: event | http | text | stderr."""
    source: str
    detail: str
    resets_at: float | None = None      # epoch (s) en que se levanta, si el evento lo informó


@dataclass
class StreamResult:
    session_id: str | None = None
    init_model_id: str | None = None
    saw_result: bool = False
    subtype: str | None = None
    is_error: bool = False
    result_text: str | None = None
    structured_output: object = None
    total_cost_usd: float | None = None
    terminal_reason: str | None = None
    num_turns: int | None = None
    permission_denials: list = field(default_factory=list)
    model_usage: list[ModelCost] = field(default_factory=list)
    bad_lines: int = 0
    events: int = 0
    # Uso por mensaje del asistente (un turno por id, en orden de aparición).
    turn_usage: list[dict] = field(default_factory=list)
    rate_limit: RateLimitSignal | None = None      # primer rechazo por límite visto en el stream (o en stderr)


class StreamParser:
    """Acumula eventos línea a línea; tolera líneas inválidas."""

    def __init__(self) -> None:
        self.result = StreamResult()

    def feed(self, line: str) -> dict | None:
        line = line.strip()
        if not line:
            return None
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            self.result.bad_lines += 1
            return None
        if not isinstance(ev, dict):
            self.result.bad_lines += 1
            return None
        r = self.result
        r.events += 1
        r.session_id = ev.get("session_id", r.session_id)
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            r.init_model_id = ev.get("model")
        elif ev.get("type") == "assistant":
            self._apply_assistant(ev)
        elif ev.get("type") == "rate_limit_event":
            self._apply_rate_limit_event(ev)
        elif ev.get("type") == "result":
            self._apply_result(ev)
        return ev

    def feed_stderr(self, line: str) -> None:
        """Una línea de stderr que menciona un límite de tasa cuenta como señal (solo si el stream aún no dio una)."""
        line = line.strip()
        if line and self.result.rate_limit is None and RATE_LIMIT_TEXT.search(line):
            self.result.rate_limit = RateLimitSignal("stderr", line[:300])

    def _apply_rate_limit_event(self, ev: dict) -> None:
        info = ev.get("rate_limit_info") or {}
        status = info.get("status")
        if not isinstance(status, str) or status in ALLOWED_RATE_STATUSES or self.result.rate_limit is not None:
            return
        resets = info.get("resetsAt")
        kind = info.get("rateLimitType")
        self.result.rate_limit = RateLimitSignal("event", f"estado '{status}'" + (f" ({kind})" if kind else ""),
                                                 float(resets) if isinstance(resets, (int, float)) else None)

    def _apply_assistant(self, ev: dict) -> None:
        msg = ev.get("message") or {}
        usage = msg.get("usage") or {}
        mid = msg.get("id")
        if not usage or not mid:
            return
        rec = {"id": mid, "cache_creation": usage.get("cache_creation_input_tokens"),
               "cache_read": usage.get("cache_read_input_tokens"),
               "input": usage.get("input_tokens"), "output": usage.get("output_tokens")}
        for i, t in enumerate(self.result.turn_usage):
            if t["id"] == mid:
                self.result.turn_usage[i] = rec  # el último evento del mensaje trae el uso final
                return
        self.result.turn_usage.append(rec)

    def _apply_result(self, ev: dict) -> None:
        r = self.result
        r.saw_result = True
        r.subtype = ev.get("subtype")
        r.is_error = bool(ev.get("is_error", False))
        r.result_text = ev.get("result")
        r.structured_output = ev.get("structured_output")
        r.total_cost_usd = ev.get("total_cost_usd")
        r.terminal_reason = ev.get("terminal_reason")
        r.num_turns = ev.get("num_turns")
        r.permission_denials = list(ev.get("permission_denials") or [])
        if r.is_error and r.rate_limit is None:
            status, text = ev.get("api_error_status"), str(ev.get("result") or "")
            if status in (429, 529):
                r.rate_limit = RateLimitSignal("http", f"HTTP {status}: {text[:200]}")
            elif RATE_LIMIT_TEXT.search(text):
                r.rate_limit = RateLimitSignal("text", text[:300])
        r.model_usage = [
            ModelCost(
                model_id=mid,
                cost_usd=float(u.get("costUSD", 0.0)),
                input_tokens=u.get("inputTokens"),
                output_tokens=u.get("outputTokens"),
                cache_read_tokens=u.get("cacheReadInputTokens"),
                cache_creation_tokens=u.get("cacheCreationInputTokens"),
            )
            for mid, u in (ev.get("modelUsage") or {}).items()
        ]
