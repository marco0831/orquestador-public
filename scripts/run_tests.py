"""Ejecutor de la suite de pruebas (9.4c): completa en PARALELO, rápida para desarrollo, o serial. No cambia ninguna prueba ni ningún comportamiento.

Uso (desde la raíz del repo, con el venv):
  python scripts/run_tests.py                 # suite COMPLETA en paralelo (N = min(núcleos - 1, 8)). Es la que se corre al cierre de cada sub-etapa
  python scripts/run_tests.py --fast          # suite RÁPIDA: módulos afectados por los archivos cambiados (git) + un núcleo mínimo de humo
  python scripts/run_tests.py --fast --files src/orquestador/notify.py   # idem, indicando los archivos a mano
  python scripts/run_tests.py --fast --list   # solo muestra qué módulos correría
  python scripts/run_tests.py --serial        # todo en un proceso (equivale a `unittest discover`, con el mismo informe)
  python scripts/run_tests.py tests.test_graph tests.test_scheduler      # módulos concretos
  python scripts/run_tests.py -j 4 --update-weights                      # registra los tiempos por clase (ordena el reparto)

Cómo se paraleliza (la unidad es la CLASE de pruebas: no hay fixtures de módulo). Cada proceso trabajador tiene su PROPIO %TEMP%/TMP, su PROPIO
ORQUESTADOR_HOME (red de seguridad: ninguna prueba puede tocar la base real) y su PROPIO rango de puertos (`ORQ_TEST_PORT_BASE`). Los grupos que no se
pueden aislar (`tests/suite_serial.json`) corren al final, en serie. Al terminar se verifica que (pruebas ejecutadas) == (pruebas descubiertas) y
que no quedó ninguna carpeta `orq-*` en %TEMP%.

La suite rápida NO prueba nada por sí sola: mapea archivo -> módulos (imports directos de las pruebas y de sus ayudantes + `tests/fast_map.json` +
búsqueda del nombre del archivo en las pruebas). La COMPLETA se corre al cierre de cada sub-etapa.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures as cf
import io
import json
import multiprocessing as mp
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_DEFAULT_WORKERS = 8                # medido (12 núcleos): j=6 332 s, j=8 274 s, j=11 280-297 s; a partir de ~8 la crea-procesos (git, antivirus) satura
SPLIT_S = 20.0                         # una clase con más de estos segundos (según tests/suite_weights.json) se reparte POR MÉTODO si no tiene setUpClass
PORT_START = 30000                      # rango por trabajador: 30000 + 100 * k (la config real, 4400-4499, queda libre)


def rmtree_force(p: Path) -> None:
    def onexc(func, path, exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError as e:
            print(f"AVISO: no se pudo borrar {path}: {e}", file=sys.stderr)
    shutil.rmtree(p, onexc=onexc)


# ---- descubrimiento -----------------------------------------------------------------------------------------------------
def test_modules(root: Path) -> list[str]:
    return sorted(f"tests.{p.stem}" for p in (root / "tests").glob("test_*.py"))


def flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flatten(t)
        else:
            yield t


def _splittable(cls) -> bool:
    """Los métodos de la clase son independientes: no hay fixtures de clase que repetir por unidad."""
    return (getattr(cls.setUpClass, "__func__", None) is unittest.TestCase.setUpClass.__func__
            and getattr(cls.tearDownClass, "__func__", None) is unittest.TestCase.tearDownClass.__func__)


def unit_key(u: tuple) -> str:
    return f"{u[0]}.{u[1]}" + (f".{u[2]}" if u[2] else "")


def units_of(modules: list[str], weights: dict | None = None) -> tuple[list[tuple[str, str, str | None]], int]:
    """[(módulo, clase, método|None)] y el total de pruebas descubiertas. Misma noción que `unittest discover`: lo que cargue cada módulo.
    Una clase pesada (> SPLIT_S) y sin fixtures de clase se reparte por método para que ninguna ruta crítica la mande."""
    weights = weights or {}
    loader = unittest.defaultTestLoader
    groups: dict[tuple[str, str], list] = {}
    total = 0
    for m in modules:
        for t in flatten(loader.loadTestsFromName(m)):
            groups.setdefault((m, type(t).__name__), []).append(t)
            total += 1
    units: list[tuple[str, str, str | None]] = []
    for (m, c), tests in sorted(groups.items()):
        heavy = weights.get(f"{m}.{c}", 0.0) > SPLIT_S or sum(w for k, w in weights.items() if k.startswith(f"{m}.{c}.")) > SPLIT_S
        if heavy and len(tests) > 1 and _splittable(type(tests[0])):
            units += [(m, c, t._testMethodName) for t in tests]
        else:
            units.append((m, c, None))
    return units, total


# ---- trabajadores -------------------------------------------------------------------------------------------------------
def _init_worker(base: str, root: str) -> None:
    idx = mp.current_process()._identity[0]
    wdir = Path(base) / f"w{idx}"
    (wdir / "tmp").mkdir(parents=True, exist_ok=True)
    (wdir / "home").mkdir(parents=True, exist_ok=True)
    for k in ("TEMP", "TMP", "TMPDIR"):
        os.environ[k] = str(wdir / "tmp")
    tempfile.tempdir = str(wdir / "tmp")
    os.environ["ORQUESTADOR_HOME"] = str(wdir / "home")
    os.environ["ORQ_TEST_PORT_BASE"] = str(PORT_START + 100 * idx)
    os.environ["ORQ_TEST_WORKER"] = str(idx)
    for p in (str(Path(root) / "src"), root):
        if p not in sys.path:
            sys.path.insert(0, p)
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")        # el ruido de las pruebas no mezcla las salidas de los trabajadores


class _Timed(unittest.TextTestResult):
    def startTest(self, test):
        self._t0 = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        self.times = getattr(self, "times", [])
        self.times.append((test.id(), time.perf_counter() - self._t0))


def run_unit(module: str, cls: str, method: str | None = None) -> dict:
    """Corre las pruebas de UNA clase de UN módulo (o de UN método). Devuelve datos simples (se envían entre procesos)."""
    t0 = time.perf_counter()
    tests = [t for t in flatten(unittest.defaultTestLoader.loadTestsFromName(module))
             if type(t).__name__ == cls and (method is None or t._testMethodName == method)]
    res = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0, resultclass=_Timed).run(unittest.TestSuite(tests))
    return {"module": module, "cls": cls, "method": method, "n": res.testsRun, "skipped": len(res.skipped), "secs": time.perf_counter() - t0,
            "failures": [(t.id(), tb) for t, tb in res.failures], "errors": [(t.id(), tb) for t, tb in res.errors],
            "unexpected": [t.id() for t in res.unexpectedSuccesses], "times": getattr(res, "times", []),
            "worker": os.environ.get("ORQ_TEST_WORKER", "0")}


# ---- ejecución ----------------------------------------------------------------------------------------------------------
def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def run_units(units, workers: int, root: Path) -> list[dict]:
    weights = load_json(root / "tests" / "suite_weights.json", {})
    units = sorted(units, key=lambda u: -weights.get(unit_key(u), weights.get(f"{u[0]}.{u[1]}", 2.0) / (1 if u[2] is None else 8)))   # más pesadas primero
    out: list[dict] = []
    if workers <= 1:
        for u in units:
            out.append(run_unit(*u))
        return out
    base = Path(tempfile.mkdtemp(prefix="orq-par-"))
    try:
        ctx = mp.get_context("spawn")
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=_init_worker, initargs=(str(base), str(root))) as ex:
            futs = {ex.submit(run_unit, *u): u for u in units}
            for f in cf.as_completed(futs):
                try:
                    r = f.result()
                except Exception as e:  # noqa: BLE001 - un trabajador muerto cuenta como fallo de TODA la clase
                    m, c, meth = futs[f]
                    r = {"module": m, "cls": c, "method": meth, "n": 0, "skipped": 0, "secs": 0.0, "failures": [], "worker": "?",
                         "errors": [(f"{m}.{c}" + (f".{meth}" if meth else ""), f"el trabajador murió: {e!r}")], "unexpected": [], "times": []}
                out.append(r)
                if r["failures"] or r["errors"]:
                    print(f"  FALLÓ {r['module']}.{r['cls']}{'.' + r['method'] if r.get('method') else ''} ({len(r['failures'])} fallos, {len(r['errors'])} errores)", flush=True)
    finally:
        rmtree_force(base)
    return out


def report(results: list[dict], expected: int, wall: float, slowest: int = 10) -> int:
    ran = sum(r["n"] for r in results)
    skipped = sum(r["skipped"] for r in results)
    fails = [x for r in results for x in r["failures"]]
    errs = [x for r in results for x in r["errors"]]
    unexp = [x for r in results for x in r["unexpected"]]
    for tid, tb in fails:
        print("=" * 70 + f"\nFAIL: {tid}\n{tb}")
    for tid, tb in errs:
        print("=" * 70 + f"\nERROR: {tid}\n{tb}")
    times = sorted((t for r in results for t in r["times"]), key=lambda x: -x[1])
    print(f"\nMás lentas ({slowest}):")
    for tid, s in times[:slowest]:
        print(f"  {s:6.1f}s  {tid.split('.', 1)[-1][:100]}")
    cpu = sum(r["secs"] for r in results)
    print(f"\nRan {ran} tests in {wall:.1f}s (suma de clases {cpu:.0f}s, x{cpu / max(wall, 1e-9):.1f})"
          + (f" | omitidas {skipped}" if skipped else ""))
    ok = not fails and not errs and not unexp
    if ran != expected:
        print(f"FALLA: se descubrieron {expected} pruebas y se ejecutaron {ran}: se perdieron pruebas.")
        ok = False
    print("OK" if ok else f"FAILED (failures={len(fails)}, errors={len(errs)}, unexpected_successes={len(unexp)})")
    return 0 if ok else 1


# ---- suite rápida -------------------------------------------------------------------------------------------------------
def imports_of(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            names.add(n.module)
            names |= {f"{n.module}.{a.name}" for a in n.names}
    return names


def module_of_src(rel: str) -> str | None:
    p = Path(rel)
    if p.parts[:2] != ("src", "orquestador") or p.suffix != ".py":
        return None
    parts = list(p.with_suffix("").parts[1:])
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def changed_files(root: Path) -> list[str] | None:
    r = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-uall"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        return None
    files = []
    for ln in r.stdout.splitlines():
        if len(ln) > 3:
            files.append(ln[3:].split(" -> ")[-1].strip().strip('"').replace("\\", "/"))
    return files


def select_fast(root: Path, files: list[str]) -> tuple[list[str], list[str]]:
    """(módulos a correr, notas). Señales: imports directos (de la prueba y de sus ayudantes), mapa curado, nombre del archivo en las pruebas."""
    tdir = root / "tests"
    all_mods = test_modules(root)
    nodes = {p.stem for p in tdir.glob("*.py") if p.name != "__init__.py"}          # ayudantes Y módulos de prueba: unos importan de otros
    imp = {s: imports_of(tdir / f"{s}.py") for s in nodes}

    def closure(stem: str, seen=None) -> tuple[set[str], set[str]]:
        """(módulos src importados, nodos de tests alcanzados) de una prueba o ayudante, a través de otros archivos de tests."""
        seen = {stem} if seen is None else seen
        src, hs = set(), set()
        for name in imp.get(stem, ()):
            if name.startswith("orquestador"):
                src.add(name)
            elif name.startswith("tests."):
                h = name.split(".")[1]
                if h in nodes and h not in seen:
                    seen.add(h)
                    hs.add(h)
                    s2, h2 = closure(h, seen)
                    src |= s2
                    hs |= h2
        return src, hs

    deps = {m: closure(m.split(".")[1]) for m in all_mods}
    cfg = load_json(tdir / "fast_map.json", {"smoke": [], "map": {}})
    texts = {m: (tdir / f"{m.split('.')[1]}.py").read_text(encoding="utf-8", errors="ignore") for m in all_mods}
    chosen: set[str] = set()
    notes: list[str] = []
    for f in files:
        before = len(chosen)
        m = module_of_src(f)
        if m:
            chosen |= {t for t, (src, _) in deps.items() if m in src}
        pm = Path(f)
        if pm.parts[:1] == ("tests",) and pm.suffix == ".py":
            stem = pm.stem
            if f"tests.{stem}" in all_mods:
                chosen.add(f"tests.{stem}")
            chosen |= {t for t, (_, hs) in deps.items() if stem in hs}
        for prefix, mods in cfg.get("map", {}).items():
            if f == prefix or (prefix.endswith("/") and f.startswith(prefix)):
                chosen |= {x for x in mods if x in all_mods}
        if not m and pm.parts[:1] != ("tests",):
            chosen |= {t for t, txt in texts.items() if f in txt or pm.name in txt}
        if len(chosen) == before and pm.parts[:1] not in (("docs",),):
            notes.append(f"sin pruebas mapeadas para {f}")
    chosen |= {x for x in cfg.get("smoke", []) if x in all_mods}
    return sorted(chosen), notes


# ---- principal ----------------------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modules", nargs="*", help="módulos concretos (tests.test_x); sin ellos, toda la suite")
    ap.add_argument("-j", "--jobs", type=int, default=None, help="procesos (por defecto min(núcleos - 1, 8))")
    ap.add_argument("--serial", action="store_true", help="todo en un proceso")
    ap.add_argument("--fast", action="store_true", help="solo los módulos afectados por los archivos cambiados + el núcleo de humo")
    ap.add_argument("--files", nargs="+", help="con --fast: archivos cambiados (por defecto los de `git status`)")
    ap.add_argument("--list", action="store_true", help="con --fast: solo listar los módulos")
    ap.add_argument("--update-weights", action="store_true", help="guarda los tiempos por clase en tests/suite_weights.json")
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    for st in (sys.stdout, sys.stderr):                  # los tracebacks de las pruebas llevan texto con caracteres fuera de cp1252 (⊆, →, ✓)
        try:
            st.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - salida ya UTF-8 o sin reconfigure
            pass
    root = Path(a.root).resolve()
    for p in (str(root / "src"), str(root)):
        if p not in sys.path:
            sys.path.insert(0, p)
    os.chdir(root)
    temp_before = {p.name for p in Path(tempfile.gettempdir()).glob("orq-*")}
    mods = a.modules or test_modules(root)
    if a.fast:
        files = a.files if a.files is not None else changed_files(root)
        if files is None:
            print("AVISO: no se pudo leer `git status`; la suite rápida correrá solo el núcleo de humo. Usa --files o la suite completa.")
            files = []
        mods, notes = select_fast(root, files)
        print(f"Suite rápida: {len(files)} archivo(s) cambiado(s) -> {len(mods)} módulo(s)")
        for n in notes:
            print("  AVISO:", n)
        if a.list:
            print("\n".join(mods))
            return 0
    weights = load_json(root / "tests" / "suite_weights.json", {})
    units, expected = units_of(mods, weights)
    workers = 1 if a.serial else max(1, a.jobs if a.jobs else min((os.cpu_count() or 2) - 1, MAX_DEFAULT_WORKERS))
    serial = set(load_json(root / "tests" / "suite_serial.json", {}).get("units", []))
    par_units = [u for u in units if f"{u[0]}.{u[1]}" not in serial and u[0] not in serial]
    ser_units = [u for u in units if u not in par_units]
    n_split = sum(1 for u in units if u[2])
    t0 = time.perf_counter()
    print(f"{expected} pruebas, {len(units)} unidades" + (f" ({n_split} por método)" if n_split else "") + f", {workers} proceso(s)" + (f", {len(ser_units)} clase(s) en el grupo serial" if ser_units else ""), flush=True)
    results = run_units(par_units, workers, root)
    if ser_units:
        results += run_units(ser_units, 1, root)
    code = report(results, expected, time.perf_counter() - t0)
    if a.update_weights:
        w = dict(weights)                                              # se FUSIONA: correr un subconjunto no borra los demás tiempos
        for r in results:
            key = f"{r['module']}.{r['cls']}" + (f".{r['method']}" if r.get("method") else "")
            if r.get("method"):
                w.pop(f"{r['module']}.{r['cls']}", None)
                w[key] = round(r["secs"], 2)
            else:
                for k in [k for k in w if k.startswith(key + ".")]:
                    w.pop(k)
                w[key] = round(r["secs"], 2)
        (root / "tests" / "suite_weights.json").write_text(json.dumps(dict(sorted(w.items())), indent=1), encoding="utf-8")
        print("tiempos guardados en tests/suite_weights.json")
    gk = sys.modules.get("tests.gitkit")
    if gk is not None and hasattr(gk, "cleanup_template"):          # plantilla de repos git (solo existe en este proceso con --serial)
        gk.cleanup_template()
    left = sorted({p.name for p in Path(tempfile.gettempdir()).glob("orq-*")} - temp_before)
    if left:
        print("FALLA: carpetas orq-* nuevas en %TEMP%:", ", ".join(left))
        code = code or 3
    return code


if __name__ == "__main__":
    sys.exit(main())
