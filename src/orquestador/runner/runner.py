"""ClaudeRunner: ejecuta `claude -p`, parsea stream-json, timeout, logs y registro."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from ..config.runner import RateLimitPolicy
from ..db import domain
from ..errors import OrchestratorError
from ..spend import SpendGuard
from .command import build_command, compose_append_prompt
from . import process
from .process import SPAWN_KW, kill_tree
from .spec import LaunchSpec
from .stream import RateLimitSignal, StreamParser, StreamResult

ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SystemRoot", "SYSTEMROOT", "windir", "COMSPEC", "USERPROFILE", "HOME",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "ProgramData",
    "ProgramFiles", "ProgramFiles(x86)", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "CLAUDE_CONFIG_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "JAVA_HOME", "GRADLE_USER_HOME",   # Etapa 12 F6: Gradle usa el JDK y la caché de la persona
    "PLAYWRIGHT_BROWSERS_PATH",        # dónde viven los navegadores de Playwright si la persona los movió (por defecto %LOCALAPPDATA%\\ms-playwright)
)
STREAM_LIMIT = 32 * 1024 * 1024


@dataclass
class RunOutcome:
    run_id: str
    status: str
    exit_code: int | None
    duration_s: float
    result: StreamResult
    log_path: Path
    cost_usd: float
    rate_limited: bool = False      # terminó en error Y el stream/stderr traía un rechazo por límite de tasa


class RateLimited(OrchestratorError):
    """Se agotaron los intentos ante rechazos por límite de tasa/uso. NO es un fallo del agente: la tarea va a HUMAN-INTERVENTION."""

    def __init__(self, agent: str, signal: RateLimitSignal | None, attempts: int) -> None:
        self.agent, self.signal, self.attempts = agent, signal, attempts
        why = signal.detail if signal else "rechazo por límite"
        when = ""
        if signal and signal.resets_at:
            from datetime import datetime
            when = f"; se levanta hacia {datetime.fromtimestamp(signal.resets_at).astimezone():%Y-%m-%d %H:%M}"
        super().__init__(f"límite de tasa en {agent} tras {attempts} intento(s): {why}{when}")


def build_env(extra: dict[str, str], source: dict[str, str] | None = None) -> dict[str, str]:
    """Entorno mínimo por lista blanca más las variables propias del agente."""
    src = os.environ if source is None else source
    env = {k: src[k] for k in ENV_ALLOWLIST if k in src}
    env.update(extra)
    return env


def decide_status(timed_out: bool, cancelled: bool, exit_code: int | None, r: StreamResult) -> str:
    """Precedencia: timeout > cancelled > error > denied > ok."""
    if timed_out:
        return "timeout"
    if cancelled:
        return "cancelled"
    if exit_code != 0 or not r.saw_result or r.is_error:
        return "error"
    if r.permission_denials:
        return "denied"
    return "ok"


class ClaudeRunner:
    def __init__(self, conn: sqlite3.Connection, logs_dir: Path, claude_path: str,
                 prefix_args: tuple[str, ...] = (), guard: SpendGuard | None = None,
                 tmp_dir: Path | None = None, rate_limit: RateLimitPolicy | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.rate_limit = rate_limit      # None = un solo intento (sin reintentos por límite de tasa)
        self.sleep = sleep
        self.guard = guard  # si existe, se verifica ANTES de lanzar (no se crea ningún run)
        self.conn = conn
        self.logs_dir = Path(logs_dir)
        self.claude_path = claude_path
        self.prefix_args = prefix_args  # solo para pruebas con un `claude` falso
        # Contexto inyectado: archivo temporal FUERA del alcance de los agentes (cwd = worktree).
        self.tmp_dir = Path(tmp_dir) if tmp_dir else self.logs_dir.parent / "tmp"
        self.purge_tmp()

    def purge_tmp(self, max_age_s: float = 86400) -> int:
        """Borra archivos de contexto huérfanos (p. ej. tras matar el proceso del orquestador)."""
        n = 0
        if self.tmp_dir.is_dir():
            for p in self.tmp_dir.glob("ctx-*.md"):
                try:
                    if time.time() - p.stat().st_mtime > max_age_s:
                        p.unlink()
                        n += 1
                except OSError:
                    pass
        return n

    def _write_context(self, run_id: str, content: str) -> Path:
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        path = self.tmp_dir / f"ctx-{run_id}.md"
        path.write_text(content, encoding="utf-8", newline="\n")
        return path

    async def run(self, spec: LaunchSpec, attempt: int = 1) -> RunOutcome:
        """Un lanzamiento, con reintento ante rechazos por límite de tasa: espera creciente y tope de intentos. Cada intento es un
        run propio (con su verificación de gasto); al agotarlos lanza `RateLimited`, que NO es un fallo del agente."""
        max_attempts = self.rate_limit.max_attempts if self.rate_limit else 1
        outcome: RunOutcome | None = None
        for n in range(1, max_attempts + 1):
            outcome = await self._run_once(spec, attempt)
            if not outcome.rate_limited:
                return outcome
            if n < max_attempts:
                await self.sleep(self.rate_limit.wait_before_retry(n))
        assert outcome is not None
        raise RateLimited(spec.agent_name, outcome.result.rate_limit, max_attempts)

    async def _run_once(self, spec: LaunchSpec, attempt: int) -> RunOutcome:
        token = None
        if self.guard is not None:
            token = await self.guard.reserve_wait(spec.task_id, spec.model_alias, spec.agent_name)   # antes de crear nada
        try:
            run_id = uuid.uuid4().hex
            pf: Path | None = None
            if spec.append_system_prompt_file is None:
                content = compose_append_prompt(spec)
                if content:
                    pf = self._write_context(run_id, content)
            try:
                return await self._run(spec, attempt, run_id, pf)
            finally:
                if pf is not None:
                    pf.unlink(missing_ok=True)
        finally:
            if token is not None:
                self.guard.release(token)                       # el costo del run ya está en la base: la reserva sobra

    async def _run(self, spec: LaunchSpec, attempt: int, run_id: str, pf: Path | None) -> RunOutcome:
        argv = build_command(spec, self.claude_path, prompt_file=pf)
        argv[1:1] = list(self.prefix_args)
        log_dir = self.logs_dir / spec.task_id
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{run_id}.jsonl"
        domain.ensure_task(self.conn, spec.task_id)
        domain.start_run(self.conn, run_id, spec, attempt, str(log_path))

        parser = StreamParser()
        t0 = time.monotonic()
        timed_out = cancelled = False
        exit_code: int | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(spec.cwd), env=build_env(spec.extra_env),
                stdin=asyncio.subprocess.PIPE if spec.prompt_via == "stdin" else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=STREAM_LIMIT, **SPAWN_KW,
            )
        except (OSError, asyncio.CancelledError) as e:
            # El proceso no llegó a existir (p. ej. WinError 206: línea de comandos demasiado larga) o se canceló justo mientras se
            # creaba (Ctrl+C): el run no puede quedar 'running' para siempre.
            domain.finish_run(self.conn, run_id, "cancelled" if isinstance(e, asyncio.CancelledError) else "error", None, parser.result)
            _aviso_gasto(self.guard)
            raise
        try:   # PID + hora de creación: si el orquestador cae, se puede identificar y matar al `claude` huérfano
            domain.set_run_pid(self.conn, run_id, proc.pid, process.start_time(proc.pid))
        except Exception:  # noqa: BLE001 - no registrar el PID no debe impedir el run
            pass
        try:
            with open(log_path, "wb") as out, open(log_path.with_suffix(".stderr"), "wb") as err:
                async def drive() -> None:
                    if spec.prompt_via == "stdin":
                        proc.stdin.write(spec.prompt.encode("utf-8"))
                        await proc.stdin.drain()
                        proc.stdin.close()
                    await asyncio.gather(_pump(proc.stdout, out, parser), _pump(proc.stderr, err, parser, stderr=True))
                    await proc.wait()

                try:
                    await asyncio.wait_for(drive(), timeout=spec.timeout_s)
                except asyncio.TimeoutError:
                    timed_out = True
                    await kill_tree(proc.pid)
                    await proc.wait()
                except asyncio.CancelledError:
                    cancelled = True
                    await kill_tree(proc.pid)
                    await proc.wait()
                    raise
                finally:
                    exit_code = proc.returncode
        finally:
            r = parser.result
            status = decide_status(timed_out, cancelled, exit_code, r)
            domain.finish_run(self.conn, run_id, status, exit_code, r)
            _aviso_gasto(self.guard)
        return RunOutcome(run_id, status, exit_code, time.monotonic() - t0, r, log_path,
                          sum(c.cost_usd for c in r.model_usage), rate_limited=status == "error" and r.rate_limit is not None)


def _aviso_gasto(guard) -> None:
    """Aviso diario de gasto, sin frenar (ADR 0039). Best effort: nunca afecta al run."""
    if guard is not None:
        guard.after_cost()


async def _pump(stream: asyncio.StreamReader, fh, parser: StreamParser | None, stderr: bool = False) -> None:
    while True:
        line = await stream.readline()
        if not line:
            return
        fh.write(line)
        fh.flush()
        if parser is not None:
            text = line.decode("utf-8", "replace")
            parser.feed_stderr(text) if stderr else parser.feed(text)
