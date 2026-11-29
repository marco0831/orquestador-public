"""Ejecutor de agentes reales: LaunchSpec con el perfil de permisos + contexto de memoria, contrato validado y reintento acotado.

El orquestador nunca confía en el texto del agente: la salida debe cumplir su contrato pydantic (`structured_output`, o `result_text`
como JSON) y, si el llamador lo pide, una validación adicional contra el repo. Un fallo del proceso (error, timeout, cancelado) lanza
`AgentFailed`; una salida inválida lanza `ContractViolation` tras agotar los reintentos (cada intento es un run con su costo).
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError

from ..config.limits import LimitsConfig
from ..errors import OrchestratorError
from ..graph.specs import AgentSpecFactory
from ..runner.runner import ClaudeRunner
from ..runner.stream import StreamResult
from .contracts import CONTRACTS, ContractViolation, schema_for
from .prompts import load_system_prompt


class AgentFailed(OrchestratorError):
    def __init__(self, agent: str, status: str, detail: str) -> None:
        self.agent, self.status = agent, status
        super().__init__(f"el agente {agent} terminó con estado '{status}': {detail}")


@dataclass
class AgentCall:
    output: BaseModel
    run_id: str
    status: str
    cost_usd: float
    turns: int | None
    denials: list[str] = field(default_factory=list)

    def meta(self) -> dict:
        """Evidencia del run que acompaña a la salida en el estado (la ve la persona en el gate)."""
        return {"run_id": self.run_id, "status": self.status, "cost_usd": round(self.cost_usd, 5), "turns": self.turns,
                "denials": self.denials}


def parse_contract(result: StreamResult, contract: type[BaseModel]) -> BaseModel:
    raw = result.structured_output
    if raw is None:
        text = (result.result_text or "").strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            raw = json.loads(text)
        except ValueError as e:
            raise ContractViolation("el agente no devolvió salida estructurada ni un JSON en su resultado") from e
    try:
        return contract.model_validate(raw)
    except ValidationError as e:
        errs = "; ".join(f"{'.'.join(str(x) for x in err['loc']) or '(raíz)'}: {err['msg']}" for err in e.errors()[:8])
        raise ContractViolation(f"la salida no cumple el contrato {contract.__name__}: {errs}") from e


class AgentExecutor:
    def __init__(self, runner: ClaudeRunner, factory: AgentSpecFactory, limits: LimitsConfig, prompts_dir: Path,
                 conn: sqlite3.Connection) -> None:
        self.runner = runner
        self.factory = factory
        self.limits = limits
        self.prompts_dir = Path(prompts_dir)
        self.conn = conn

    def _attempt_no(self, task_id: str, agent: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM runs WHERE task_id=? AND agent_name=?", (task_id, agent)).fetchone()[0] + 1

    async def run(self, agent: str, *, task_id: str, repo_short: str, prompt: str, cwd: Path,
                  plan_files: list[str] | tuple[str, ...] = (), keywords: list[str] | tuple[str, ...] = (),
                  validate: Callable[[BaseModel], None] | None = None, extra_env: dict[str, str] | None = None) -> AgentCall:
        contract = CONTRACTS[agent]
        lim = self.limits.agents[agent]
        schema = json.dumps(schema_for(contract), ensure_ascii=False)
        system = load_system_prompt(self.prompts_dir, agent)
        err: str | None = None
        last: ContractViolation | None = None
        for _ in range(self.limits.policy.contract_retries + 1):
            p = prompt if err is None else (
                f"{prompt}\n\n## Tu respuesta anterior NO cumplió el contrato\n{err}\n"
                "Corrígela y responde SOLO con el JSON válido que describe el esquema.")
            spec = self.factory.make(
                agent, task_id=task_id, repo_short=repo_short, prompt=p, cwd=Path(cwd), plan_files=list(plan_files),
                keywords=list(keywords), json_schema=schema, append_system_prompt=system, timeout_s=lim.timeout_s,
                max_budget_usd=lim.max_budget_usd, setting_sources="project", extra_env=dict(extra_env or {}))
            outcome = await self.runner.run(spec, attempt=self._attempt_no(task_id, agent))
            denials = [str(d.get("tool_name")) for d in outcome.result.permission_denials]
            if outcome.status in ("error", "timeout", "cancelled"):
                raise AgentFailed(agent, outcome.status, f"exit={outcome.exit_code}; {outcome.result.result_text or ''}"[:300])
            try:
                out = parse_contract(outcome.result, contract)
                if validate is not None:
                    validate(out)
            except ContractViolation as e:
                err, last = str(e), e
                continue
            return AgentCall(out, outcome.run_id, outcome.status, outcome.cost_usd, outcome.result.num_turns, denials)
        assert last is not None
        raise last
