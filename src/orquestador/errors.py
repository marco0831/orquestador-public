class OrchestratorError(Exception):
    """Base de los errores del orquestador."""


class GateError(OrchestratorError):
    """Una decisión de gate no se puede registrar (ya decidida, hash distinto, base ocupada, evidencia no confiable…)."""


class ConfigError(OrchestratorError):
    """Configuración inválida."""


class ForbiddenModelError(ConfigError):
    """Alias o modelo prohibido (p. ej. fable)."""


class ForbiddenEffortError(ConfigError):
    """Effort prohibido (high, xhigh, max)."""


class ClaudeVersionMismatchError(OrchestratorError):
    """La versión de `claude` no coincide con validated_version de runner.toml."""


class LangSmithEnabledError(OrchestratorError):
    """Hay variables de LangSmith/LangChain tracing definidas."""
