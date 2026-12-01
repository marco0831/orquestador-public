"""Construcción segura del argv de `claude -p`."""
from __future__ import annotations

from pathlib import Path

from ..config.models import HARD_ALIASES, HARD_EFFORTS, _check_effort, _check_model
from ..errors import ConfigError
from .spec import LaunchSpec

FORBIDDEN_FLAGS = (
    "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
    "--bare", "--max-turns",
)
FORBIDDEN_PERMISSION_MODES = ("bypassPermissions", "auto")

# Etapa 11 / S11 (2.1.326, docs/etapa11-fase0.md): `--tools ""` deja solo StructuredOutput (la salida de --json-schema). Una lista negra
# SOLA no basta (variante A2: quedaron 16 herramientas no integradas y el modelo usó ToolSearch para cargar Read); por eso va como
# SEGUNDA capa junto con `--tools ""`, nunca en su lugar.
CONTEXT_ONLY_DENY = (
    "Bash", "PowerShell", "Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Grep", "Glob", "LS", "WebFetch", "WebSearch",
    "Task", "Agent", "TodoWrite", "Skill", "SlashCommand", "BashOutput", "KillShell", "ExitPlanMode",
    "ToolSearch", "CronCreate", "CronDelete", "CronList", "DesignSync", "EnterWorktree", "ExitWorktree", "ListAgents",
    "PublishPlugin", "PushNotification", "RemoteTrigger", "ReportFindings", "ScheduleWakeup", "SendMessage",
    "ShareOnboardingGuide", "Workflow",
)


# Presupuestos de CONTEXTO (caracteres), no límites de línea de comandos: el runner entrega el contexto por
# archivo (--append-system-prompt-file, verificado en 2.1.311). Medido: inline pasa con 31 000 caracteres y
# falla con 32 500 (WinError 206), de ahí INLINE_LIMIT_CHARS para quien llame a build_command sin archivo.
# 20 000 (antes 12 000): el AGENTS.md del kit de prototipos (Kit 0.6.0) mide 12 911 y sigue creciendo;
# cabe holgado en CONTEXT_BUDGET_CHARS, donde la memoria es lo que se recorta.
MAX_AGENTS_MD_CHARS = 20_000
CONTEXT_BUDGET_CHARS = 40_000
INLINE_LIMIT_CHARS = 28_000
TRUNCATION_NOTICE = "\n(memoria truncada por presupuesto de contexto)\n"


def compose_append_prompt(spec: LaunchSpec) -> str | None:
    """Registro + AGENTS.md del cwd (Claude Code no lo carga solo, S4) + memoria seleccionada.

    El registro y el AGENTS.md nunca se truncan (si no caben en el presupuesto, error); la memoria se recorta
    con aviso explícito para ajustarse a lo que queda del presupuesto.
    """
    parts = [spec.append_system_prompt] if spec.append_system_prompt else []
    agents_md = spec.cwd / "AGENTS.md"
    if spec.inject_agents_md and agents_md.is_file():
        text = agents_md.read_text(encoding="utf-8")
        if len(text) > MAX_AGENTS_MD_CHARS:
            raise ConfigError(f"{agents_md} excede {MAX_AGENTS_MD_CHARS} caracteres; no se trunca")
        parts.append("## AGENTS.md del repositorio (inyectado por el orquestador)\n\n" + text)
    fixed = "\n\n".join(parts)
    if len(fixed) > CONTEXT_BUDGET_CHARS:
        raise ConfigError(f"registro + AGENTS.md ({len(fixed)}) exceden el presupuesto de contexto "
                          f"({CONTEXT_BUDGET_CHARS}); no se truncan")
    if spec.memory_context:
        room = CONTEXT_BUDGET_CHARS - len(fixed) - 2
        mem = spec.memory_context
        if len(mem) > room:
            cut = mem[: max(0, room - len(TRUNCATION_NOTICE))]
            nl = cut.rfind("\n")
            mem = (cut[:nl] if nl > 0 else "") + TRUNCATION_NOTICE if room > len(TRUNCATION_NOTICE) + 200 else ""
        if mem:
            parts.append(mem)
    return "\n\n".join(parts) if parts else None


def build_command(spec: LaunchSpec, claude_path: str, prompt_file: Path | None = None) -> list[str]:
    _check_model(spec.model_alias, spec.agent_name)
    _check_effort(spec.effort, spec.agent_name)
    if spec.model_alias not in HARD_ALIASES:
        raise ConfigError(f"Alias no permitido: {spec.model_alias}")
    if spec.effort not in HARD_EFFORTS:
        raise ConfigError(f"Effort no permitido: {spec.effort}")
    if spec.omit_model and spec.experiment != "S5":
        raise ConfigError("--model explícito siempre; solo S5 puede omitirlo")
    if spec.context_only:
        if spec.tools or spec.allowed_tools:
            raise ConfigError("context_only: tools y allowed_tools deben estar vacíos (el agente no tiene herramientas)")
    elif not spec.tools or not spec.allowed_tools:
        # --tools y --allowedTools siempre juntos (con "" no se pasaría nada útil). Solo context_only va sin herramientas.
        raise ConfigError("Se requieren --tools y --allowedTools no vacíos")

    argv = [claude_path, "-p"]
    if spec.prompt_via == "arg":
        argv.append(spec.prompt)
    if not spec.omit_model:
        argv += ["--model", spec.model_alias]
    argv += ["--effort", spec.effort, "--output-format", "stream-json"]
    if spec.verbose:
        argv.append("--verbose")
    argv += ["--session-id", spec.session_id]
    if spec.context_only:
        argv += ["--tools", ""]                              # sin --allowedTools: no hay nada que autoaprobar
    else:
        argv += ["--tools", ",".join(spec.tools)]
        argv += ["--allowedTools", ",".join(spec.allowed_tools)]
    disallowed = list(dict.fromkeys([*spec.disallowed_tools, *(CONTEXT_ONLY_DENY if spec.context_only else ())]))
    if disallowed:
        argv += ["--disallowedTools", ",".join(disallowed)]
    if spec.restricted:
        argv.append("--restricted")
    argv += ["--permission-mode", "dontAsk", "--permission-prompts", "none"]
    if spec.setting_sources is not None:
        argv += ["--setting-sources", spec.setting_sources]
    pfile = prompt_file or spec.append_system_prompt_file
    if pfile is not None:
        argv += ["--append-system-prompt-file", str(pfile)]
    else:
        append = compose_append_prompt(spec)
        if append:
            if len(append) > INLINE_LIMIT_CHARS:
                raise ConfigError(f"el contexto ({len(append)} caracteres) excede el límite de línea de "
                                  f"comandos ({INLINE_LIMIT_CHARS}); entrégalo por archivo (ClaudeRunner lo hace)")
            argv += ["--append-system-prompt", append]
    if spec.strict_mcp_config:
        argv.append("--strict-mcp-config")
    if spec.disable_slash_commands:
        argv.append("--disable-slash-commands")
    if spec.exclude_dynamic_sections:
        argv.append("--exclude-dynamic-system-prompt-sections")
    if spec.json_schema:
        argv += ["--json-schema", spec.json_schema]
    if spec.max_budget_usd is not None:
        argv += ["--max-budget-usd", f"{spec.max_budget_usd:.4f}"]
    if spec.no_session_persistence:
        argv.append("--no-session-persistence")

    assert not any(f in argv for f in FORBIDDEN_FLAGS)
    return argv
