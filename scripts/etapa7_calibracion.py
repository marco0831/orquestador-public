"""C0 (Fase C): recolector de datos de calibración de las reservas por agente. SOLO LECTURA (abre la base con mode=ro; costo 0, sin LLM).

Por agente real: corridas con costo, máximo, p95, tokens, turnos y duración; y la reserva RECOMENDADA según la regla de la Fase C:
  - menos de MIN_SAMPLES corridas con costo  -> «mantener» (la reserva conservadora actual; la muestra no alcanza)
  - si no                                      -> ceil_0.01(FACTOR x máximo observado)
Solo cuentan los runs de tareas de modo `analysis`/`experiment` (los únicos con agentes REALES; los experimentos de etapas anteriores
corrieron con otros perfiles) con estado ok/denied y costo > 0: los rechazos por límite de tasa no son muestra.
Uso: python scripts/etapa7_calibracion.py [ruta-a-domain.sqlite]
"""
import math
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador import paths  # noqa: E402
from orquestador.config.scheduler import load_scheduler  # noqa: E402

MIN_SAMPLES = 3
FACTOR = 2.0


def percentile(values: list[float], p: float) -> float:
    s = sorted(values)
    k = max(0, math.ceil(p * len(s)) - 1)
    return s[k]


def seconds(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    f = "%Y-%m-%dT%H:%M:%SZ"
    return (datetime.strptime(b, f) - datetime.strptime(a, f)).total_seconds()


def collect(conn: sqlite3.Connection) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT r.agent_name, r.model_alias, r.started_at, r.finished_at, COALESCE(SUM(k.cost_usd), 0), "
        "COALESCE(SUM(k.input_tokens + k.output_tokens + COALESCE(k.cache_read_tokens, 0) + COALESCE(k.cache_creation_tokens, 0)), 0) "
        "FROM runs r JOIN tasks t ON t.id = r.task_id LEFT JOIN costs k ON k.run_id = r.id WHERE r.status IN ('ok', 'denied') "
        "AND t.mode IN ('analysis', 'experiment') "
        "AND r.agent_name IN ('analista', 'ux_validator', 'frontend_implementer', 'code_reviewer') "
        "GROUP BY r.id").fetchall()
    out: dict[str, dict] = {}
    for agent, alias, t0, t1, cost, tokens in rows:
        if cost <= 0:
            continue
        d = out.setdefault(agent, {"alias": alias, "costs": [], "tokens": [], "secs": []})
        d["costs"].append(cost)
        d["tokens"].append(tokens)
        if (s := seconds(t0, t1)) is not None:
            d["secs"].append(s)
    return out


def recommend(costs: list[float], current: float) -> tuple[float, str]:
    if len(costs) < MIN_SAMPLES:
        return current, f"mantener (solo {len(costs)} corrida(s); mínimo {MIN_SAMPLES})"
    new = math.ceil(FACTOR * max(costs) * 100) / 100
    return new, f"{new:.2f} = ceil({FACTOR:g} x máximo {max(costs):.4f})"


def main() -> None:
    db = Path(sys.argv[1]) if len(sys.argv) > 1 else paths.domain_db()
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    spend = load_scheduler(ROOT / "config" / "scheduler.toml").spend
    data = collect(conn)
    conn.close()
    print(f"Base (solo lectura): {db}")
    print(f"{'agente':<22} {'modelo':<7} {'n':>3} {'máx':>8} {'p95':>8} {'tokens máx':>11} {'seg máx':>8}  {'reserva hoy':>11}  recomendación")
    for agent in ("analista", "ux_validator", "frontend_implementer", "code_reviewer"):
        d = data.get(agent)
        if d is None:
            print(f"{agent:<22} {'-':<7} {0:>3}  (sin corridas reales)")
            continue
        cur = spend.reserve_by_agent_usd.get(agent, spend.reserve_usd[d["alias"]])
        _, why = recommend(d["costs"], cur)
        print(f"{agent:<22} {d['alias']:<7} {len(d['costs']):>3} {max(d['costs']):>8.4f} {percentile(d['costs'], 0.95):>8.4f} "
              f"{max(d['tokens']):>11} {max(d['secs'] or [0]):>8.0f}  {cur:>11.2f}  {why}")


if __name__ == "__main__":
    main()
