"""Sonda cruda de `claude -p` para experimentos (sin runner). Uso:
python scripts/probe_raw.py <nombre> <cwd> <prompt|-> [--stdin] -- <flags de claude...>
Guarda stdout/stderr en logs/probes/<nombre>.* y muestra código de salida y duración."""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.paths import logs_dir  # noqa: E402
name, cwd, prompt = sys.argv[1:4]
rest = sys.argv[4:]
use_stdin = "--stdin" in rest
rest = [a for a in rest if a not in ("--stdin", "--")]
cmd = ["claude", "-p"] + ([] if use_stdin else [prompt]) + rest
out = logs_dir() / "probes"
out.mkdir(parents=True, exist_ok=True)
t = time.time()
try:
    r = subprocess.run(cmd, cwd=cwd, input=(prompt if use_stdin else None), text=True,
                       encoding="utf-8", capture_output=True, timeout=120)
    code, so, se = r.returncode, r.stdout, r.stderr
except subprocess.TimeoutExpired as e:
    code, so, se = "TIMEOUT", (e.stdout or ""), (e.stderr or "")
(out / f"{name}.stdout.jsonl").write_text(so or "", encoding="utf-8")
(out / f"{name}.stderr.txt").write_text(se or "", encoding="utf-8")
print(f"[{name}] exit={code} dur={time.time()-t:.1f}s stdout={len(so or '')}B stderr={len(se or '')}B")
print("stderr:", (se or "")[:300].replace("\n", " | "))
