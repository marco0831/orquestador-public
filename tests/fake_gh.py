"""`gh` FALSO para las pruebas de la publicación (9.6). NUNCA toca GitHub: solo registra y simula.

Control por entorno: FAKE_GH_DIR (obligatorio: carpeta de estado), FAKE_GH_LOGIN (cuenta que dice ser; por defecto orq-test-bot), FAKE_GH_CREATE_FAIL=1 (el
`pr create` falla), FAKE_GH_LIST_FAIL=1 (el `pr list` falla: un error que NO es «sin PR»), FAKE_GH_EXISTING=draft|open|merged (ya hay un PR de la rama),
FAKE_GH_MANY=1 (ya hay DOS PR de la rama),
FAKE_GH_NONDRAFT=1 (el PR «creado» queda como NO borrador aunque se pida --draft: para probar la verificación posterior).
Registra cada invocación en `calls.jsonl` ({argv, has_token, token, leaked}) y los PR «creados» en `prs.json`; guarda el cuerpo recibido en `body-<n>.md`.
Solo entiende las tres formas de argv que permite el GhGuard (`api user`, `pr list`, `pr create`); cualquier otra (incluido `pr view`) sale con código 2.
"""
import json
import os
import sys
from pathlib import Path

d = Path(os.environ["FAKE_GH_DIR"])
d.mkdir(parents=True, exist_ok=True)
argv = sys.argv[1:]
ALLOWED_ENV = {"GH_TOKEN", "GH_PROMPT_DISABLED", "GH_NO_UPDATE_NOTIFIER", "GH_NO_EXTENSION_UPDATE_NOTIFIER"}
with open(d / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "has_token": "GH_TOKEN" in os.environ, "token": os.environ.get("GH_TOKEN"),
                        "leaked": sorted(k for k in os.environ if k.upper().startswith(("GH_", "GITHUB_")) and k not in ALLOWED_ENV)}) + "\n")
prs_path = d / "prs.json"
prs = json.loads(prs_path.read_text(encoding="utf-8")) if prs_path.exists() else []


def flag(name):
    return argv[argv.index(name) + 1]


if argv == ["api", "user", "--jq", ".login"]:
    print(os.environ.get("FAKE_GH_LOGIN", "orq-test-bot"))
elif argv[:2] == ["pr", "list"]:
    slug, branch = flag("--repo"), flag("--head")
    if os.environ.get("FAKE_GH_LIST_FAIL"):
        print("HTTP 502: error de red simulado", file=sys.stderr)
        sys.exit(1)
    found = [p for p in prs if p["headRefName"] == branch and p["slug"] == slug]
    if not found and os.environ.get("FAKE_GH_EXISTING"):
        kind = os.environ["FAKE_GH_EXISTING"]
        found = [{"slug": slug, "number": 7, "url": f"https://github.example.invalid/{slug}/pull/7", "state": "MERGED" if kind == "merged" else "OPEN",
                  "isDraft": kind == "draft", "baseRefName": "dev", "headRefName": branch}]
    if os.environ.get("FAKE_GH_MANY") and found:
        found = found + [{**found[0], "number": found[0]["number"] + 1, "url": found[0]["url"] + "-bis"}]
    elif os.environ.get("FAKE_GH_MANY"):
        found = [{"slug": slug, "number": n, "url": f"https://github.example.invalid/{slug}/pull/{n}", "state": "OPEN", "isDraft": True, "baseRefName": "dev",
                  "headRefName": branch} for n in (7, 8)]
    print(json.dumps([{k: p[k] for k in ("number", "url", "isDraft", "state", "headRefName")} for p in found]))        # [] = sin PR (no es un error)
elif argv[:2] == ["pr", "create"]:
    if os.environ.get("FAKE_GH_CREATE_FAIL"):
        print("GraphQL: error simulado al crear el PR", file=sys.stderr)
        sys.exit(1)
    n = len(prs) + 1
    slug = flag("--repo")
    url = f"https://github.example.invalid/{slug}/pull/{n}"
    (d / f"body-{n}.md").write_bytes(Path(flag("--body-file")).read_bytes())
    prs.append({"slug": slug, "number": n, "url": url, "state": "OPEN", "isDraft": "--draft" in argv and not os.environ.get("FAKE_GH_NONDRAFT"), "baseRefName": flag("--base"),
                "headRefName": flag("--head"), "title": flag("--title")})
    prs_path.write_text(json.dumps(prs), encoding="utf-8")
    print(url)
else:
    print("fake gh: comando no esperado", file=sys.stderr)
    sys.exit(2)
