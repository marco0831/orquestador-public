"""Errores de la integración con Jira (Etapa 9b). Todos son OrchestratorError: la CLI los muestra sin traza."""
from __future__ import annotations

from ..errors import OrchestratorError

AUTH_MSG = "token inválido, caducado o sin alcance"
IDENTITY_MSG = ("identidad no verificada (Jira respondió como anónimo o con otra cuenta): "
                "revisa token, alcances (lectura de usuario e issues) o api_base")


class JiraError(OrchestratorError):
    """Fallo al hablar con Jira o al construir el requerimiento."""


class JiraAuthError(JiraError):
    """401/403 o falta el token: no se hace nada más."""


class JiraIdentityError(JiraError):
    """/myself no devuelve la cuenta esperada (anónimo, otra cuenta o sin alcance de lectura de usuario)."""


class JiraBlocked(JiraError):
    """Petición rechazada por el JiraGuard (no está en la lista permitida)."""
