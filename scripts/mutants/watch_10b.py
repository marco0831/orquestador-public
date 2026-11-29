"""Mutaciones de 10b (watch). Cada una debe romper al menos una prueba de `tests.test_scheduler`.

Uso (desde la raíz del repo, con el venv activo):
  .venv\\Scripts\\python scripts\\mutants\\watch_10b.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHED = ROOT / "src" / "orquestador" / "scheduler.py"
TESTS = "tests.test_scheduler.SchedulerTests.test_watch_resumes_after_gate_without_a_second_run"


def run_test() -> int:
    return subprocess.call([sys.executable, "-m", "unittest", TESTS], cwd=ROOT)


def main() -> int:
    original = SCHED.read_text(encoding="utf-8")
    # Quitar la espera en idle: el watch sale en waiting_gate y el test no llega a `done` en un solo run.
    mutant = original.replace(
        "if self.watch and self._awaiting_human():\n"
        "                    await self._flush_notifications()\n"
        "                    await asyncio.sleep(self.watch_poll_s)\n"
        "                    continue\n",
        "if False and self.watch and self._awaiting_human():\n"
        "                    await self._flush_notifications()\n"
        "                    await asyncio.sleep(self.watch_poll_s)\n"
        "                    continue\n",
    )
    if mutant == original:
        print("FALLA: no se encontró el bloque watch para mutar")
        return 2
    try:
        SCHED.write_text(mutant, encoding="utf-8")
        code = run_test()
        print("mutación watch-sin-espera:", "DETECTADA" if code else "NO DETECTADA (la prueba pasó)")
        return 0 if code else 1
    finally:
        SCHED.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
