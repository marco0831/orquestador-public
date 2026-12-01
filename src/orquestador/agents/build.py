"""Comandos de `npm` ejecutados POR EL ORQUESTADOR en el worktree (sin LLM): `npm run build`, `npm test -- --watch=false` y
`npm run test:e2e`. La evidencia no es el autoinforme del agente: el orquestador reejecuta el comando autoritativo y guarda su exit code.

Comando fijo (sin shell, sin argumentos del agente), entorno mínimo por lista blanca más las variables que el orquestador decide
(p. ej. `E2E_PORT`), timeout con cierre del árbol de procesos y log completo en `logs/<tarea>/<nombre>-<n>.log`; al estado solo pasa
un resumen acotado (la cola de la salida). Para E2E, además, el reporte JSON de Playwright (`PLAYWRIGHT_JSON_OUTPUT_NAME`) se escribe
FUERA del worktree y se resume (`stats`): sin reporte legible no hay evidencia de que las pruebas corrieron.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..runner.process import SPAWN_KW, kill_tree
from ..runner.runner import build_env

TAIL_CHARS = 3000


@dataclass
class BuildResult:
    ok: bool
    exit_code: int | None
    seconds: float
    timed_out: bool
    tail: str
    command: str
    log: str
    report: dict | None = field(default=None)        # E2E: reporte JSON de Playwright; backend (Etapa 12): suma de los XML JUnit

    def asdict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        status = "OK" if self.ok else ("TIMEOUT" if self.timed_out else f"FALLÓ (exit {self.exit_code})")
        return f"{self.command}: {status} en {self.seconds:.1f}s\n{self.tail}".strip()


_TEST_STATUSES = ("expected", "unexpected", "flaky", "skipped")


def _report_path(root: str | None, file: str, worktree: Path | None) -> str:
    """Ruta de un spec del reporte, normalizada a relativa al worktree y con «/» (la forma en que Git los nombra).

    Evidencia (Playwright 1.65.0, `tests/fixtures/playwright-1.65.0-report.json`): `suites[].file` y `specs[].file` son RELATIVOS a `testDir`
    (`config.rootDir`, ruta absoluta con «/»; aquí `<worktree>/e2e`), no a la raíz del repo: `assigned-tests-empty.e2e.ts`, no `e2e/…`.
    Por eso se une con `rootDir`, se normalizan separadores y mayúsculas (Windows) y se relativiza contra el worktree. Si no se puede
    (sin `rootDir` o fuera del worktree) queda la ruta tal cual: no coincidirá con ningún archivo de Git y la regla no aprobará (conservador)."""
    p = Path(file)
    if not p.is_absolute() and root:
        p = Path(root) / file
    p = Path(os.path.normpath(str(p)))
    if worktree is not None:
        try:
            return p.relative_to(Path(os.path.normpath(str(worktree)))).as_posix()
        except ValueError:
            pass
    return p.as_posix()


def _collect_files(suites, root: str | None, worktree: Path | None, files: dict) -> None:
    """Recorre `suites` y las `suites` ANIDADAS (un `describe` es una suite dentro de la del archivo) y cuenta el estado de cada prueba por archivo."""
    for su in suites or []:
        for sp in su.get("specs") or []:
            f = sp.get("file") or su.get("file")
            if not f:
                continue
            acc = files.setdefault(_report_path(root, f, worktree), {k: 0 for k in _TEST_STATUSES})
            for t in sp.get("tests") or []:
                if t.get("status") in acc:
                    acc[t["status"]] += 1
        _collect_files(su.get("suites"), root, worktree, files)


def parse_playwright_report(path: Path, worktree: Path | None = None) -> dict | None:
    """Resumen del reporte JSON de Playwright: `stats` de toda la suite y, por archivo ejecutado (`files`, rutas relativas al worktree),
    cuántas pruebas dieron cada estado. None si falta o no es legible (= no hay evidencia)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        s = data["stats"]
        out = {k: int(s.get(k, 0)) for k in _TEST_STATUSES}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    out["path"] = str(path)
    files: dict = {}
    try:
        _collect_files(data.get("suites"), (data.get("config") or {}).get("rootDir"), worktree, files)
    except (TypeError, AttributeError, ValueError):
        files = {}                                  # sin detalle por archivo: las reglas por archivo no podrán aprobar
    out["files"] = files
    return out


