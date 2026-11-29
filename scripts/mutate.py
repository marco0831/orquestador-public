"""Mutaciones SIEMPRE contra los módulos que las cubren (9.4c), nunca contra la suite completa.

Uso:  python scripts/mutate.py SPEC.py [--only 1 3] [--strict]

SPEC.py define `MUTS`: una lista de tuplas `(nombre, archivo_relativo, texto_viejo, texto_nuevo, [pruebas])`, donde `pruebas` son nombres de unittest
(`tests.test_x`, `tests.test_x.Clase`, `tests.test_x.Clase.test_y`). Reglas que la herramienta IMPONE:
  - cada mutación declara qué pruebas la cubren (lista no vacía); no se acepta `tests`, `discover` ni la suite entera;
  - como máximo MAX_MODULES módulos distintos por mutación;
  - el texto viejo debe aparecer EXACTAMENTE una vez (si no, no se aplica);
  - el archivo se restaura SIEMPRE (finally) y se comprueba el hash idéntico; se conserva CRLF/LF.
Salida: DETECTADA / SOBREVIVIÓ por mutación. Con --strict, el código de salida es 1 si alguna sobrevive (revisa si es un mutante equivalente).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_MODULES = 8


class SpecError(Exception):
    pass


def modules_of(tests: list[str]) -> set[str]:
    return {".".join(t.split(".")[:2]) for t in tests}


def validate(muts) -> None:
    for i, m in enumerate(muts, 1):
        if len(m) != 5:
            raise SpecError(f"mutación {i}: se esperaba (nombre, archivo, viejo, nuevo, pruebas)")
        name, _, old, new, tests = m
        if not tests:
            raise SpecError(f"{name}: sin pruebas que la cubran (declara los módulos/clases que deben detectarla)")
        for t in tests:
            parts = t.split(".")
            if t in ("tests", "discover") or len(parts) < 2 or parts[0] != "tests":
                raise SpecError(f"{name}: '{t}' no es un módulo/clase/prueba concreto (no se corren mutaciones contra la suite completa)")
        if len(modules_of(tests)) > MAX_MODULES:
            raise SpecError(f"{name}: {len(modules_of(tests))} módulos (máximo {MAX_MODULES}): acota las pruebas que la cubren")
        if old == new:
            raise SpecError(f"{name}: el texto nuevo es igual al viejo")


def drop_bytecode(p: Path) -> None:
    """Borra el .pyc del archivo: con mtime de 1 s de resolución y tamaños iguales, un .pyc viejo podría hacer pasar (o fallar) la prueba con el código EQUIVOCADO."""
    for pyc in (p.parent / "__pycache__").glob(f"{p.stem}.*.pyc"):
        try:
            pyc.unlink()
        except OSError:
            pass


def run_one(root: Path, name: str, rel: str, old: str, new: str, tests: list[str]) -> str:
    p = root / rel
    raw = p.read_bytes()
    orig = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8")
    crlf = "\r\n" in text
    t = text.replace("\r\n", "\n")
    if t.count(old) != 1:
        return f"ANCLA NO ÚNICA ({t.count(old)}): no se aplicó"
    mutated = t.replace(old, new)
    p.write_bytes((mutated.replace("\n", "\r\n") if crlf else mutated).encode("utf-8"))
    drop_bytecode(p)
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", *tests], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        last = [x for x in r.stderr.splitlines() if x.startswith(("FAILED", "OK"))]
        verdict = last[-1] if last else r.stderr[-200:]
        return ("DETECTADA " if r.returncode != 0 else "SOBREVIVIÓ ") + verdict
    finally:
        p.write_bytes(raw)
        drop_bytecode(p)
        if hashlib.sha256(p.read_bytes()).hexdigest() != orig:
            raise RuntimeError(f"{rel} no quedó idéntico tras la mutación '{name}'")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec")
    ap.add_argument("--only", nargs="+", help="números (1-based) de las mutaciones a correr")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    spec = importlib.util.spec_from_file_location("mutation_spec", a.spec)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    try:
        validate(mod.MUTS)
    except SpecError as e:
        print("SPEC INVÁLIDA:", e)
        return 2
    survivors = 0
    for i, (name, rel, old, new, tests) in enumerate(mod.MUTS, 1):
        if a.only and str(i) not in a.only:
            continue
        res = run_one(root, name, rel, old, new, tests)
        survivors += res.startswith(("SOBREVIVIÓ", "ANCLA"))
        print(f"{i} {name}: {res}", flush=True)
    print("archivos restaurados idénticos")
    return 1 if (a.strict and survivors) else 0


if __name__ == "__main__":
    sys.exit(main())
