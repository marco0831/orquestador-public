"""`claude` falso para pruebas. Modo por FAKE_MODE: ok | deny | hang. Si FAKE_DUMP está definido, vuelca su
argv y el contenido del archivo de contexto (--append-system-prompt-file) tal como existía MIENTRAS corría.

Guion de agentes (FAKE_SCRIPT = ruta de un JSON): {"<agente>": [ {...respuesta 1...}, {...respuesta 2...} ]}. El agente se identifica por
las propiedades del `--json-schema` (analista: approach; code_reviewer: rules_checked; frontend_implementer: files_touched;
ux_validator: findings+verdict). Cada respuesta admite: "output" (objeto -> structured_output), "raw" (texto como `result`),
"writes" ([{"path","content"}] escritos relativos al cwd, como si el agente editara), "cost" (USD), "denials" (nombres de herramientas
denegadas), "status" ("error": termina con exit 1), "rate_limit" ("event" | "http" | "text" | "stderr": simula un rechazo por
límite de tasa y termina con exit 1; con una lista de pasos se rechaza N veces y luego responde).
FAKE_DELAY_S = segundos de espera antes de responder. FAKE_BARRIER_DIR + FAKE_BARRIER_N (+ FAKE_BARRIER_TIMEOUT_S) = barrera: espera a que N procesos estén en vuelo a la vez (runs simultáneos). FAKE_RL_KIND + FAKE_RL_FAILS + FAKE_RL_COUNTER = sin guion, los primeros N
lanzamientos son rechazados (contador en el archivo indicado). Si FAKE_DUMP_DIR está definido, vuelca `<agente>-<n>.json` con el argv de cada llamada."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PROMPT = sys.stdin.buffer.read().decode("utf-8", "replace")     # el runner escribe el prompt en UTF-8
mode = os.environ.get("FAKE_MODE", "ok")

if os.environ.get("FAKE_DUMP"):
    argv = sys.argv[1:]
    ctx = None
    if "--append-system-prompt-file" in argv:
        p = argv[argv.index("--append-system-prompt-file") + 1]
        ok = os.path.exists(p)
        ctx = {"path": p, "exists": ok, "content": Path(p).read_text(encoding="utf-8") if ok else None}
    Path(os.environ["FAKE_DUMP"]).write_text(json.dumps({"argv": argv, "ctx": ctx}), encoding="utf-8")


def emit(o):
    print(json.dumps(o), flush=True)


def identify(argv):
    if "--json-schema" not in argv:
        return None
    props = set(json.loads(argv[argv.index("--json-schema") + 1]).get("properties", {}))
    # Etapa 12: el agente de backend comparte contrato con su par de front; se distingue por su Bash exacto de Gradle.
    gradle = "--allowedTools" in argv and "gradlew" in argv[argv.index("--allowedTools") + 1]
    if {"files", "symbols"} <= props:
        return "explorador"
    if "approach" in props:
        return "analista"
    if "rules_checked" in props:
        return "code_reviewer"
    devops = "--allowedTools" in argv and "Dockerfile" in argv[argv.index("--allowedTools") + 1]     # Etapa 12 F4: mismo contrato
    if "files_touched" in props:
        return "devops" if devops else "backend_implementer" if gradle else "frontend_implementer"
    if "specs_added" in props:
        return "backend_unit_tester" if gradle else "unit_tester"
    if "e2e_files_added" in props:
        return "e2e_tester"
    if {"findings", "verdict"} <= props:
        return "ux_validator"
    return None


emit({"type": "system", "subtype": "init", "session_id": "s", "model": "claude-haiku-5-5"})
if os.environ.get("FAKE_DELAY_S"):
    time.sleep(float(os.environ["FAKE_DELAY_S"]))
if os.environ.get("FAKE_BARRIER_DIR"):
    # Barrera: cada proceso deja una marca y espera a que haya FAKE_BARRIER_N marcas (= N runs EN VUELO a la vez). Sin retardos arbitrarios:
    # si el orquestador serializara los runs, la espera vencería (FAKE_BARRIER_TIMEOUT_S) y la prueba de solape fallaría.
    _d = Path(os.environ["FAKE_BARRIER_DIR"])
    _d.mkdir(parents=True, exist_ok=True)
    (_d / f"{os.getpid()}").write_text("")
    _need, _end = int(os.environ.get("FAKE_BARRIER_N", "2")), time.time() + float(os.environ.get("FAKE_BARRIER_TIMEOUT_S", "20"))
    while len(list(_d.iterdir())) < _need and time.time() < _end:
        time.sleep(0.02)


def rate_limited(kind):
    """Un rechazo por límite de tasa, en la forma pedida, y exit 1."""
    if kind == "event":
        emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1794728400,
                                                              "rateLimitType": "five_hour"}, "session_id": "s"})
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Request failed",
              "session_id": "s", "total_cost_usd": 0.0, "modelUsage": {}, "num_turns": 0, "permission_denials": []})
    elif kind == "http":
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "api_error_status": 429,
              "result": "API Error: Request rejected", "session_id": "s", "total_cost_usd": 0.0, "modelUsage": {},
              "num_turns": 0, "permission_denials": []})
    elif kind == "text":
        emit({"type": "result", "subtype": "success", "is_error": True, "result": "5-hour limit reached - resets 3pm",
              "session_id": "s", "total_cost_usd": 0.0, "modelUsage": {}, "num_turns": 1, "permission_denials": []})
    else:                                                   # stderr: sin resultado, el aviso sale por stderr
        print("Error: usage limit reached, try again later", file=sys.stderr, flush=True)
    sys.exit(1)


if os.environ.get("FAKE_RL_COUNTER"):
    cp = Path(os.environ["FAKE_RL_COUNTER"])
    k = int(cp.read_text()) if cp.exists() else 0
    cp.write_text(str(k + 1))
    if k < int(os.environ.get("FAKE_RL_FAILS", "0")):
        rate_limited(os.environ.get("FAKE_RL_KIND", "event"))
if mode == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    Path(os.environ["FAKE_PIDFILE"]).write_text(f"{os.getpid()},{child.pid}")
    time.sleep(600)

script_path = os.environ.get("FAKE_SCRIPT")
if script_path:
    agent = identify(sys.argv[1:])
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    counter = Path(script_path + f".{agent}.n")
    n = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(n + 1))
    steps = script.get(agent) or []
    if agent == "explorador" and not steps:      # ADR 0038: sin guion, el explorador no señala nada y no cuesta (no altera las pruebas previas)
        steps = [{"output": {"files": [], "symbols": [], "open_questions": [], "notes": ""}, "cost": 0.0}]
    step = steps[min(n, len(steps) - 1)] if steps else {}
    if os.environ.get("FAKE_DUMP_DIR"):
        d = Path(os.environ["FAKE_DUMP_DIR"])
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{agent}-{n + 1}.json").write_text(
            json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "agent": agent, "prompt": PROMPT}), encoding="utf-8")
    if step.get("rate_limit"):
        rate_limited(step["rate_limit"])
    for w in step.get("writes", []):
        target = Path(w["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(w["content"], encoding="utf-8")
    for d in step.get("deletes", []):                     # borrados (el agente elimina un archivo existente)
        try:
            Path(d).unlink()
        except FileNotFoundError:
            pass
    cost = step.get("cost", 0.0123)
    model = "claude-sonnet-5-5"
    usage = {model: {"inputTokens": 2, "outputTokens": 4, "cacheReadInputTokens": 7, "cacheCreationInputTokens": 9, "costUSD": cost}}
    ev = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "total_cost_usd": cost,
          "modelUsage": usage, "num_turns": 3,
          "permission_denials": [{"tool_name": x} for x in step.get("denials", [])]}
    if "output" in step:
        ev["structured_output"] = step["output"]
        ev["result"] = json.dumps(step["output"])
    else:
        ev["result"] = step.get("raw", "ok")
    emit(ev)
    sys.exit(1 if step.get("status") == "error" else 0)

usage = {"claude-haiku-5-5": {"inputTokens": 2, "outputTokens": 4, "cacheReadInputTokens": 7,
                              "cacheCreationInputTokens": 9, "costUSD": 0.0123}}
emit({"type": "result", "subtype": "success", "is_error": False, "result": "ok",
      "session_id": "s", "total_cost_usd": 0.0123, "modelUsage": usage, "num_turns": 1,
      "permission_denials": [{"tool_name": "Write"}] if mode == "deny" else []})