def parse_junit_dir(d: Path) -> dict | None:
    """Etapa 12 F3b: suma de los XML JUnit (`TEST-*.xml` de Gradle). None si no hay ninguno legible (= no hay evidencia)."""
    import xml.etree.ElementTree as ET
    tot = {"tests": 0, "skipped": 0, "failures": 0, "errors": 0}
    files = sorted(Path(d).glob("*.xml")) if Path(d).is_dir() else []
    read = 0
    for p in files:
        try:
            r = ET.parse(p).getroot()
            for k in tot:
                tot[k] += int(r.get(k, 0))
            read += 1
        except (ET.ParseError, OSError, ValueError):
            continue
    if not read:
        return None
    return {"junit": True, **tot, "passed": tot["tests"] - tot["skipped"] - tot["failures"] - tot["errors"], "suites": read}


def stack_argv(command: str, worktree: Path) -> list[str]:
    """Argumentos de un comando de `stacks.toml`. `./gradlew` → `gradlew.bat` (Windows, ruta absoluta) o `sh ./gradlew` (S12a: en Git el
    script no tiene bit de ejecución); `npm` → el npm del PATH. Nunca pasa por un shell."""
    import shlex
    parts = shlex.split(command)
    if parts[0] == "./gradlew":
        return [str(Path(worktree) / "gradlew.bat"), *parts[1:]] if os.name == "nt" else ["sh", "./gradlew", *parts[1:]]
    if parts[0] == "npm":
        npm = shutil.which("npm")
        if not npm:
            raise FileNotFoundError("npm no está en el PATH")
        return [npm, *parts[1:]]
    if parts[0] == "pnpm":                       # proto.1: pnpm del PATH o, si no está, `corepack pnpm`
        pnpm = shutil.which("pnpm")
        if pnpm:
            return [pnpm, *parts[1:]]
        corepack = shutil.which("corepack")
        if corepack:
            return [corepack, "pnpm", *parts[1:]]
        raise FileNotFoundError(f"ni pnpm ni corepack están en el PATH: no se puede ejecutar {command!r}")
    raise ValueError(f"comando de stack no soportado: {command!r} (solo ./gradlew, npm o pnpm)")


def display_command(argv: list[str]) -> str:
    """Comando legible: ejecutable sin ruta; `corepack pnpm ...` y `pnpm.cmd ...` se muestran como `pnpm ...`."""
    stem = Path(argv[0]).stem.lower()
    if stem == "corepack" and len(argv) > 1 and argv[1] == "pnpm":
        return " ".join(["pnpm", *argv[2:]])
    if stem == "pnpm":
        return " ".join(["pnpm", *argv[1:]])
    return " ".join([Path(argv[0]).name, *argv[1:]])


class CommandRunner:
    """Ejecuta `npm <args>` en un worktree. `name` da el nombre del log (`<name>-<n>.log`).
    Etapa 12 F3b: con `per_repo` ({repo_short: (comando de stacks.toml, carpeta JUnit o "")}) y `repo_of`, el repo de la tarea decide
    el comando; los repos que no están en el mapa siguen con `npm <npm_args>`."""
    name = "cmd"
    npm_args: tuple[str, ...] = ()

    def __init__(self, logs_dir: Path, timeout_s: float = 900.0, argv: list[str] | None = None,
                 per_repo: dict[str, tuple[str, str]] | None = None, repo_of=None,
                 env_per_repo: dict[str, dict[str, str]] | None = None,
                 prepare_per_repo: dict[str, str] | None = None) -> None:
        self.logs_dir = Path(logs_dir)
        self.timeout_s = timeout_s
        self.argv = argv          # solo pruebas: un comando falso en lugar de npm
        self.per_repo = per_repo or {}
        self.repo_of = repo_of
        self.env_per_repo = env_per_repo or {}          # F6: env del stack (stacks.toml), sin secretos
        self.prepare_per_repo = prepare_per_repo or {}  # proto.1: `prepare` del stack (p. ej. `pnpm contracts`)

    # Worktrees ya preparados, compartido entre BuildRunner y UnitRunner: `prepare` corre una sola vez por worktree (y proceso).
    _prepared: set[str] = set()

    def _prepare_cmd(self, task_id: str) -> str:
        if not self.prepare_per_repo or self.repo_of is None:
            return ""
        return self.prepare_per_repo.get(self.repo_of(task_id), "")

    def _stack(self, task_id: str) -> tuple[str, str] | None:
        if not self.per_repo or self.repo_of is None:
            return None
        return self.per_repo.get(self.repo_of(task_id))

    def _stack_env(self, task_id: str) -> dict[str, str]:
        if not self.env_per_repo or self.repo_of is None:
            return {}
        return dict(self.env_per_repo.get(self.repo_of(task_id), {}))

    def _argv(self) -> list[str]:
        if self.argv:
            return list(self.argv)
        npm = shutil.which("npm")
        if not npm:
            raise FileNotFoundError("npm no está en el PATH")
        return [npm, *self.npm_args]

    def report_path(self, task_id: str) -> Path:
        d = self.logs_dir / task_id
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{self.name}-report-{len(list(d.glob(f'{self.name}-report-*.json'))) + 1}.json"

    async def run(self, worktree: Path, task_id: str, env: dict[str, str] | None = None,
                  report: Path | None = None) -> BuildResult:
        d = self.logs_dir / task_id
        d.mkdir(parents=True, exist_ok=True)
        full_env = build_env({**self._stack_env(task_id), **(env or {})})
        prep = self._prepare_cmd(task_id)
        key = os.path.normcase(os.path.abspath(str(worktree)))
        if prep and key not in CommandRunner._prepared:
            # proto.1: una vez por worktree, tras enlazar node_modules y antes de build/unit. Si falla, ESTE run falla con su salida.
            pargv = stack_argv(prep, worktree)
            plog = d / f"prepare-{len(list(d.glob('prepare-*.log'))) + 1}.log"
            t0 = time.monotonic()
            rc, timed_out, text = await self._spawn(pargv, worktree, full_env, plog)
            if timed_out or rc != 0:
                return BuildResult(ok=False, exit_code=rc, seconds=time.monotonic() - t0, timed_out=timed_out, tail=text[-TAIL_CHARS:],
                                   command=f"{display_command(pargv)} (prepare)", log=str(plog))
            CommandRunner._prepared.add(key)
        stack = self._stack(task_id)
        argv = list(self.argv) if self.argv else (stack_argv(stack[0], worktree) if stack else self._argv())
        junit_dir = Path(worktree) / stack[1] if stack and stack[1] else None
        if junit_dir is not None and junit_dir.is_dir():
            for old in junit_dir.glob("*.xml"):          # resultados de una corrida anterior (salida de build, sin rastrear) no cuentan
                old.unlink()
        log = d / f"{self.name}-{len(list(d.glob(f'{self.name}-*.log'))) + 1}.log"
        t0 = time.monotonic()
        rc, timed_out, text = await self._spawn(argv, worktree, full_env, log)
        return BuildResult(ok=not timed_out and rc == 0, exit_code=rc, seconds=time.monotonic() - t0,
                           timed_out=timed_out, tail=text[-TAIL_CHARS:], command=display_command(argv),
                           log=str(log), report=(parse_junit_dir(junit_dir) if junit_dir is not None else
                                                 parse_playwright_report(report, worktree) if report is not None else None))

    async def _spawn(self, argv: list[str], worktree: Path, env: dict, log: Path) -> tuple[int | None, bool, str]:
        """Ejecuta `argv` sin shell con timeout y cierre del árbol; devuelve (exit code, timeout, salida completa)."""
        timed_out = False
        with open(log, "wb") as fh:
            proc = await asyncio.create_subprocess_exec(*argv, cwd=str(worktree), env=env, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=fh, stderr=asyncio.subprocess.STDOUT, **SPAWN_KW)
            try:
                await asyncio.wait_for(proc.wait(), timeout=self.timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                await kill_tree(proc.pid)
                await proc.wait()
            except asyncio.CancelledError:
                await kill_tree(proc.pid)
                await proc.wait()
                raise
        return proc.returncode, timed_out, log.read_bytes().decode("utf-8", "replace")


class BuildRunner(CommandRunner):
    name = "build"
    npm_args = ("run", "build")


class UnitRunner(CommandRunner):
    name = "unit"
    npm_args = ("test", "--", "--watch=false")


class E2eRunner(CommandRunner):
    name = "e2e"
    npm_args = ("run", "test:e2e")
